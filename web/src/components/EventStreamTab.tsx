import { ChevronDown, ChevronRight, Search, Terminal } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { RunEventRecord } from '../types';

type FilterMode = 'all' | 'phase' | 'tools' | 'warnings';

interface EventStreamTabProps {
  events: RunEventRecord[];
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour12: false });
  } catch {
    return iso;
  }
}

function classifyEvent(ev: RunEventRecord): 'ok' | 'warn' | 'err' | 'neutral' {
  if (ev.kind === 'error' || ev.data?.ok === false) return 'err';
  if (ev.kind === 'retry' || ev.kind === 'warning') return 'warn';
  if (ev.kind === 'terminal' && ev.data?.status === 'SUCCESS') return 'ok';
  if (ev.kind === 'tool_result' && ev.data?.ok === true) return 'ok';
  return 'neutral';
}

export function EventStreamTab({ events }: EventStreamTabProps) {
  const [filter, setFilter] = useState<FilterMode>('all');
  const [query, setQuery] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const [expandedSeqs, setExpandedSeqs] = useState<Set<number>>(new Set());
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return events.filter((ev) => {
      if (filter === 'phase' && ev.kind !== 'phase' && ev.kind !== 'terminal') return false;
      if (filter === 'tools' && !ev.kind.includes('tool')) return false;
      if (filter === 'warnings') {
        const cls = classifyEvent(ev);
        if (cls !== 'warn' && cls !== 'err') return false;
      }
      if (!q) return true;
      return (
        ev.message.toLowerCase().includes(q) ||
        ev.kind.toLowerCase().includes(q) ||
        ev.phase.toLowerCase().includes(q)
      );
    });
  }, [events, filter, query]);

  useEffect(() => {
    if (autoScroll && bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [filtered.length, autoScroll]);

  const toggleExpand = (seq: number) => {
    setExpandedSeqs((prev) => {
      const next = new Set(prev);
      if (next.has(seq)) next.delete(seq);
      else next.add(seq);
      return next;
    });
  };

  return (
    <div>
      <div className="stream-toolbar">
        <div className="filter-group">
          {(
            [
              ['all', `All (${events.length})`],
              ['phase', 'Phase Transitions'],
              ['tools', 'Tool Calls'],
              ['warnings', 'Warnings & Rejections'],
            ] as Array<[FilterMode, string]>
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              className={`btn btn-sm ${filter === id ? 'btn-primary' : ''}`}
              onClick={() => setFilter(id)}
            >
              {label}
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{ position: 'relative', width: 220 }}>
            <Search
              size={13}
              style={{
                position: 'absolute',
                left: 9,
                top: 8,
                color: 'var(--text-muted)',
              }}
            />
            <input
              className="input"
              style={{ paddingLeft: 28 }}
              type="text"
              placeholder="Filter logs..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <label className="checkbox-row" style={{ alignItems: 'center' }}>
            <input
              type="checkbox"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
            />
            <span>Follow tail</span>
          </label>
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="empty-state">
          <Terminal size={30} color="#38bdf8" />
          <h3>No Live Events Yet</h3>
          <p>
            Pick an example preset (like <strong>Space Fractions</strong>) on the left, click{' '}
            <strong>Preview Architecture</strong> for an instant offline X-Ray, or click{' '}
            <strong>Run Agent</strong> to stream real-time tool calls and phase telemetry.
          </p>
        </div>
      ) : (
        <div className="event-list">
          {filtered.map((ev) => {
            const tone = classifyEvent(ev);
            const hasPayload = ev.data && Object.keys(ev.data).length > 0;
            const expanded = expandedSeqs.has(ev.seq);
            return (
              <div
                key={ev.seq}
                className={`event-row ${tone !== 'neutral' ? tone : ''}`}
              >
                <div className="event-row-main">
                  <span className="event-time">{formatTime(ev.at)}</span>
                  <span className="pill cyan">{ev.phase}</span>
                  <span
                    className={`pill ${
                      tone === 'err'
                        ? 'rose'
                        : tone === 'warn'
                          ? 'amber'
                          : tone === 'ok'
                            ? 'emerald'
                            : 'violet'
                    }`}
                  >
                    {ev.kind}
                  </span>
                  <span className="event-msg">{ev.message}</span>
                  {hasPayload && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => toggleExpand(ev.seq)}
                      title="Inspect structured event payload"
                    >
                      {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      JSON
                    </button>
                  )}
                </div>
                {expanded && hasPayload && (
                  <pre className="event-json">{JSON.stringify(ev.data, null, 2)}</pre>
                )}
              </div>
            );
          })}
          <div ref={bottomRef} />
        </div>
      )}
    </div>
  );
}

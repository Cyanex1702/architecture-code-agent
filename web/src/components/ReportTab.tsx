import { CheckCircle2, ClipboardCheck, ShieldAlert, XCircle } from 'lucide-react';
import type { VerificationDoc } from '../types';

interface ReportTabProps {
  verification: VerificationDoc | null;
  reportMarkdown: string | null;
}

export function ReportTab({ verification, reportMarkdown }: ReportTabProps) {
  const commands = verification?.commands || [];
  const blockers = verification?.blocking_reasons || [];

  if (!reportMarkdown && commands.length === 0) {
    return (
      <div className="empty-state">
        <ClipboardCheck size={30} color="#38bdf8" />
        <h3>Verification Evidence & Run Report</h3>
        <p>
          Hash-bound command executions (`PY_TEST`, `NODE_TEST`, etc.) and the host-authored{' '}
          <code>RUN_REPORT.md</code> appear here upon completion.
        </p>
      </div>
    );
  }

  return (
    <div>
      {blockers.length > 0 && (
        <>
          <h3 className="section-heading">
            <ShieldAlert size={14} color="#fbbf24" /> Verification Blocking Reasons
          </h3>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 18 }}>
            {blockers.map((b, i) => (
              <div key={i} className="event-row warn">
                {b}
              </div>
            ))}
          </div>
        </>
      )}

      {commands.length > 0 && (
        <>
          <h3 className="section-heading">Executed Verification Recipes ({commands.length})</h3>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 20 }}>
            {commands.map((cmd, idx) => {
              const ok = cmd.exit_code === 0 && !cmd.timed_out && !cmd.cancelled;
              return (
                <div key={cmd.evidence_id || idx} className="info-card">
                  <div className="info-card-top">
                    <span style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700 }}>
                      {ok ? (
                        <CheckCircle2 size={15} color="#34d399" />
                      ) : (
                        <XCircle size={15} color="#f43f5e" />
                      )}
                      {cmd.evidence_id ? `${cmd.evidence_id} • ` : ''}
                      {cmd.recipe}
                    </span>
                    <div className="chip-row" style={{ marginTop: 0 }}>
                      <span className={`pill ${ok ? 'emerald' : 'rose'}`}>
                        exit {cmd.exit_code}
                      </span>
                      <span className="pill">{cmd.duration_ms} ms</span>
                    </div>
                  </div>
                  {cmd.argv_display && (
                    <div
                      style={{
                        fontFamily: 'var(--font-mono)',
                        fontSize: 11.5,
                        color: 'var(--text-muted)',
                      }}
                    >
                      $ {cmd.argv_display.join(' ')}
                    </div>
                  )}
                  {(cmd.stdout_tail || cmd.stderr_tail) && (
                    <pre className="event-json">
                      {[cmd.stdout_tail, cmd.stderr_tail].filter(Boolean).join('\n')}
                    </pre>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}

      {reportMarkdown && (
        <>
          <h3 className="section-heading">Host Run Report (RUN_REPORT.md)</h3>
          <div className="info-card">
            <pre
              className="event-json"
              style={{ margin: 0, maxHeight: 'none', color: 'var(--text-primary)' }}
            >
              {reportMarkdown}
            </pre>
          </div>
        </>
      )}
    </div>
  );
}

import {
  CheckCircle2,
  Cpu,
  Eye,
  Play,
  Settings as SettingsIcon,
  ShieldCheck,
  Square,
  FlaskConical,
} from 'lucide-react';
import type { PhaseId, StudioState } from '../types';

const PHASES: PhaseId[] = ['PREPROCESS', 'PLAN', 'GENERATE', 'VERIFY', 'REPORT'];

interface TopBarProps {
  state: StudioState;
  sseConnected: boolean;
  isOfficialDraft: boolean;
  draftProvider: string;
  draftModel: string;
  previewBusy: boolean;
  onPreviewArchitecture: () => void;
  onStartRun: () => void;
  onStopRun: () => void;
  onOpenSettings: () => void;
}

export function TopBar({
  state,
  sseConnected,
  isOfficialDraft,
  draftProvider,
  draftModel,
  previewBusy,
  onPreviewArchitecture,
  onStartRun,
  onStopRun,
  onOpenSettings,
}: TopBarProps) {
  const isRunning = state.run_state === 'running' || state.run_state === 'stopping';
  const activeIdx = PHASES.indexOf(state.active_phase);

  const costLabel =
    draftProvider === 'ollama'
      ? '$0 (local)'
      : draftProvider !== 'deepseek'
        ? 'N/A (testing)'
        : `$${Number(state.telemetry.estimated_cost_usd || 0).toFixed(4)}`;

  return (
    <header className="topbar">
      <div className="brand-cluster">
        <div className="brand-icon">
          <Cpu size={18} />
        </div>
        <div>
          <div className="brand-title">
            Architecture Code Agent
            <span className="pill cyan">Studio v{state.version}</span>
            {isOfficialDraft ? (
              <span className="pill emerald" title="Official graded submission target">
                <ShieldCheck size={12} /> Official DeepSeek v4-pro
              </span>
            ) : (
              <span className="pill amber" title="Non-DeepSeek testing mode">
                <FlaskConical size={12} /> Testing: {draftProvider}/{draftModel || 'unset'}
              </span>
            )}
          </div>
          <div className="brand-sub">
            Markdown + PlantUML Architecture Compiler •{' '}
            <span style={{ color: sseConnected ? '#34d399' : '#fbbf24' }}>
              {sseConnected ? 'Live Stream Connected' : 'Reconnecting...'}
            </span>
          </div>
        </div>
      </div>

      <nav className="phase-stepper" aria-label="Execution pipeline phases">
        {PHASES.map((ph, idx) => {
          const isCurrent = isRunning && state.active_phase === ph;
          const isDone =
            state.run_state === 'SUCCESS' ||
            (activeIdx > idx && state.run_state !== 'idle');
          const cls = isCurrent ? 'phase-step active' : isDone ? 'phase-step done' : 'phase-step';
          return (
            <div key={ph} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <div className={cls}>
                {isCurrent && <span className="pulse-dot" />}
                {isDone && !isCurrent && <CheckCircle2 size={12} />}
                {ph}
              </div>
              {idx < PHASES.length - 1 && <span className="phase-arrow">›</span>}
            </div>
          );
        })}
      </nav>

      <div className="telemetry-strip">
        <div className="metric-chip">
          <span className="metric-chip-label">Status</span>
          <span className="metric-chip-val">{state.run_state.toUpperCase()}</span>
        </div>
        <div className="metric-chip">
          <span className="metric-chip-label">HTTP Calls</span>
          <span className="metric-chip-val">
            {state.telemetry.calls_used}/{state.telemetry.max_calls}
          </span>
        </div>
        <div className="metric-chip">
          <span className="metric-chip-label">Tokens</span>
          <span className="metric-chip-val">
            {state.telemetry.total_tokens.toLocaleString()}
          </span>
        </div>
        <div className="metric-chip">
          <span className="metric-chip-label">Est. Cost</span>
          <span className="metric-chip-val">{costLabel}</span>
        </div>
      </div>

      <div className="topbar-actions">
        <button
          type="button"
          className="btn"
          disabled={previewBusy}
          onClick={onPreviewArchitecture}
          title="Run offline Markdown + PlantUML extraction with zero API calls"
        >
          <Eye size={14} />
          {previewBusy ? 'Analyzing...' : 'Preview Architecture'}
        </button>

        {!isRunning ? (
          <button
            type="button"
            className="btn btn-primary"
            onClick={onStartRun}
          >
            <Play size={14} />
            Run Agent
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-danger"
            disabled={state.run_state === 'stopping'}
            onClick={onStopRun}
          >
            <Square size={13} />
            {state.run_state === 'stopping' ? 'Stopping...' : 'Stop Run'}
          </button>
        )}

        <button
          type="button"
          className="btn"
          disabled={isRunning}
          onClick={onOpenSettings}
          title="Configure token, call, and cost budgets"
        >
          <SettingsIcon size={14} />
          Budgets
        </button>
      </div>
    </header>
  );
}

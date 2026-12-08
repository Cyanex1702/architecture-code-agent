import {
  Eye,
  EyeOff,
  FileText,
  FolderOpen,
  History,
  KeyRound,
  PlugZap,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { useState } from 'react';
import type { ProviderId, RecentRun, StudioState } from '../types';

const MODEL_SUGGESTIONS: Record<ProviderId, string[]> = {
  deepseek: ['deepseek-v4-pro'],
  ollama: ['qwen2.5-coder:14b', 'qwen3:14b', 'qwen2.5-coder:7b'],
  openrouter: ['nvidia/nemotron-3.5-super-vl:free'],
  custom: [],
};

const PROVIDER_OPTIONS: Array<{ id: ProviderId; label: string }> = [
  { id: 'deepseek', label: 'DeepSeek (Official Submission Required)' },
  { id: 'ollama', label: 'Ollama (Local $0 — Testing Only)' },
  { id: 'openrouter', label: 'OpenRouter (Cloud — Testing Only)' },
  { id: 'custom', label: 'Custom OpenAI-Compatible (Testing Only)' },
];

interface SidebarProps {
  state: StudioState;
  docPath: string;
  viewsPath: string;
  outputParent: string;
  provider: ProviderId;
  baseUrl: string;
  model: string;
  apiKey: string;
  rememberKey: boolean;
  allowExecution: boolean;
  selectedRunId: string | null;
  probeStatus: { kind: 'ok' | 'err'; text: string } | null;
  probeBusy: boolean;
  onDocPathChange: (v: string) => void;
  onViewsPathChange: (v: string) => void;
  onOutputParentChange: (v: string) => void;
  onSelectPreset: (docPath: string, viewsPath: string) => void;
  onOpenUploadModal: () => void;
  onProviderChange: (p: ProviderId) => void;
  onBaseUrlChange: (v: string) => void;
  onModelChange: (v: string) => void;
  onApiKeyChange: (v: string) => void;
  onRememberKeyChange: (v: boolean) => void;
  onAllowExecutionChange: (v: boolean) => void;
  onTestConnection: () => void;
  onForgetKey: () => void;
  onSelectRun: (run: RecentRun) => void;
}

export function Sidebar({
  state,
  docPath,
  viewsPath,
  outputParent,
  provider,
  baseUrl,
  model,
  apiKey,
  rememberKey,
  allowExecution,
  selectedRunId,
  probeStatus,
  probeBusy,
  onDocPathChange,
  onViewsPathChange,
  onOutputParentChange,
  onSelectPreset,
  onOpenUploadModal,
  onProviderChange,
  onBaseUrlChange,
  onModelChange,
  onApiKeyChange,
  onRememberKeyChange,
  onAllowExecutionChange,
  onTestConnection,
  onForgetKey,
  onSelectRun,
}: SidebarProps) {
  const [showKey, setShowKey] = useState(false);
  const isRunning = state.run_state === 'running' || state.run_state === 'stopping';
  const hasSaved = state.saved_keys[provider];
  const hasEnv = state.env_keys[provider];
  const suggestions = MODEL_SUGGESTIONS[provider] || [];

  return (
    <aside className="sidebar">
      {/* Architecture Inputs Card */}
      <section className="side-card">
        <div className="side-card-header">
          <span className="side-card-title">
            <FileText size={13} /> Architecture Inputs
          </span>
          <button
            type="button"
            className="btn btn-sm"
            disabled={isRunning}
            onClick={onOpenUploadModal}
            title="Upload or paste Markdown files from your computer"
          >
            <Upload size={12} /> Upload .md
          </button>
        </div>

        {state.examples.length > 0 && (
          <div className="field">
            <div className="field-label">
              <span>Quick Example Presets</span>
              <Sparkles size={11} color="#38bdf8" />
            </div>
            <div className="chip-row">
              {state.examples.map((ex) => (
                <button
                  key={ex.id}
                  type="button"
                  className="chip"
                  disabled={isRunning}
                  onClick={() => onSelectPreset(ex.doc_path, ex.views_path)}
                >
                  {ex.label}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="field">
          <label className="field-label" htmlFor="doc-path-input">
            Architecture_Documentation.md
          </label>
          <input
            id="doc-path-input"
            className="input mono"
            type="text"
            value={docPath}
            disabled={isRunning}
            onChange={(e) => onDocPathChange(e.target.value)}
            placeholder="examples/space_fractions/Architecture_Documentation.md"
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor="views-path-input">
            Architecture_View.md (PlantUML)
          </label>
          <input
            id="views-path-input"
            className="input mono"
            type="text"
            value={viewsPath}
            disabled={isRunning}
            onChange={(e) => onViewsPathChange(e.target.value)}
            placeholder="examples/space_fractions/Architecture_View.md"
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor="out-parent-input">
            <span>Output Parent Folder</span>
            <FolderOpen size={11} />
          </label>
          <input
            id="out-parent-input"
            className="input mono"
            type="text"
            value={outputParent}
            disabled={isRunning}
            onChange={(e) => onOutputParentChange(e.target.value)}
            placeholder="./runs"
          />
        </div>
      </section>

      {/* Model & Credentials Card */}
      <section className="side-card">
        <div className="side-card-header">
          <span className="side-card-title">
            <KeyRound size={13} /> Model & Credentials
          </span>
          {provider !== 'ollama' && (hasSaved || hasEnv) && (
            <span className="pill emerald">
              {hasSaved ? 'DPAPI Saved' : 'Env Key Ready'}
            </span>
          )}
        </div>

        <div className="field">
          <label className="field-label" htmlFor="provider-select">
            Provider
          </label>
          <select
            id="provider-select"
            className="select"
            value={provider}
            disabled={isRunning}
            onChange={(e) => onProviderChange(e.target.value as ProviderId)}
          >
            {PROVIDER_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="field">
          <label className="field-label" htmlFor="base-url-input">
            API Base URL
          </label>
          <input
            id="base-url-input"
            className="input mono"
            type="text"
            value={baseUrl}
            disabled={isRunning || provider !== 'custom'}
            onChange={(e) => onBaseUrlChange(e.target.value)}
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor="model-input">
            Model ID
          </label>
          <input
            id="model-input"
            className="input mono"
            type="text"
            value={model}
            disabled={isRunning}
            onChange={(e) => onModelChange(e.target.value)}
            placeholder={provider === 'deepseek' ? 'deepseek-v4-pro' : 'Enter model tag'}
          />
          {suggestions.length > 0 && (
            <div className="chip-row">
              {suggestions.map((m) => (
                <button
                  key={m}
                  type="button"
                  className="chip"
                  disabled={isRunning}
                  onClick={() => onModelChange(m)}
                >
                  {m}
                </button>
              ))}
            </div>
          )}
        </div>

        {provider !== 'ollama' && (
          <div className="field">
            <label className="field-label" htmlFor="api-key-input">
              <span>API Key</span>
              <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {hasSaved ? 'Leave blank to use saved DPAPI key' : 'Never logged'}
              </span>
            </label>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                id="api-key-input"
                className="input mono"
                type={showKey ? 'text' : 'password'}
                value={apiKey}
                disabled={isRunning}
                onChange={(e) => onApiKeyChange(e.target.value)}
                placeholder={hasSaved || hasEnv ? '••••••••••••••••' : 'sk-...'}
              />
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setShowKey((s) => !s)}
                title={showKey ? 'Hide API key' : 'Show API key'}
              >
                {showKey ? <EyeOff size={13} /> : <Eye size={13} />}
              </button>
            </div>

            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginTop: 8,
              }}
            >
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={rememberKey}
                  disabled={isRunning}
                  onChange={(e) => onRememberKeyChange(e.target.checked)}
                />
                <span>Remember via Windows DPAPI</span>
              </label>

              {hasSaved && (
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={isRunning}
                  onClick={onForgetKey}
                  title="Delete saved Windows DPAPI key"
                >
                  <Trash2 size={11} /> Forget
                </button>
              )}
            </div>
          </div>
        )}

        <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
          <button
            type="button"
            className="btn"
            style={{ width: '100%' }}
            disabled={isRunning || probeBusy}
            onClick={onTestConnection}
          >
            <PlugZap size={13} />
            {probeBusy ? 'Testing Connection...' : 'Test API Connection'}
          </button>
        </div>

        {probeStatus && (
          <div className={`banner ${probeStatus.kind === 'ok' ? 'emerald' : 'rose'}`}>
            {probeStatus.text}
          </div>
        )}

        {provider !== 'deepseek' && (
          <div className="banner amber">
            Testing mode (`official_submission_run: false`). Loop caps scaled by{' '}
            <strong>{state.settings.loop_cap_scale}x</strong> for smaller/testing models.
          </div>
        )}
      </section>

      {/* Verification Safety Card */}
      <section className="side-card">
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={allowExecution}
            disabled={isRunning}
            onChange={(e) => onAllowExecutionChange(e.target.checked)}
          />
          <span>
            <strong>Allow verification commands</strong>
            <br />
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Prompts for your explicit interactive approval before running `npm test` or `pytest`.
            </span>
          </span>
        </label>
      </section>

      {/* Recent Runs Card */}
      <section className="side-card" style={{ flex: 1 }}>
        <div className="side-card-header">
          <span className="side-card-title">
            <History size={13} /> Run History ({state.recent_runs.length})
          </span>
        </div>

        {state.recent_runs.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '6px 2px' }}>
            No `run-*` directories in output folder yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {state.recent_runs.map((r) => (
              <div
                key={r.id}
                className={`run-item ${selectedRunId === r.id ? 'selected' : ''}`}
                onClick={() => onSelectRun(r)}
              >
                <span className="mono" style={{ fontSize: 11.5 }}>
                  {r.id}
                </span>
                <span className={`pill ${r.has_report ? 'emerald' : 'cyan'}`}>
                  {r.has_report ? 'Report' : r.has_plan ? 'Planned' : 'Init'}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </aside>
  );
}

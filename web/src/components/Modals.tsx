import { RotateCcw, ShieldAlert, Sliders, Upload, X } from 'lucide-react';
import { useState } from 'react';
import type { PendingApproval, Settings } from '../types';

/* 1. Budget & Context Settings Modal */
interface SettingsModalProps {
  initial: Settings;
  onClose: () => void;
  onSave: (updated: Partial<Settings>) => Promise<void>;
}

export function SettingsModal({ initial, onClose, onSave }: SettingsModalProps) {
  const [maxCalls, setMaxCalls] = useState(String(initial.max_calls));
  const [maxTools, setMaxTools] = useState(String(initial.max_tools));
  const [maxSeconds, setMaxSeconds] = useState(String(initial.max_seconds));
  const [maxTokens, setMaxTokens] = useState(String(initial.max_tokens));
  const [maxCostUsd, setMaxCostUsd] = useState(String(initial.max_cost_usd));
  const [contextTokens, setContextTokens] = useState(String(initial.context_tokens));
  const [outputTokens, setOutputTokens] = useState(String(initial.output_tokens));
  const [loopCapScale, setLoopCapScale] = useState(String(initial.loop_cap_scale));
  const [err, setErr] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const handleReset = () => {
    setMaxCalls('60');
    setMaxTools('180');
    setMaxSeconds('1200');
    setMaxTokens('1000000');
    setMaxCostUsd('3.00');
    setContextTokens('48000');
    setOutputTokens('8192');
    setLoopCapScale(initial.provider === 'deepseek' ? '1.0' : '3.0');
    setErr(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr(null);
    setSaving(true);
    try {
      await onSave({
        max_calls: Number(maxCalls),
        max_tools: Number(maxTools),
        max_seconds: Number(maxSeconds),
        max_tokens: Number(maxTokens),
        max_cost_usd: maxCostUsd.trim(),
        context_tokens: Number(contextTokens),
        output_tokens: Number(outputTokens),
        loop_cap_scale: Number(loopCapScale),
      });
      onClose();
    } catch (ex: unknown) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">
            <Sliders size={17} color="#38bdf8" /> Execution Budgets & Context Window
          </h2>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="form-grid-2">
            <div className="field">
              <label className="field-label">Max HTTP Attempts</label>
              <input className="input mono" value={maxCalls} onChange={(e) => setMaxCalls(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Tool Calls</label>
              <input className="input mono" value={maxTools} onChange={(e) => setMaxTools(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Wall Time (seconds)</label>
              <input className="input mono" value={maxSeconds} onChange={(e) => setMaxSeconds(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Cumulative Tokens</label>
              <input className="input mono" value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Cost Cap (USD, DeepSeek)</label>
              <input className="input mono" value={maxCostUsd} onChange={(e) => setMaxCostUsd(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Loop Cap Scale (1.0 - 10.0)</label>
              <input className="input mono" value={loopCapScale} onChange={(e) => setLoopCapScale(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Context Target (tokens)</label>
              <input className="input mono" value={contextTokens} onChange={(e) => setContextTokens(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Output Tokens / Turn</label>
              <input className="input mono" value={outputTokens} onChange={(e) => setOutputTokens(e.target.value)} />
            </div>
          </div>

          {err && <div className="banner rose">{err}</div>}

          <div className="modal-footer">
            <button type="button" className="btn" onClick={handleReset}>
              <RotateCcw size={13} /> Reset Defaults
            </button>
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? 'Saving...' : 'Save Budgets'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

/* 2. Verification Command Approval Modal */
interface ApprovalModalProps {
  approval: PendingApproval;
  onResolve: (approved: boolean) => void;
}

export function ApprovalModal({ approval, onResolve }: ApprovalModalProps) {
  return (
    <div className="modal-backdrop">
      <div className="modal-card">
        <div className="modal-header">
          <h2 className="modal-title">
            <ShieldAlert size={18} color="#fbbf24" /> Verification Command Approval Required
          </h2>
          <span className="pill amber">{approval.recipe}</span>
        </div>

        <p style={{ margin: '0 0 12px', color: 'var(--text-secondary)', lineHeight: 1.5 }}>
          The agent is requesting permission to execute an allow-listed verification command inside
          the generated project directory:
        </p>

        <div className="event-json" style={{ marginBottom: 12 }}>
          <div>
            <strong>Command:</strong> {approval.argv.join(' ')}
          </div>
          <div>
            <strong>Working Dir:</strong> {approval.cwd}
          </div>
          <div>
            <strong>Manifest SHA256:</strong> {approval.manifest_hash}
          </div>
        </div>

        <div className="banner amber">{approval.warning}</div>

        <div className="modal-footer">
          <button type="button" className="btn btn-danger" onClick={() => onResolve(false)}>
            Deny Execution
          </button>
          <button type="button" className="btn btn-primary" onClick={() => onResolve(true)}>
            Approve This Command
          </button>
        </div>
      </div>
    </div>
  );
}

/* 3. Upload Markdown Files Modal */
interface UploadModalProps {
  onClose: () => void;
  onUploaded: (docPath: string, viewsPath: string) => void;
  uploadFn: (payload: {
    doc_name: string;
    doc_text: string;
    views_name: string;
    views_text: string;
  }) => Promise<{ doc_path: string; views_path: string }>;
}

export function UploadMarkdownModal({ onClose, onUploaded, uploadFn }: UploadModalProps) {
  const [docFile, setDocFile] = useState<{ name: string; text: string } | null>(null);
  const [viewsFile, setViewsFile] = useState<{ name: string; text: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const readMdFile = (
    file: File | undefined,
    setter: (v: { name: string; text: string }) => void
  ) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      setter({ name: file.name, text: String(reader.result || '') });
    };
    reader.readAsText(file, 'utf-8');
  };

  const handleStage = async () => {
    if (!docFile || !viewsFile) {
      setErr('Choose both Architecture_Documentation.md and Architecture_View.md.');
      return;
    }
    setErr(null);
    setBusy(true);
    try {
      const res = await uploadFn({
        doc_name: docFile.name,
        doc_text: docFile.text,
        views_name: viewsFile.name,
        views_text: viewsFile.text,
      });
      onUploaded(res.doc_path, res.views_path);
      onClose();
    } catch (ex: unknown) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">
            <Upload size={17} color="#38bdf8" /> Upload Markdown Input Files
          </h2>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div className="field">
          <label className="field-label">1. Architecture Documentation (.md)</label>
          <input
            className="input"
            type="file"
            accept=".md,text/markdown,text/plain"
            onChange={(e) => readMdFile(e.target.files?.[0], setDocFile)}
          />
        </div>

        <div className="field">
          <label className="field-label">2. Architecture Views / PlantUML (.md)</label>
          <input
            className="input"
            type="file"
            accept=".md,text/markdown,text/plain"
            onChange={(e) => readMdFile(e.target.files?.[0], setViewsFile)}
          />
        </div>

        {err && <div className="banner rose">{err}</div>}

        <div className="modal-footer">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="btn btn-primary" disabled={busy} onClick={handleStage}>
            {busy ? 'Staging...' : 'Use Uploaded Files'}
          </button>
        </div>
      </div>
    </div>
  );
}

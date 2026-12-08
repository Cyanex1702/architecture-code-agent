import { Check, Copy, FileCode, FolderOpen } from 'lucide-react';
import { useEffect, useState } from 'react';
import { studioApi } from '../api';
import type { ProjectFileContent, ProjectFileEntry } from '../types';

interface CodeExplorerTabProps {
  runId: string | null;
  outputParent: string;
  files: ProjectFileEntry[];
  selectedPath: string | null;
  onSelectPath: (path: string) => void;
}

export function CodeExplorerTab({
  runId,
  outputParent,
  files,
  selectedPath,
  onSelectPath,
}: CodeExplorerTabProps) {
  const [fileData, setFileData] = useState<ProjectFileContent | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const activePath = selectedPath || (files.length > 0 ? files[0].path : null);

  useEffect(() => {
    if (!runId || !activePath) {
      setFileData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    studioApi
      .getRunFile(runId, activePath, outputParent)
      .then((res) => {
        if (!cancelled) setFileData(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [runId, activePath, outputParent]);

  if (!runId || files.length === 0) {
    return (
      <div className="empty-state">
        <FileCode size={30} color="#38bdf8" />
        <h3>Generated Project Workspace Empty</h3>
        <p>
          As the agent executes `write_file` and `edit_file` during the <strong>GENERATE</strong> and{' '}
          <strong>VERIFY</strong> phases (or when you select a completed run in Run History), every
          generated file can be browsed right here.
        </p>
      </div>
    );
  }

  const handleCopy = async () => {
    if (!fileData) return;
    await navigator.clipboard.writeText(fileData.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  };

  const lines = fileData ? fileData.content.split('\n') : [];

  return (
    <div className="explorer-split">
      <div className="file-tree-panel">
        <div className="file-tree-header">
          <span>project/ ({files.length} files)</span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => studioApi.openRunFolder(runId, outputParent)}
            title="Open run directory in Windows Explorer"
          >
            <FolderOpen size={12} /> Explorer
          </button>
        </div>
        <div className="file-tree-list">
          {files.map((f) => (
            <div
              key={f.path}
              className={`file-item ${activePath === f.path ? 'active' : ''}`}
              onClick={() => onSelectPath(f.path)}
            >
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {f.path}
              </span>
              <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                {(f.size / 1024).toFixed(1)} KB
              </span>
            </div>
          ))}
        </div>
      </div>

      <div className="code-viewer-panel">
        <div className="code-viewer-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <strong style={{ fontFamily: 'var(--font-mono)', fontSize: 12.5 }}>
              {activePath}
            </strong>
            {fileData && (
              <span className="pill" title={`SHA256: ${fileData.sha256}`}>
                sha256:{fileData.sha256.slice(0, 10)}
              </span>
            )}
          </div>
          <button
            type="button"
            className="btn btn-sm"
            disabled={!fileData}
            onClick={handleCopy}
          >
            {copied ? <Check size={12} color="#34d399" /> : <Copy size={12} />}
            {copied ? 'Copied' : 'Copy Code'}
          </button>
        </div>

        {loading ? (
          <div style={{ padding: 24, color: 'var(--text-muted)' }}>Loading file...</div>
        ) : error ? (
          <div style={{ padding: 24, color: '#fda4af' }}>{error}</div>
        ) : fileData ? (
          <div className="code-pre">
            {lines.map((line, i) => (
              <div key={i} className="code-line">
                <span className="code-ln">{i + 1}</span>
                <span style={{ whiteSpace: 'pre' }}>{line || ' '}</span>
              </div>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

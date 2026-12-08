import { AlertTriangle, Boxes, FileCode2, GitFork, Layers } from 'lucide-react';
import type { ArchitectureDoc } from '../types';

interface ArchitectureTabProps {
  architecture: ArchitectureDoc | null;
  onTriggerPreview: () => void;
}

export function ArchitectureTab({ architecture, onTriggerPreview }: ArchitectureTabProps) {
  if (!architecture) {
    return (
      <div className="empty-state">
        <Layers size={30} color="#38bdf8" />
        <h3>Architecture X-Ray Ready</h3>
        <p>
          Inspect requirements (`FR`, `NFR`, `ASR`), PlantUML diagrams, component boundaries, and
          architectural contradictions offline with zero API tokens.
        </p>
        <div style={{ marginTop: 16 }}>
          <button type="button" className="btn btn-primary" onClick={onTriggerPreview}>
            Analyze Selected Markdown Inputs
          </button>
        </div>
      </div>
    );
  }

  return (
    <div>
      <div className="stat-grid">
        <div className="stat-card">
          <div className="stat-card-label">Requirements</div>
          <div className="stat-card-val" style={{ color: '#38bdf8' }}>
            {architecture.requirements.length}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">PlantUML Diagrams</div>
          <div className="stat-card-val" style={{ color: '#a78bfa' }}>
            {architecture.diagrams.length}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">Components</div>
          <div className="stat-card-val" style={{ color: '#34d399' }}>
            {architecture.components.length}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">Static Warnings</div>
          <div
            className="stat-card-val"
            style={{ color: architecture.warnings.length > 0 ? '#fbbf24' : '#34d399' }}
          >
            {architecture.warnings.length}
          </div>
        </div>
      </div>

      {/* Warnings */}
      {architecture.warnings.length > 0 && (
        <>
          <h3 className="section-heading">
            <AlertTriangle size={14} color="#fbbf24" /> Detected Architectural Warnings (
            {architecture.warnings.length})
          </h3>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {architecture.warnings.map((w, idx) => (
              <div
                key={`${w.code}-${idx}`}
                className={`event-row ${w.severity === 'error' ? 'err' : 'warn'}`}
              >
                <div className="event-row-main">
                  <span
                    className={`pill ${
                      w.severity === 'error'
                        ? 'rose'
                        : w.severity === 'warning'
                          ? 'amber'
                          : 'cyan'
                    }`}
                  >
                    {w.code}
                  </span>
                  <span className="event-msg">{w.message}</span>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      {/* Requirements */}
      <h3 className="section-heading">
        <FileCode2 size={14} color="#38bdf8" /> Extracted Requirements (
        {architecture.requirements.length})
      </h3>
      <div className="card-grid">
        {architecture.requirements.map((req) => (
          <div key={req.id} className="info-card">
            <div className="info-card-top">
              <strong style={{ fontSize: 14 }}>{req.id}</strong>
              <span
                className={`pill ${
                  req.kind === 'FR' ? 'cyan' : req.kind === 'ASR' ? 'violet' : 'emerald'
                }`}
              >
                {req.kind}
              </span>
            </div>
            <div style={{ color: 'var(--text-secondary)', fontSize: 12.5, lineHeight: 1.45 }}>
              {req.statements.map((s) => s.text).join(' • ') || 'Referenced in traceability'}
            </div>
            <div className="chip-row" style={{ marginTop: 10 }}>
              {req.component_names.map((c) => (
                <span key={c} className="pill">
                  {c}
                </span>
              ))}
              {req.artifact_paths.map((a) => (
                <span key={a} className="pill amber">
                  {a}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>

      {/* Components */}
      {architecture.components.length > 0 && (
        <>
          <h3 className="section-heading">
            <Boxes size={14} color="#34d399" /> System Components ({architecture.components.length})
          </h3>
          <div className="card-grid">
            {architecture.components.map((comp) => (
              <div key={comp.name} className="info-card">
                <div className="info-card-top">
                  <strong>{comp.name}</strong>
                  <span className="pill emerald">Component</span>
                </div>
                {comp.responsibilities.length > 0 && (
                  <p style={{ margin: '4px 0 8px', fontSize: 12.5, color: 'var(--text-secondary)' }}>
                    {comp.responsibilities[0]}
                  </p>
                )}
                {comp.recommended_stack.length > 0 && (
                  <div className="chip-row">
                    {comp.recommended_stack.slice(0, 5).map((st, idx) => (
                      <span key={idx} className="pill">
                        {st}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      {/* Diagrams */}
      <h3 className="section-heading">
        <GitFork size={14} color="#a78bfa" /> PlantUML Views ({architecture.diagrams.length})
      </h3>
      <div className="card-grid">
        {architecture.diagrams.map((d) => {
          const relCount = d.edges.length + d.messages.length + d.transitions.length;
          return (
            <div key={d.id} className="info-card">
              <div className="info-card-top">
                <strong>{d.name || d.view || d.id}</strong>
                <span className="pill violet">{d.inferred_kind || d.declared_kind || 'UML'}</span>
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8 }}>
                {d.entities.length} entities • {relCount} relationships
              </div>
              {d.entities.length > 0 && (
                <div className="chip-row">
                  {d.entities.slice(0, 7).map((ent) => (
                    <span key={ent.id} className="pill">
                      {ent.label || ent.name}
                    </span>
                  ))}
                  {d.entities.length > 7 && (
                    <span className="pill">+{d.entities.length - 7} more</span>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

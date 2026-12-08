import { CheckCircle2, Circle, Clock, FileCheck2, ListTodo, Workflow } from 'lucide-react';
import type { PlanEnvelope, PlanInner, ProjectFileEntry } from '../types';

interface PlanDagTabProps {
  planData: PlanEnvelope | PlanInner | null;
  writtenFiles: ProjectFileEntry[];
  onOpenFile: (path: string) => void;
}

function unwrapPlan(raw: PlanEnvelope | PlanInner | null): {
  revision: number;
  plan: PlanInner | null;
} {
  if (!raw) return { revision: 0, plan: null };
  if ('project_name' in raw) {
    return { revision: 1, plan: raw };
  }
  return { revision: raw.revision ?? 0, plan: raw.plan ?? null };
}

export function PlanDagTab({ planData, writtenFiles, onOpenFile }: PlanDagTabProps) {
  const { revision, plan } = unwrapPlan(planData);
  const writtenSet = new Set(writtenFiles.map((f) => f.path));

  if (!plan) {
    return (
      <div className="empty-state">
        <Workflow size={30} color="#38bdf8" />
        <h3>No Execution Plan Submitted Yet</h3>
        <p>
          Once the agent finishes the <strong>PLAN</strong> phase (`submit_plan`), its optimistic-revision
          TODO DAG, stack selection, architectural decisions, and target file matrix appear here live.
        </p>
      </div>
    );
  }

  const doneTodos = plan.todos.filter((t) => t.status === 'done').length;
  const writtenPlannedCount = plan.files.filter((f) => writtenSet.has(f.path)).length;

  return (
    <div>
      <div className="stat-grid">
        <div className="stat-card">
          <div className="stat-card-label">Target Stack</div>
          <div className="stat-card-val" style={{ color: '#38bdf8', fontSize: 18 }}>
            {plan.stack.toUpperCase()} ({plan.manifest_path})
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">Plan Revision</div>
          <div className="stat-card-val" style={{ color: '#a78bfa' }}>
            v{revision}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">DAG Tasks Done</div>
          <div className="stat-card-val" style={{ color: '#34d399' }}>
            {doneTodos} / {plan.todos.length}
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-card-label">Files Materialized</div>
          <div className="stat-card-val" style={{ color: '#fbbf24' }}>
            {writtenPlannedCount} / {plan.files.length}
          </div>
        </div>
      </div>

      <div className="info-card" style={{ marginBottom: 18 }}>
        <div className="info-card-top">
          <strong>{plan.project_name}</strong>
          <div className="chip-row" style={{ marginTop: 0 }}>
            {plan.verification_recipes.map((r) => (
              <span key={r} className="pill cyan">
                {r}
              </span>
            ))}
          </div>
        </div>
        <div style={{ color: 'var(--text-secondary)', lineHeight: 1.5 }}>{plan.rationale}</div>
      </div>

      {/* TODO DAG */}
      <h3 className="section-heading">
        <ListTodo size={14} color="#34d399" /> Execution DAG ({plan.todos.length} Tasks)
      </h3>
      <div className="card-grid">
        {plan.todos.map((todo) => {
          const isDone = todo.status === 'done';
          const isProg = todo.status === 'in_progress';
          return (
            <div key={todo.id} className="info-card">
              <div className="info-card-top">
                <span style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700 }}>
                  {isDone ? (
                    <CheckCircle2 size={15} color="#34d399" />
                  ) : isProg ? (
                    <Clock size={15} color="#38bdf8" />
                  ) : (
                    <Circle size={15} color="#6e83ad" />
                  )}
                  {todo.id}
                </span>
                <span
                  className={`pill ${isDone ? 'emerald' : isProg ? 'cyan' : ''}`}
                >
                  {todo.status}
                </span>
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--text-secondary)', lineHeight: 1.45 }}>
                {todo.description}
              </div>
              {(todo.depends_on.length > 0 || todo.evidence.length > 0) && (
                <div className="chip-row" style={{ marginTop: 8 }}>
                  {todo.depends_on.map((dep) => (
                    <span key={dep} className="pill violet">
                      depends: {dep}
                    </span>
                  ))}
                  {todo.evidence.map((ev) => (
                    <span key={ev} className="pill emerald">
                      {ev}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Planned Files Matrix */}
      <h3 className="section-heading">
        <FileCheck2 size={14} color="#38bdf8" /> Planned File Matrix ({plan.files.length})
      </h3>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {plan.files.map((f) => {
          const exists = writtenSet.has(f.path);
          return (
            <div
              key={f.path}
              className={`event-row ${exists ? 'ok' : ''}`}
              style={{ cursor: exists ? 'pointer' : 'default' }}
              onClick={() => exists && onOpenFile(f.path)}
            >
              <div className="event-row-main" style={{ alignItems: 'center' }}>
                <span className={`pill ${exists ? 'emerald' : ''}`}>
                  {exists ? 'Written' : 'Pending'}
                </span>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>
                  {f.path}
                </strong>
                <span className="event-msg" style={{ color: 'var(--text-secondary)' }}>
                  {f.purpose}
                </span>
                <div className="chip-row" style={{ marginTop: 0 }}>
                  {f.requirement_ids.map((rid) => (
                    <span key={rid} className="pill cyan">
                      {rid}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

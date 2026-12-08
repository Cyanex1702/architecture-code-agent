export type ProviderId = 'deepseek' | 'ollama' | 'openrouter' | 'custom';

export type PhaseId = 'PREPROCESS' | 'PLAN' | 'GENERATE' | 'VERIFY' | 'REPORT';

export interface Settings {
  provider: ProviderId;
  base_url: string;
  model: string;
  max_calls: number;
  max_tools: number;
  max_seconds: number;
  max_tokens: number;
  max_cost_usd: string;
  context_tokens: number;
  output_tokens: number;
  loop_cap_scale: number;
}

export interface ExamplePreset {
  id: string;
  label: string;
  doc_path: string;
  views_path: string;
}

export interface Telemetry {
  calls_used: number;
  max_calls: number;
  total_tokens: number;
  max_tokens: number;
  estimated_cost_usd: string;
  cancelled_unknown_calls: number;
  started_at: string | null;
  finished_at: string | null;
  reason: string;
}

export interface PendingApproval {
  id: string;
  recipe: string;
  argv: string[];
  cwd: string;
  manifest_hash: string;
  warning: string;
}

export interface RecentRun {
  id: string;
  root: string;
  output_parent: string;
  updated_at: string;
  has_plan: boolean;
  has_report: boolean;
}

export interface StudioState {
  version: string;
  settings: Settings;
  official_submission_run: boolean;
  effective_caps: Record<string, number>;
  provider_presets: Record<ProviderId, string>;
  saved_keys: Record<ProviderId, boolean>;
  env_keys: Record<ProviderId, boolean>;
  examples: ExamplePreset[];
  default_output_parent: string;
  run_state: string;
  status_display: string;
  active_phase: PhaseId;
  telemetry: Telemetry;
  pending_approval: PendingApproval | null;
  active_run_id: string | null;
  active_run_output_parent: string;
  last_run_root: string | null;
  recent_runs: RecentRun[];
}

export interface RunEventRecord {
  seq: number;
  kind: string;
  phase: PhaseId;
  message: string;
  data: Record<string, unknown>;
  at: string;
}

export interface ArchRequirement {
  id: string;
  kind: 'FR' | 'NFR' | 'ASR';
  statements: Array<{ text: string }>;
  component_names: string[];
  diagram_names: string[];
  artifact_paths: string[];
}

export interface ArchComponent {
  name: string;
  responsibilities: string[];
  data_ownership: string[];
  technology_options: string[];
  recommended_stack: string[];
}

export interface ArchDiagram {
  id: string;
  name: string | null;
  view: string | null;
  declared_kind: string | null;
  inferred_kind: string | null;
  raw: string;
  entities: Array<{ id: string; kind: string; name: string; label: string | null }>;
  edges: Array<{ source: string; target: string; operator: string; label: string | null }>;
  messages: Array<{ source: string; target: string; operator: string; label: string | null }>;
  transitions: Array<{ source: string; target: string; operator: string; label: string | null }>;
}

export interface ArchWarning {
  code: string;
  severity: 'info' | 'warning' | 'error';
  message: string;
}

export interface ArchitectureDoc {
  title: string | null;
  requirements: ArchRequirement[];
  components: ArchComponent[];
  diagrams: ArchDiagram[];
  warnings: ArchWarning[];
  artifacts: Array<{ id: string; kind: string; declared_paths: string[] }>;
  file_references: Array<{ path: string; status: string }>;
}

export interface PlannedFile {
  path: string;
  purpose: string;
  requirement_ids: string[];
}

export interface TodoItem {
  id: string;
  description: string;
  depends_on: string[];
  status: 'pending' | 'in_progress' | 'done';
  evidence: string[];
}

export interface PlanInner {
  project_name: string;
  stack: string;
  rationale: string;
  manifest_path: string;
  files: PlannedFile[];
  requirements: Array<{
    id: string;
    status: string;
    paths: string[];
    test_ids: string[];
    rationale: string;
  }>;
  decisions: Array<{
    id: string;
    decision: string;
    alternative: string;
    impact: string;
  }>;
  todos: TodoItem[];
  verification_recipes: string[];
}

export interface PlanEnvelope {
  revision?: number;
  plan?: PlanInner | null;
}

export interface VerificationCommand {
  evidence_id?: string;
  recipe: string;
  argv_display?: string[];
  exit_code: number;
  duration_ms: number;
  stdout_tail?: string;
  stderr_tail?: string;
  timed_out?: boolean;
  cancelled?: boolean;
}

export interface VerificationDoc {
  commands?: VerificationCommand[];
  blocking_reasons?: string[];
  install_valid?: boolean;
  test_valid?: boolean;
}

export interface ProjectFileEntry {
  path: string;
  size: number;
  sha256: string | null;
}

export interface RunSummary {
  id: string;
  root: string;
  architecture: ArchitectureDoc | null;
  plan: PlanEnvelope | PlanInner | null;
  verification: VerificationDoc | null;
  report_markdown: string | null;
  files: ProjectFileEntry[];
}

export interface ProjectFileContent {
  path: string;
  size: number;
  sha256: string;
  content: string;
}

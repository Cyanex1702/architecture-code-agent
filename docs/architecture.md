# Architecture & Design Decisions

**Status:** Phase 0 Design Specification (verified 2026-12-04)  
**Target Platform:** Windows 10/11 x64 (`ArchitectureCodeAgent.exe` via PyInstaller onefile; Python 3.11.5 x64 source/CLI)

## 1. System Overview & Dependency Boundaries

**Architecture Code Agent** is a generic Windows desktop coding agent that takes two architectural Markdown documents (`Architecture_Documentation.md` and `Architecture_View.md`) and produces a runnable, tested software repository in an isolated run directory.

```mermaid
flowchart TD
    GUI["GUI (Tkinter) or Headless CLI"] --> Engine["AgentEngine (Single-Run Orchestrator)"]
    Engine --> Pre["Deterministic Preprocess + PlantUML Extractor"]
    Pre --> Meta[".agent/ Host Metadata & Source Evidence"]
    Engine --> LLM["DeepSeekClient (Official API Adapter)"]
    Engine --> Reg["ToolRegistry (Schema + Phase Gating)"]
    Reg --> FS["Workspace & File Tools (project/ only)"]
    Reg --> Plan["PlanStore (plan.json)"]
    Reg --> Runner["CommandRunner (Allow-Listed Recipes)"]
    Runner --> Verify["Verifier (Hash-Bound Evidence)"]
    Engine --> Verify
    Engine --> Report["Host Report & Manifest (RUN_REPORT.md)"]
    Engine --> Events["Redacted EventSink (Queue + events.jsonl)"]
    Events --> GUI
```

### Architectural Rules
1. **Inward dependencies:** `gui.py` / `cli.py` -> `engine.py` -> domain services (`preprocess.py`, `plantuml.py`, `llm.py`, `budget.py`, `context.py`, `registry.py`, `file_tools.py`, `plan.py`, `runner.py`, `verify.py`, `report.py`, `workspace.py`). Services never import `gui.py` or `cli.py`. `llm.py` never invokes tools directly.
2. **Pure data contracts:** `models.py` and `errors.py` are independent of Tk and the OpenAI SDK.
3. **No global mutable state:** All per-run state lives on an `AgentEngine` instance and its run-scoped services.
4. **Synchronous worker + sequential dispatch:** GUI launches one non-daemon worker thread executing synchronous OpenAI SDK calls and sequential tool calls. No async event loops, no parallel file writes, and no subagents in the shipped agent.
5. **No fixture hardcoding:** Space Fractions is an acceptance fixture only. Runtime prompts, schemas, parser rules, and planner validation contain zero Space Fractions branches or templates. An independent tiny fixture (e.g., inventory CRUD) validates generality.

---

## 2. Module Layout & Responsibilities

| Module / Asset | Responsibility |
|---|---|
| `launcher.py` | Frozen Windows GUI entrypoint; supports `--self-test <report-path>` for packaging smoke only. |
| `agent_app/__main__.py` | Source entrypoint: dispatches `cli.py` when arguments are given, or `gui.py` with no arguments. |
| `agent_app/models.py` | `Phase`, `RunStatus`, `Settings`, `RunRequest`, `RunEvent`, `Usage`, `ToolCall`, `ModelTurn`, `ToolResult`, `ApprovalRequest`, `RunResult`. |
| `agent_app/errors.py` | `AgentError` + subclasses (`InputError`, `PolicyError`, `BudgetError`, `ProviderError`, `Cancelled`) and `check_cancel`. |
| `agent_app/config.py` | `%APPDATA%/ArchitectureCodeAgent/config.json` settings + Windows DPAPI credential persistence (`key.dpapi`), precedence resolution, numeric bounds validation. |
| `agent_app/events.py` | Recursive `Redactor` (keys/secrets/heuristic credentials) and bounded `EventSink` writing to UI queue and `.agent/events.jsonl` (5 MiB cap). |
| `agent_app/resources.py` | Loads known prompts (`plan`, `generate`, `verify`) and schemas (`architecture`, `tools`) relative to `agent_app` (both source and PyInstaller `_MEIPASS`). |
| `agent_app/workspace.py` | Creates exclusive `run-YYYYMMDDTHHMMSSZ-<8hex>` folder; enforces path containment, symlink/junction/hardlink/ADS/device-name/case-collision checks, atomic writes, and snapshots. |
| `agent_app/preprocess.py` | Strict UTF-8/BOM ingestion (512 KiB/file, 1 MiB combined), `markdown-it-py` (tables enabled) extraction, deduplicated artifacts, requirement/traceability/conflict extraction, Appendix A schema & referential validation. |
| `agent_app/plantuml.py` | Conservative line-state-machine PlantUML scanner (`@startuml`/`@enduml`), capturing entities, members, edges, messages, transitions, activity steps, notes, and unknown lines without executing includes/macros. |
| `agent_app/llm.py` | `ModelClient` protocol and `DeepSeekClient` (`https://api.deepseek.com`, `deepseek-v4-pro`, `thinking: {"type": "disabled"}`, bounded retries, exact message serialization). |
| `agent_app/budget.py` | `Decimal`-based caps (60 HTTP attempts, 180 tool calls, 20 min wall time, 1M tokens, USD 3.00 peak estimate, 48K context, 8,192 output) with preflight reservation and settlement. |
| `agent_app/context.py` | Deterministic `Context` packer: system prompt + host seed (architecture index, plan revision, bounded tree/hashes, evidence, blockers) + recent complete batches; compacts at 75% of 48K target without splitting tool pairs. |
| `agent_app/plan.py` | `PlanStore` validating optimistic revisions, acyclic todo graphs, requirement coverage, mandatory files (`README.md`, `Dockerfile`, manifest, `docs/traceability.csv`, `docs/architecture-decisions.md`), and completion invariants. |
| `agent_app/file_tools.py` | `list_dir`, `read_file`, `write_file`, `edit_file` (SHA256 optimistic concurrency, 24 KiB tool result cap, 256 KiB per-file write cap). |
| `agent_app/runner.py` | `CommandRunner` executing only `PY_INSTALL`, `PY_TEST`, `NODE_LOCK`, `NODE_INSTALL`, `NODE_TEST` with trusted binary resolution, explicit consent, sanitized env, and process-tree cleanup. |
| `agent_app/registry.py` | Draft 2020-12 parameter validation (rejecting duplicate JSON keys, NaN/Infinity, extra keys), phase tool gating, completion candidate tracking. |
| `agent_app/verify.py` | Host artifact gate checks, `Verifier` binding command evidence to deterministic project manifest hashes, invalidation on edits, no-op/zero-test rejection. |
| `agent_app/report.py` | Deterministic `build_manifest` and host-owned `RUN_REPORT.md` generation (usage, cost estimate, timeline, tree, traceability, verification evidence, limitations). |
| `agent_app/engine.py` | `AgentEngine` state machine, batch protocol validation, stall detection (3 identical no-progress signatures or 2 consecutive empty responses), and guaranteed `finally` cleanup + report. |
| `agent_app/cli.py` | Headless `preprocess` and `run` commands for testing and automation (exit codes 0/2/3/4/130). |
| `agent_app/gui.py` | Resizable Tkinter/ttk desktop window (`>=760x600`), masked API key, file pickers, settings modal, thread-safe `after(100, ...)` event polling, approval modal, Stop/close handling. |

---

## 3. Workspace Layout & Runtime State Machine

### Exclusive Output Contract
Each run creates a fresh directory under the user-selected output parent:

```text
<selected-output>/run-YYYYMMDDTHHMMSSZ-<8hex>/
  project/                         # Model-visible workspace root
    README.md
    Dockerfile
    docs/traceability.csv
    docs/architecture-decisions.md
    <generated manifest, source, and tests>
  .agent/                          # Host-owned immutable evidence & state
    input/Architecture_Documentation.md
    input/Architecture_View.md
    architecture.json
    plan.json
    checkpoint.json
    events.jsonl
    verification.json
    manifest.json
  RUN_REPORT.md                    # Host-owned terminal report
```

### State Machine & Phase Gating
`IDLE -> PREPROCESS -> PLAN -> GENERATE -> VERIFY -> REPORT -> {SUCCESS | PARTIAL | FAILED | CANCELLED}`

- **PREPROCESS (local):** Validate inputs, extract Markdown + PlantUML into `architecture.json`, validate against Appendix A JSON Schema + referential invariants. No LLM calls.
- **PLAN (read-only + `submit_plan` + `finish_phase`, loop cap 8):** Model inspects architecture/source, submits valid plan (all todos `pending`), proposes `finish_phase(phase="PLAN")` alone in batch.
- **GENERATE (file tools + `submit_plan` + `update_todo` + `finish_phase`, loop cap 32):** Writes source, manifest, README, Dockerfile, tests, `docs/traceability.csv`, `docs/architecture-decisions.md`. No command execution. Host generation gate verifies non-empty required artifacts before advancing.
- **VERIFY (file tools + `run_command` + `submit_plan` + `update_todo` + `finish_phase`, loop cap 20, max 3 repair cycles):** Runs approved recipes with explicit consent; source/manifest changes invalidate prior install/test evidence.
- **REPORT (host-only `finally`):** Terminates any owned child processes, flushes events, builds `manifest.json` and `verification.json`, and writes `RUN_REPORT.md` even on failure or cancellation.

---

## 4. Resolved Dependency & CI Plan (Verified 2026-12-04)

### Python 3.11 x64 Pinned Dependencies
- **Runtime (`requirements.txt`):**
  - `openai==2.54.0` *(chosen over `3.63.0` because `3.63.0` requires `httpx2`, whereas `2.54.0` uses `httpx<1,>=0.23.0`)*
  - `httpx==0.29.0`
  - `jsonschema==4.26.0`
  - `markdown-it-py==4.3.0`
  - `psutil==7.2.2`
  - `pywin32==312; sys_platform == "win32"`
- **Development & Build (`requirements-dev.txt`):**
  - `pytest==9.2.0`
  - `pytest-cov==7.1.0`
  - `ruff==0.17.6`
  - `pyinstaller==6.22.3` *(supports Python `>=3.8,<3.16`, Windows x64 onefile)*

### GitHub Actions Pinned Revisions
- `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`
- `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0`
- `actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2`

### Acceptance Fixtures
- **Space Fractions (`Task1.rar` / Appendix C):** Verified exact LF match (`Architecture_Documentation.md` LF SHA256 `6855cebc7fe63f643172f9419540a0c8f74e5ee728766bc39006362734623e94`, `Architecture_View.md` LF SHA256 `d8977790af9a015f26128021e89a76d60509923d424659fea95f9c91fc0da6e9`). Extracted into `examples/space_fractions/` in Phase 1.
- **Tiny Generic Fixture (`examples/tiny/`):** To be authored in Phase 1 (e.g., minimal inventory CRUD with 1 actor and simple PlantUML diagrams) to prove fixture-agnostic preprocessing and orchestration.

---

## 5. Phase 0–9 Build Schedule

| Phase | Scope | Key Gate |
|---|---|---|
| **0 (current)** | Research & design documentation (`docs/research.md`, `architecture.md`, `security.md`) | 3 references verified with SHAs/licenses; DeepSeek & dependency matrix confirmed |
| **1** | Scaffold, `.gitignore`, `pyproject.toml`, pinned reqs, `models`, `errors`, `config`, `events`, `resources`, fixtures | Clean 3.11 venv install, imports, DPAPI mock, exact fixture hashes, resource tests |
| **2** | `workspace`, `preprocess`, `plantuml`, Appendix A schema | Fixture 4 explicit IDs & 13 diagrams, warnings/duplicates, tiny fixture, offline tests |
| **3** | Appendix B schemas, `file_tools`, `registry`, `plan` | Schema/path/adversarial tests, stale hash, phase gating, acyclic plan graph |
| **4** | `llm` DeepSeek adapter, `budget`, `context`, fake client | Protocol/retry/redaction tests, Decimal reservation/settlement, batch compaction |
| **5** | `engine`, `runner`, `verify`, `report` | Multi-round scripted repair, consent/denial/timeout/cancel, manifest & report |
| **6** | `cli` and Tkinter `gui` | Headless CLI E2E, Tk thread safety, Stop/close/approval tests |
| **7** | `ArchitectureCodeAgent.spec`, `build.ps1`, `smoke.ps1`, CI workflows | Windows x64 `.exe` built & self-tested, SHA256 recorded, CI workflows validated |
| **8** | Approved live DeepSeek run, Space Fractions + tiny fixture verification, README/demo/acceptance | Live evidence or documented blockers, manual checks, traceability review |
| **9** | Final checklist, reproducible build verification, clean diff & tag proposal | Every requirement mapped, zero leaked secrets, verified checksums |

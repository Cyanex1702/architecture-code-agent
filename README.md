# Architecture Code Agent

A Windows desktop coding agent that turns architectural Markdown and PlantUML documents into a runnable, tested software repository via the official DeepSeek `deepseek-v4-pro` API.

> **Status Note:** All offline unit/integration suites (`190 passed, 1 skipped`), `ruff check` + `ruff format --check`, CLI preprocessing checks, Windows desktop GUI rendering, and the Windows x64 PyInstaller onefile build + `--self-test` smoke test are verified. Live paid DeepSeek API execution (with a generated Space Fractions repository) and a separate Python-free clean-VM double-click test remain pending manual verification with a funded DeepSeek API key (see [docs/acceptance.md](docs/acceptance.md)).

![Architecture Code Agent Windows Desktop GUI](docs/assets/gui-screenshot.png)

---

## 1. Quick Start (Windows Executable)

- **Source Repository:** [https://github.com/Cyanex1702/architecture-code-agent](https://github.com/Cyanex1702/architecture-code-agent)
- **Windows x64 Release (v0.2.4):** [https://github.com/Cyanex1702/architecture-code-agent/releases/tag/v0.2.4](https://github.com/Cyanex1702/architecture-code-agent/releases/tag/v0.2.4)

1. Download or build `dist\ArchitectureCodeAgent.exe` (Windows 10/11 x64; no Python installation required to launch the desktop GUI and generate code).
   - **Latest verified build:** `21,879,766` bytes
   - **SHA256:** `21657D305FADA8A3E5982C4A89321F2384481C7F525EBCDCE1DEFA82C3EF63EB`
   - **SmartScreen notice:** The executable is unsigned; Windows SmartScreen may warn on first launch. Always verify the SHA256 checksum before running.
2. Double-click `ArchitectureCodeAgent.exe` to open the desktop window.
3. Enter your DeepSeek API key (`deepseek-v4-pro` required; optionally enable **Remember securely on this Windows account** to store it using Windows DPAPI).
4. Select your two Markdown inputs (`Architecture_Documentation.md` and `Architecture_View.md`) and an **Output parent** directory.
5. Click **Run** (each run creates an exclusive `run-YYYYMMDDTHHMMSSZ-<8hex>` folder). Leave **Allow verification commands** unchecked unless you want to run local dependency installs/tests after per-operation confirmation.

---

## 2. Model, API Key, Cost & Privacy Notice

- **Official Endpoint & Model (Default):** `https://api.deepseek.com` with `deepseek-v4-pro` (non-thinking mode `extra_body={"thinking": {"type": "disabled"}}` in v1; no local weights). A fresh install always starts on `DeepSeek (official, required for submission)`.
- **Optional Testing Providers (`official_submission_run: false`):** Local **Ollama** (`http://localhost:11434/v1`), **OpenRouter** (`https://openrouter.ai/api/v1`), or a **Custom** OpenAI-compatible server can be selected for testing without a funded DeepSeek key (see §5 below).
- **Remote Processing Disclosure:** Selected input `.md` files and bounded workspace snippets are transmitted to the configured API endpoint. Unrelated host files are never read or sent.
- **API Key Precedence:** Explicit GUI input > provider environment variable (`DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, or `AGENT_API_KEY`) > per-provider Windows DPAPI current-user store (`%APPDATA%/ArchitectureCodeAgent/key*.dpapi`). Local Ollama does not require an API key. Keys are never accepted as CLI arguments and there is **no plaintext persistence fallback**.
- **Cost Estimates:** DeepSeek runs use `Decimal` preflight checks and conservative peak uncached rates observed 2026-12-04 (`$1.32`/1M input, `$0.044`/1M cached input, `$3.96`/1M output). Ollama runs report `cost: $0 (local)`; other non-DeepSeek providers report `cost: unknown (non-DeepSeek provider)` while still tracking exact token counts.

---

## 3. Inputs, Scoped Output & Approval Model

Each run writes only into a fresh child directory `<output-parent>/run-YYYYMMDDTHHMMSSZ-<8hex>/`:

```text
run-YYYYMMDDTHHMMSSZ-<8hex>/
  project/                         # Model-visible workspace root
    README.md
    Dockerfile
    docs/traceability.csv
    docs/architecture-decisions.md
    <generated manifest, source, and tests>
  .agent/                          # Host-owned immutable evidence & metadata
    input/{Architecture_Documentation.md,Architecture_View.md}
    architecture.json              # Appendix A schema-validated extraction
    plan.json                      # Optimistic-revision DAG plan
    checkpoint.json                # Authoritative compaction state
    events.jsonl                   # Redacted UTC event stream (5 MiB cap)
    verification.json              # Hash-bound verification evidence
    manifest.json                  # Deterministic project file hashes & tree
  RUN_REPORT.md                    # Host-owned terminal run report
```

- **Run / Stop:** Runs execute on a single worker thread; **Stop** triggers cooperative cancellation, unblocks any pending approval prompt, terminates run-owned child process trees, and still writes `RUN_REPORT.md` in `finally`.
- **Verification Approvals:** Command execution is **off by default**. When enabled, every execution of `PY_INSTALL`, `PY_TEST`, `NODE_LOCK`, `NODE_INSTALL`, or `NODE_TEST` displays an approval dialog with exact `argv`, `cwd`, current manifest SHA256, dependency/script summary, and privilege warning.

---

## 4. Source Installation, Web Studio & CLI Examples

Requires Python 3.11 x64 (`py -3.11`):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
```

### TypeScript + React Web Studio Dashboard (`v0.3.0`)

![Architecture Code Agent Web Studio Dashboard](docs/assets/studio-screenshot.png)

Launch the modern dark-mode Web Studio dashboard (served locally on `http://localhost:8765` via a loopback-hardened Python REST + SSE backend, with prebuilt static assets bundled in `agent_app/assets/web/`):

```powershell
# Launch Web Studio and open http://localhost:8765 in your default browser
.\.venv\Scripts\python.exe -m agent_app studio
# or via PowerShell helper:
.\scripts\studio.ps1
```

Web Studio includes:
- **5-Stage Live Pipeline & Telemetry:** Real-time SSE stream (`PREPROCESS` → `PLAN` → `GENERATE` → `VERIFY` → `REPORT`), call/token/cost gauges, filterable JSON event payloads, and interactive command-approval modals.
- **Offline Architecture X-Ray:** Zero-token `Preview Architecture` mode visualizing extracted `FR`/`NFR`/`ASR` requirements, PlantUML views, components, and static warnings (`CONFLICTING_SLO`, `TRACEABILITY_GAP`, etc.).
- **Live Plan DAG & Generated Code Explorer:** Inspect the agent's optimistic-revision TODO DAG, planned file matrix, generated `project/` source tree with SHA256 badges, and `RUN_REPORT.md` right in the browser.

To develop or rebuild the TypeScript/React frontend (`web/`):

```powershell
cd web
npm install
npm run dev     # Vite hot-reload on http://127.0.0.1:5173 (proxies /api to :8765)
npm run build   # tsc --noEmit && vite build -> ../agent_app/assets/web
```

### Headless CLI & Desktop Tkinter Examples

```powershell
# Offline preprocessing only (no API key or network calls)
.\.venv\Scripts\python.exe -m agent_app preprocess `
  --doc examples/space_fractions/Architecture_Documentation.md `
  --views examples/space_fractions/Architecture_View.md `
  --out ./runs

# Full generation run (reads DEEPSEEK_API_KEY env, DPAPI store, or interactive getpass)
.\.venv\Scripts\python.exe -m agent_app run `
  --doc examples/space_fractions/Architecture_Documentation.md `
  --views examples/space_fractions/Architecture_View.md `
  --out ./runs --accept-remote-processing

# Launch classic Tkinter desktop GUI from source (no arguments)
.\.venv\Scripts\python.exe -m agent_app
```

CLI exit codes: `0` success/valid preprocess, `2` input/config/consent error, `3` `PARTIAL`, `4` `FAILED`, `130` `CANCELLED`.

---

## 5. Testing without a DeepSeek key

> **Important Assignment Requirement:** The assignment requires **`deepseek-v4-pro`** via the official DeepSeek API (`https://api.deepseek.com`). That remains the out-of-the-box default, and the graded/acceptance run **must** use it (`official_submission_run: true`). Non-DeepSeek providers are strictly for testing (`official_submission_run: false`) and label terminal status as `testing mode: <provider> / <model>`.

### Option A: Local Ollama ($0 local, no API key needed)

1. Install and start [Ollama](https://ollama.com) with an expanded context length (Ollama's default `4096`-token context truncates the agent's multi-turn planning prompt):
   ```powershell
   $env:OLLAMA_CONTEXT_LENGTH = "16384"   # or 32768
   ollama serve
   ```
2. Pull a local model that supports tool/function calling (for example Qwen 2.5 Coder or Llama 3.1):
   ```powershell
   ollama pull qwen2.5-coder:14b
   ```
   > **Hardware & Speed Note:** Per-request read timeout is **`600s`** for `ollama` and `custom` providers (`60s` for DeepSeek/OpenRouter). Non-DeepSeek runs default to `--loop-cap-scale 3.0` (`AGENT_LOOP_CAP_SCALE`, scaling phase caps from `8/32/20` to `24/96/60`; DeepSeek stays `1.0` -> `8/32/20`), automatically append a worked `submit_plan` example to the PLAN prompt (`plan_local_addendum.txt` + `plan_example.json`), tolerate minor JSON formatting near-misses via `coerced` audit notes, and enforce hard phase gates by returning `FINISH_REJECTED` (with exact missing items and `next_step`) instead of accepting premature `finish_phase` calls. On **CPU-only** or 8 GB GPUs, 7B models frequently fail multi-step planning schemas; use a `14B+` tool-calling model on >=16 GB VRAM (e.g. Option C Colab T4) or **OpenRouter** (Option B).
3. **In the Desktop GUI:**
   - Set **Provider** to `Ollama (local, testing only)`.
   - Enter your model tag (e.g. `qwen2.5-coder:14b`) in **Model** (leave **API key** empty).
   - Pick `Architecture_Documentation.md`, `Architecture_View.md`, and an **Output parent** folder, then click **Run**.
4. **Or via Headless CLI:**
   ```powershell
   .\.venv\Scripts\python.exe -m agent_app run `
     --provider ollama --model qwen2.5-coder:14b `
     --loop-cap-scale 3.0 `
     --doc examples/tiny/Architecture_Documentation.md `
     --views examples/tiny/Architecture_View.md `
     --out ./runs --accept-remote-processing --max-seconds 3600
   ```

### Option B: OpenRouter (free account + free tool-calling model)

1. Create a free account at [https://openrouter.ai](https://openrouter.ai) and create an API key.
2. Choose a free OpenRouter model ID with tool-calling support (for example `nvidia/nemotron-3.5-super-vl:free`). Free accounts get 50 requests per day; one Space Fractions run uses about 40.
3. **In the Desktop GUI:**
   - Set **Provider** to `OpenRouter (testing only)`.
   - Enter the free model ID (e.g. `nvidia/nemotron-3.5-super-vl:free`) in **Model** and paste your OpenRouter key into **API key**, then click **Run**.
4. **Or via Headless CLI:**
   ```powershell
   $env:OPENROUTER_API_KEY = "sk-or-v1-..."
   .\.venv\Scripts\python.exe -m agent_app run `
     --provider openrouter --model nvidia/nemotron-3.5-super-vl:free `
     --doc examples/tiny/Architecture_Documentation.md `
     --views examples/tiny/Architecture_View.md `
     --out ./runs --accept-remote-processing
   ```

### Option C: Google Colab (Free T4 16 GB GPU, $0 local Ollama)

If your local PC has 8 GB VRAM or less (where `7B` models struggle with multi-step JSON tool schemas), open [notebooks/colab_t4_test.ipynb](notebooks/colab_t4_test.ipynb) in Google Colab:

1. In Colab, choose **Runtime → Change runtime type → T4 GPU**.
2. Click **Runtime → Run all** and upload the lightweight source zip (`ArchitectureCodeAgent-colab-src.zip`) when prompted in Cell 2 (or set `REPO_URL`).
3. The notebook installs Ollama (`OLLAMA_CONTEXT_LENGTH=16384`), pulls `qwen2.5-coder:14b` onto the T4's 16 GB VRAM, runs `examples/tiny` (or `space_fractions`), prints `RUN_REPORT.md`, and downloads the generated `run-*.zip` bundle. Like all non-DeepSeek runs, this is strictly testing mode (`official_submission_run: false`).

---

## 6. Architecture & State Flow

```mermaid
flowchart TD
    GUI["GUI (Tkinter) or Headless CLI"] --> Engine["AgentEngine (PREPROCESS -> PLAN -> GENERATE -> VERIFY -> REPORT)"]
    Engine --> Pre["Markdown (markdown-it-py) + PlantUML Scanner"]
    Pre --> Meta[".agent/architecture.json + input snapshots"]
    Engine --> LLM["DeepSeekClient (deepseek-v4-pro, non-thinking)"]
    Engine --> Reg["ToolRegistry (Draft 2020-12 + Phase Gating)"]
    Reg --> FS["Workspace File Tools (project/ only)"]
    Reg --> Plan["PlanStore (DAG + Coverage Invariants)"]
    Reg --> Runner["CommandRunner (Allow-Listed Recipes)"]
    Runner --> Verify["Verifier (Hash-Invalidated Evidence)"]
    Engine --> Verify
    Engine --> Report["Host Manifest & RUN_REPORT.md"]
    Engine --> Events["Redactor + Bounded EventSink"]
    Events --> GUI
```

See [docs/architecture.md](docs/architecture.md) for full module contracts and [docs/research.md](docs/research.md) for clean-room attribution to `ultraworkers/claw-code`, `Windy3f3f3f3f/how-claude-code-works`, and `anthropics/claude-code`.

---

## 7. Security Policy, Budgets & Error Codes

See [docs/security.md](docs/security.md) for the complete threat model. Key boundaries:

- **Not an OS Sandbox:** Allow-listed verification recipes and `cwd=project` are **not** an OS sandbox. Executed installs/tests run with full current-user permissions. Use a disposable VM for untrusted inputs.
- **Filesystem Containment:** Enforces relative POSIX paths, rejects `..`, UNC, drive prefixes, NTFS ADS colons, Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`, superscripts), case-fold collisions, symlinks/junctions/reparse points, hardlinks (`nlink > 1`), protected/cache dirs (`.agent`, `.git`, `.venv`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.egg-info`), and secret/resolver config files (`.env`, `.npmrc`, `.yarnrc*`, `.pypirc`, `pip.conf`, `pip.ini`, `*.key`, `*.pem`, `key.dpapi`).
- **Default Budgets:** `60` HTTP attempts, `180` tool calls, `1200s` wall time, `1,000,000` cumulative tokens, `$3.00` USD cap, `48,000` context target (compacts complete batches at 75%), `8,192` output tokens/turn, max `3` repair cycles, max `2` compactions without progress.
- **Stable Error Codes:** `INPUT_INVALID`, `INPUT_TOO_LARGE`, `UML_MISSING`, `OUTPUT_UNWRITABLE`, `PATH_DENIED`, `SECRET_DETECTED`, `FILE_TOO_LARGE`, `STALE_HASH`, `AMBIGUOUS_EDIT`, `FILE_EXISTS`, `INVALID_ARGS`, `UNKNOWN_TOOL`, `PHASE_DENIED`, `INVALID_BATCH`, `PLAN_INVALID`, `PLAN_STALE`, `GATE_FAILED`, `AUTH_FAILED`, `BALANCE_LOW`, `MODEL_UNAVAILABLE`, `RATE_LIMIT`, `NETWORK_TIMEOUT`, `PROVIDER_UNAVAILABLE`, `PROVIDER_PROTOCOL`, `CONTEXT_LIMIT`, `BUDGET_EXCEEDED`, `NO_PROGRESS`, `EXEC_DENIED`, `RUNTIME_MISSING`, `EXEC_TIMEOUT`, `TEST_FAILED`, `CANCELLED`.

---

## 8. Verification, Packaging & Delivery Status

- **Offline Test Suite & Coverage (verified on Windows 11 x64, Python 3.11.5):**
  - `.\.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (exit `0`)
  - `.\.venv\Scripts\python.exe -m ruff format --check .` -> `55 files already formatted` (exit `0`)
  - `.\.venv\Scripts\python.exe -m pytest --cov=agent_app --cov-branch --cov-report=term-missing` -> **`190 passed, 1 skipped`** (Windows symlink test skipped without elevated privileges), **84% overall branch+statement coverage** (`__init__.py` 100%, `errors.py` 100%, `models.py` 98%, `plantuml.py` 93%, `preprocess.py` 93%, `budget.py` 91%, `context.py` 90%, `report.py` 90%, `verify.py` 90%, `llm.py` 89%, `registry.py` 89%, `plan.py` 87%, `__main__.py` 86%, `engine.py` 86%, `workspace.py` 86%, `coerce.py` 85%, `file_tools.py` 85%, `cli.py` 82%, `events.py` 82%, `config.py` 81%, `feedback.py` 80%, `resources.py` 73%, `runner.py` 72%, `gui.py` 68%).
- **Windows Build & Smoke Test:**
  - `.\scripts\build.ps1` -> built `dist\ArchitectureCodeAgent.exe` (`21,879,766` bytes, SHA256 `21657D305FADA8A3E5982C4A89321F2384481C7F525EBCDCE1DEFA82C3EF63EB`, verified zero bundled `_pytest` modules).
  - `.\scripts\smoke.ps1` -> exit `0`, `{"ok": true, "version": "0.2.4", "checks": {"tk_version": "8.6", "resources": "ok", "dpapi": "ok", "preprocess": "ok"}}`.
- **CI Workflows:** [.github/workflows/ci.yml](.github/workflows/ci.yml) and [.github/workflows/windows-build.yml](.github/workflows/windows-build.yml) pinned to exact commit SHAs.
- **Fallback Status:** Not used; the primary Windows onefile desktop `.exe` built and passed self-test.
- **Demo & Acceptance:** See [docs/demo.md](docs/demo.md) and [docs/acceptance.md](docs/acceptance.md).

# Architecture Code Agent

A Windows desktop coding agent that turns architectural Markdown and PlantUML documents into a runnable, tested software repository via the official DeepSeek `deepseek-v4-pro` API.

> **Status Note:** All offline unit/integration suites (`135 passed, 1 skipped`), `ruff check` + `ruff format --check`, CLI preprocessing checks, Windows desktop GUI rendering, and the Windows x64 PyInstaller onefile build + `--self-test` smoke test are verified. Live paid DeepSeek API execution (with a generated Space Fractions repository) and a separate Python-free clean-VM double-click test remain pending manual verification with an author API key (see [docs/acceptance.md](docs/acceptance.md)).

![Architecture Code Agent Windows Desktop GUI](docs/assets/gui-screenshot.png)

---

## 1. Quick Start (Windows Executable)

1. Download or build `dist\ArchitectureCodeAgent.exe` (Windows 10/11 x64; no Python installation required to launch the desktop GUI and generate code).
   - **Latest verified build:** `21,838,219` bytes
   - **SHA256:** `DE389191F0EF03472E94F498F48CD39EFA60E06FDD30CC774DD6AACBF57679E6`
   - **SmartScreen notice:** The executable is unsigned; Windows SmartScreen may warn on first launch. Always verify the SHA256 checksum before running.
2. Double-click `ArchitectureCodeAgent.exe` to open the desktop window.
3. Enter your DeepSeek API key (`deepseek-v4-pro` required; optionally enable **Remember securely on this Windows account** to store it using Windows DPAPI).
4. Select your two Markdown inputs (`Architecture_Documentation.md` and `Architecture_View.md`) and an **Output parent** directory.
5. Click **Run** (each run creates an exclusive `run-YYYYMMDDTHHMMSSZ-<8hex>` folder). Leave **Allow verification commands** unchecked unless you want to run local dependency installs/tests after per-operation confirmation.

---

## 2. Model, API Key, Cost & Privacy Notice

- **Official Endpoint & Model:** `https://api.deepseek.com` with `deepseek-v4-pro` (non-thinking mode `extra_body={"thinking": {"type": "disabled"}}` in v1; no local weights).
- **Remote Processing Disclosure:** Selected input `.md` files and bounded workspace snippets are transmitted over TLS to DeepSeek. Unrelated host files are never read or sent.
- **API Key Precedence:** Explicit GUI input > `DEEPSEEK_API_KEY` environment variable > Windows DPAPI current-user store (`%APPDATA%/ArchitectureCodeAgent/key.dpapi`). Keys are never accepted as CLI arguments and there is **no plaintext persistence fallback**.
- **Cost Estimates:** Preflight budget checks use `Decimal` and conservative peak uncached rates observed 2026-12-04 (`$1.32`/1M input, `$0.044`/1M cached input, `$3.96`/1M output). Cost caps are best-effort estimates, not billing invoices.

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

## 4. Source Installation & CLI Examples

Requires Python 3.11 x64 (`py -3.11`):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
```

Headless CLI examples:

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

# Launch desktop GUI from source (no arguments)
.\.venv\Scripts\python.exe -m agent_app
```

CLI exit codes: `0` success/valid preprocess, `2` input/config/consent error, `3` `PARTIAL`, `4` `FAILED`, `130` `CANCELLED`.

---

## 5. Architecture & State Flow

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

## 6. Security Policy, Budgets & Error Codes

See [docs/security.md](docs/security.md) for the complete threat model. Key boundaries:

- **Not an OS Sandbox:** Allow-listed verification recipes and `cwd=project` are **not** an OS sandbox. Executed installs/tests run with full current-user permissions. Use a disposable VM for untrusted inputs.
- **Filesystem Containment:** Enforces relative POSIX paths, rejects `..`, UNC, drive prefixes, NTFS ADS colons, Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`, superscripts), case-fold collisions, symlinks/junctions/reparse points, hardlinks (`nlink > 1`), protected/cache dirs (`.agent`, `.git`, `.venv`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `*.egg-info`), and secret/resolver config files (`.env`, `.npmrc`, `.yarnrc*`, `.pypirc`, `pip.conf`, `pip.ini`, `*.key`, `*.pem`, `key.dpapi`).
- **Default Budgets:** `60` HTTP attempts, `180` tool calls, `1200s` wall time, `1,000,000` cumulative tokens, `$3.00` USD cap, `48,000` context target (compacts complete batches at 75%), `8,192` output tokens/turn, max `3` repair cycles, max `2` compactions without progress.
- **Stable Error Codes:** `INPUT_INVALID`, `INPUT_TOO_LARGE`, `UML_MISSING`, `OUTPUT_UNWRITABLE`, `PATH_DENIED`, `SECRET_DETECTED`, `FILE_TOO_LARGE`, `STALE_HASH`, `AMBIGUOUS_EDIT`, `FILE_EXISTS`, `INVALID_ARGS`, `UNKNOWN_TOOL`, `PHASE_DENIED`, `INVALID_BATCH`, `PLAN_INVALID`, `PLAN_STALE`, `GATE_FAILED`, `AUTH_FAILED`, `BALANCE_LOW`, `MODEL_UNAVAILABLE`, `RATE_LIMIT`, `NETWORK_TIMEOUT`, `PROVIDER_UNAVAILABLE`, `PROVIDER_PROTOCOL`, `CONTEXT_LIMIT`, `BUDGET_EXCEEDED`, `NO_PROGRESS`, `EXEC_DENIED`, `RUNTIME_MISSING`, `EXEC_TIMEOUT`, `TEST_FAILED`, `CANCELLED`.

---

## 7. Verification, Packaging & Delivery Status

- **Offline Test Suite & Coverage (verified on Windows 11 x64, Python 3.11.5):**
  - `.\.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (exit `0`)
  - `.\.venv\Scripts\python.exe -m ruff format --check .` -> `50 files already formatted` (exit `0`)
  - `.\.venv\Scripts\python.exe -m pytest --cov=agent_app --cov-branch --cov-report=term-missing` -> **`135 passed, 1 skipped`** (Windows symlink test skipped without elevated privileges), **84% overall branch+statement coverage** (`preprocess.py` 93%, `plantuml.py` 91%, `budget.py` 90%, `verify.py` 90%, `context.py` 90%, `registry.py` 89%, `engine.py` 87%, `plan.py` 87%, `workspace.py` 86%, `file_tools.py` 85%, `report.py` 98%).
- **Windows Build & Smoke Test:**
  - `.\scripts\build.ps1` -> built `dist\ArchitectureCodeAgent.exe` (`21,838,219` bytes, SHA256 `DE389191F0EF03472E94F498F48CD39EFA60E06FDD30CC774DD6AACBF57679E6`, verified zero bundled `_pytest` modules).
  - `.\scripts\smoke.ps1` -> exit `0`, `{"ok": true, "version": "0.1.0", "checks": {"tk_version": "8.6", "resources": "ok", "dpapi": "ok", "preprocess": "ok"}}`.
- **CI Workflows:** [.github/workflows/ci.yml](.github/workflows/ci.yml) and [.github/workflows/windows-build.yml](.github/workflows/windows-build.yml) pinned to exact commit SHAs.
- **Fallback Status:** Not used; the primary Windows onefile desktop `.exe` built and passed self-test.
- **Demo & Acceptance:** See [docs/demo.md](docs/demo.md) and [docs/acceptance.md](docs/acceptance.md).

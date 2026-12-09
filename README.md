# Architecture Code Agent

A Windows desktop and CLI coding agent that turns architectural Markdown and PlantUML documents into a runnable, tested software repository via the official DeepSeek `deepseek-v4-pro` API.

## For the Reviewer

- **Repository:** [https://github.com/Cyanex1702/architecture-code-agent](https://github.com/Cyanex1702/architecture-code-agent) • **License:** [MIT](LICENSE)
- **Windows x64 Standalone Release (`v0.2.6`):** [https://github.com/Cyanex1702/architecture-code-agent/releases/tag/v0.2.6](https://github.com/Cyanex1702/architecture-code-agent/releases/tag/v0.2.6) (`21,883,366` bytes, SHA256 `B227CF681F5DFE68C789CEE056A346D688CC9E58C88E14B400EBDAA9076D4BA4`)
- **What Is Verified:**
  - **Automated Tests & CI:** `192 passed, 1 skipped` (`84%` branch+statement coverage) for the agent, `10 passed` for the desktop sample in `output/space_fractions/`, `ruff check` + `ruff format --check` (`66` files), and GitHub Actions CI across `ubuntu-latest`, `windows-latest`, and the `Windows build` PyInstaller `.exe` + `--self-test` workflow.
  - **Deterministic Architecture Extraction & Desktop Target Default:** Parses `examples/space_fractions` (4 explicit requirements, 13 PlantUML diagrams, and deliberate defects such as `CONFLICTING_SLO`, `TRACEABILITY_GAP`, and missing `sql/question_ddl.sql`) and `examples/tiny` completely offline (`python -m agent_app preprocess`). Both the GUI and CLI default to `--target-mode desktop` (`Settings.target_mode = "desktop"`), instructing the model to generate a standalone desktop GUI application rather than a web server even when input prose mentions web stacks.
  - **Standalone Desktop Space Fractions Sample ([output/space_fractions/](output/space_fractions/)):** Native **Python 3.11 Tkinter + SQLite** standalone desktop application (`cd output/space_fractions && python app.py`; zero web server, zero browser UI, zero third-party runtime dependencies; `10/10` `pytest` checks via `cd output/space_fractions && python -m pytest`) implementing all 4 requirements (`FR-1`, `NFR-1`, `ASR-1`, `ASR-2`) and all 13 PlantUML views (`Play Game`, `View Score`, `View Help`, `Admin: Update Questions`, `Playing <-> Paused -> GameOver`, PBKDF2-HMAC-SHA256 admin auth, and SQLite WAL persistence across restarts). *Provenance:* `output/space_fractions/` is an authored reference desktop implementation matching the desktop requirement and the 13 PlantUML views (no `RUN_REPORT.md` is bundled because it was not produced by a funded `deepseek-v4-pro` run; testing-mode agent loop execution was verified separately with OpenRouter free models under `official_submission_run: false`).
- **Plainly Stated Limits:**
  1. **No funded live `deepseek-v4-pro` run included:** Live probes against `https://api.deepseek.com` authenticated and returned `HTTP 402 Insufficient Balance` (no funded DeepSeek balance available). Out-of-the-box defaults (`provider="deepseek"`, `https://api.deepseek.com`, `deepseek-v4-pro`, `extra_body={"thinking": {"type": "disabled"}}`) are wired and ready for evaluation with a funded `DEEPSEEK_API_KEY`.
  2. **Unsigned `.exe` (SmartScreen warning) & clean-PC note:** `ArchitectureCodeAgent.exe` is unsigned, so Windows SmartScreen will show an "Unknown publisher" prompt on first launch (verify `SHA256.txt` before choosing `More info` -> `Run anyway`). While the `.exe` is built and `--self-test` verified on a clean GitHub Actions `windows-latest` runner, interactive double-click testing on a separate physical Windows PC with no Python installed was not performed.
  3. **Not an OS sandbox:** Verification command execution is **off by default** and requires explicit per-command approval; approved commands run under current-user privileges (see [docs/security.md](docs/security.md)).

![Architecture Code Agent Windows Desktop GUI](docs/assets/gui-screenshot.png)

---

## 1. Quick Start (Windows Executable)

1. Download `ArchitectureCodeAgent.exe` from the [v0.2.6 GitHub Release](https://github.com/Cyanex1702/architecture-code-agent/releases/tag/v0.2.6) (or build locally with `.\scripts\build.ps1`).
   - **Size:** `21,883,366` bytes
   - **SHA256:** `B227CF681F5DFE68C789CEE056A346D688CC9E58C88E14B400EBDAA9076D4BA4`
2. Verify the SHA256 checksum (`Get-FileHash .\ArchitectureCodeAgent.exe -Algorithm SHA256`), then double-click `ArchitectureCodeAgent.exe` (if SmartScreen warns on the unsigned binary, click **More info → Run anyway**).
3. Enter your `DEEPSEEK_API_KEY` (`deepseek-v4-pro` is preselected by default; optionally check **Remember securely on this Windows account** to encrypt via Windows DPAPI).
4. Select `Architecture_Documentation.md`, `Architecture_View.md` (e.g. under `examples/space_fractions/`), and an **Output parent** directory.
5. Click **Run** (each run writes exclusively into `<output-parent>/run-YYYYMMDDTHHMMSSZ-<8hex>/`). Leave **Allow verification commands** unchecked unless you want per-command interactive prompts to run local dependency installs/tests.

---

## 2. Model, API Key, Cost & Privacy Notice

- **Official Endpoint & Model (Default):** `https://api.deepseek.com` with `deepseek-v4-pro` (non-thinking mode `extra_body={"thinking": {"type": "disabled"}}`; no local weights). Fresh installs always default to `DeepSeek (official, required for submission)`.
- **Optional Testing Providers (`official_submission_run: false`):** Local **Ollama**, **OpenRouter**, or a **Custom** OpenAI-compatible server can be used for `$0` testing without a funded DeepSeek key; see [docs/testing-providers.md](docs/testing-providers.md).
- **Remote Processing Disclosure:** Selected input `.md` files and bounded workspace snippets are transmitted to the configured API endpoint. Unrelated host files are never read or sent.
- **API Key Precedence:** Explicit GUI input > provider environment variable (`DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`, or `AGENT_API_KEY`) > per-provider Windows DPAPI current-user store (`%APPDATA%/ArchitectureCodeAgent/key*.dpapi`). Keys are never accepted as CLI arguments and there is **no plaintext persistence fallback**.
- **Cost Estimates:** DeepSeek runs use `Decimal` preflight checks and conservative peak uncached rates observed 2026-12-04 (`$1.32`/1M input, `$0.044`/1M cached input, `$3.96`/1M output). Ollama runs report `cost: $0 (local)`; other non-DeepSeek providers report `cost: unknown (non-DeepSeek provider)` while tracking exact token counts.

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

# Full official generation run (reads DEEPSEEK_API_KEY env, DPAPI store, or interactive getpass)
.\.venv\Scripts\python.exe -m agent_app run `
  --doc examples/space_fractions/Architecture_Documentation.md `
  --views examples/space_fractions/Architecture_View.md `
  --out ./runs --accept-remote-processing

# Launch desktop GUI from source (no arguments)
.\.venv\Scripts\python.exe -m agent_app
```

CLI exit codes: `0` success/valid preprocess, `2` input/config/consent error, `3` `PARTIAL`, `4` `FAILED`, `130` `CANCELLED`.

For `$0` testing without a DeepSeek key (local Ollama, free OpenRouter models, or Google Colab T4 GPU), see [docs/testing-providers.md](docs/testing-providers.md).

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
  - `.\.venv\Scripts\python.exe -m ruff format --check .` -> `66 files already formatted` (exit `0`)
  - `.\.venv\Scripts\python.exe -m pytest --cov=agent_app --cov-branch --cov-report=term-missing` -> **`192 passed, 1 skipped`** (Windows symlink test skipped without elevated privileges), **84% overall branch+statement coverage** (`__init__.py` 100%, `errors.py` 100%, `models.py` 97%, `plantuml.py` 93%, `preprocess.py` 93%, `budget.py` 91%, `report.py` 91%, `context.py` 90%, `llm.py` 89%, `registry.py` 89%, `verify.py` 89%, `plan.py` 87%, `__main__.py` 86%, `engine.py` 86%, `workspace.py` 86%, `coerce.py` 85%, `file_tools.py` 85%, `cli.py` 82%, `events.py` 82%, `config.py` 80%, `feedback.py` 80%, `resources.py` 73%, `runner.py` 72%, `gui.py` 69%).
  - `cd output/space_fractions && python -m pytest -v` -> **`10 passed`** (standalone Tkinter + SQLite Space Fractions desktop application).
- **Windows Build & Smoke Test:**
  - `.\scripts\build.ps1` -> built `dist\ArchitectureCodeAgent.exe` (`21,883,366` bytes, SHA256 `B227CF681F5DFE68C789CEE056A346D688CC9E58C88E14B400EBDAA9076D4BA4`, verified zero bundled `_pytest` modules).
  - `.\scripts\smoke.ps1` -> exit `0`, `{"ok": true, "version": "0.2.6", "checks": {"tk_version": "8.6", "resources": "ok", "dpapi": "ok", "preprocess": "ok"}}`.
- **CI Workflows:** [.github/workflows/ci.yml](.github/workflows/ci.yml) (`ubuntu-latest` + `windows-latest`) and [.github/workflows/windows-build.yml](.github/workflows/windows-build.yml) pinned to exact commit SHAs.
- **Fallback Status:** Not used; the primary Windows onefile desktop `.exe` built and passed self-test.
- **Demo, Testing Providers & Acceptance:** See [docs/demo.md](docs/demo.md), [docs/testing-providers.md](docs/testing-providers.md), and [docs/acceptance.md](docs/acceptance.md).

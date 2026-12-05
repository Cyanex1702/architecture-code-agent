# Delivery & Acceptance Checklist

**Date:** 2026-12-05  
**Version:** `0.1.0`  
**Verification Host:** Windows x64 (`NT 10.0.26300.0`), Python `3.11.5` x64 (`py -3.11`)

## §15 Checklist Status (Verified Evidence Only)

- [x] **Task 1 — Research & Attribution:** All three repositories (`ultraworkers/claw-code`, `Windy3f3f3f3f/how-claude-code-works`, `anthropics/claude-code`) verified live on `2026-12-04` with exact commit SHAs, licenses/caveats, verified paths, and module mappings in [docs/research.md](research.md). Original implementation in `agent_app/`.
- [ ] **Task 1 — Live `deepseek-v4-pro` API Verification:** *Pending manual live run* (`DEEPSEEK_API_KEY` was unset during implementation). Adapter defaults to `https://api.deepseek.com`, `deepseek-v4-pro`, native `tools`, and `extra_body={"thinking": {"type": "disabled"}}` ([agent_app/llm.py](../agent_app/llm.py)), verified with offline mocked/protocol tests in [tests/test_llm.py](../tests/test_llm.py).
- [x] **Task 2 — Windows x64 Onefile Executable Built & Self-Tested:** Built on Windows x64 via [scripts/build.ps1](../scripts/build.ps1) -> `dist\ArchitectureCodeAgent.exe` (`21,832,612` bytes, SHA256 `F1A10DA1D563AA2778DEFDA4CBC75ED88AFE3A404465D9C18CFE79209EBF8D77`, verified free of `_pytest` test modules in `PYZ-00.toc`). [scripts/smoke.ps1](../scripts/smoke.ps1) passed (`exit 0`, `ok: true`, `tk_version: 8.6`, `resources: ok`, `dpapi: ok`, `preprocess: ok`). *Separate Python-free clean Windows VM double-click check remains pending manual execution.*
- [x] **Task 2 — Desktop GUI Controls & Screenshot:** Masked API key (`show="*"`) + Show/Hide + Test connection, opt-in Windows DPAPI key storage + Forget (`%APPDATA%/ArchitectureCodeAgent/key.dpapi`, no plaintext fallback), Markdown doc/view pickers, output parent selector, Run/Stop/Open output folder, Settings modal, 11pt Consolas timestamped bounded 3000-line log, and dynamic phase/budget status bar implemented in [agent_app/gui.py](../agent_app/gui.py), captured on Windows 11 in [docs/assets/gui-screenshot.png](assets/gui-screenshot.png), and tested in [tests/test_gui.py](../tests/test_gui.py).
- [x] **Task 2 — Fallback Status:** Not used (primary Windows `.exe` built and passed self-test).
- [x] **Task 3 — Input Preprocessing & Generality:** Both fixtures validated via [agent_app/preprocess.py](../agent_app/preprocess.py) and [agent_app/plantuml.py](../agent_app/plantuml.py). Space Fractions extracts exact 4 explicit IDs (`FR-1`, `NFR-1`, `ASR-1`, `ASR-2`), 13 diagrams (`1/3/5/2/2`), duplicates, missing `sql/question_ddl.sql`, `99.99%` vs `1%` contradiction, and `ASR-2` traceability gap; generic fixture ([examples/tiny](../examples/tiny)) extracts `FR-1`, `ASR-1`, and 2 diagrams.
- [x] **Task 3 — Output Structure & Verification Gates:** Scoped `run-.../` output with `project/`, `.agent/`, host-owned `RUN_REPORT.md`, mandatory `README.md`, `Dockerfile`, manifest, `docs/traceability.csv`, `docs/architecture-decisions.md`, tests, and hash-invalidated verification (`Verifier` + `CommandRunner`) tested end-to-end with scripted multi-round repair in [tests/test_engine.py](../tests/test_engine.py) and [tests/test_verify_report.py](../tests/test_verify_report.py).
- [x] **Security, Budgets, CLI & CI:** Path/symlink/junction/hardlink/ADS/device-name/case-collision guards ([agent_app/workspace.py](../agent_app/workspace.py)), `Decimal` reservations ([agent_app/budget.py](../agent_app/budget.py)), per-operation execution consent (explicitly not an OS sandbox, [docs/security.md](security.md)), recursive `Redactor` ([agent_app/events.py](../agent_app/events.py)), source CLI ([agent_app/cli.py](../agent_app/cli.py)), and pinned GitHub Actions CI ([.github/workflows/ci.yml](../.github/workflows/ci.yml), [.github/workflows/windows-build.yml](../.github/workflows/windows-build.yml)).
- [x] **Clean Git History & Hygiene:** Local commits per phase on `main`, `.gitignore` excludes `.venv/`, `.venv-build/`, `dist/`, `build/`, credentials, and `Task1.rar`.

---

## Measured Test & Coverage Evidence (2026-12-05)

- **Linter & Formatter:**
  - `.\.venv\Scripts\python.exe -m ruff check .` -> `All checks passed!` (`0` errors)
  - `.\.venv\Scripts\python.exe -m ruff format --check .` -> `51 files already formatted` (`0` formatting diffs)
- **Test Suite & Branch Coverage:** `.\.venv\Scripts\python.exe -m pytest --cov=agent_app --cov-branch --cov-report=term-missing` -> **`132 passed, 1 skipped`** (`test_symlink_rejected_if_supported` skipped due to unprivileged Windows symlink policy), **85% overall coverage**:
  - `models.py`: 100%, `errors.py`: 100%, `report.py`: 98%, `preprocess.py`: 93%, `plantuml.py`: 90%, `context.py`: 90%, `verify.py`: 90%, `budget.py`: 89%, `registry.py`: 89%, `engine.py`: 87%, `plan.py`: 87%, `__main__.py`: 86%, `workspace.py`: 86%, `file_tools.py`: 85%, `llm.py`: 82%, `runner.py`: 82%, `events.py`: 82%, `config.py`: 80%, `cli.py`: 78%, `resources.py`: 69%, `gui.py`: 64%.
- **CLI Preprocess Checks:** `python -m agent_app preprocess` exited `0` on both `examples/space_fractions` (13 diagrams, 4 requirements, 13 warnings) and `examples/tiny` (2 diagrams, 2 requirements, 2 components `InventoryService` & `CatalogStore`, 1 warning).
- **QA Audit Remediation Verified (2026-12-05):** Resolved all 20 offline technical, security, parser, engine-loop, GUI, packaging, and archive-hygiene findings from the 96-check QA Report (`test_engine_real_http_and_real_runner_multi_turn_plan_and_verify_gate` verifies real HTTP + real `pytest` subprocess + `.pytest_cache` exclusion + multi-turn `PLAN` + `VERIFY` phase gate).
- **Pending Manual Checks:**
  1. Live DeepSeek API acceptance run (`scripts/live_smoke.py`) using a valid `DEEPSEEK_API_KEY`, including manual inspection/gameplay of the generated Space Fractions project.
  2. Launching `dist\ArchitectureCodeAgent.exe` on a separate clean Windows 10/11 x64 VM without Python or Node installed.

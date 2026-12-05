# Research & Attribution Notes

**Retrieval date:** 2026-12-04  
**Scope:** Phase 0 verification of the three reference repositories, DeepSeek official API specifications, Python 3.11 x64 packaging compatibility, and pinned CI action revisions.

## Clean-Room & Licensing Policy

Architecture Code Agent is an independent, original Python implementation. No source code is copied from third-party repositories, leaked snapshots, or proprietary distributions. Public visibility on GitHub does not imply open licensing; each reference's actual license and scope caveats are recorded below.

---

## 1. Reference Repositories Verified (2026-12-04)

| Reference | Resolved HEAD SHA | Commit Date (UTC) | License & Caveats | Core Observed Mechanisms | Mapping & Key Differences |
|---|---|---|---|---|---|
| [`ultraworkers/claw-code`](https://github.com/ultraworkers/claw-code) | `0492eb3aa54312eab5ca338b5e7a5d554f86a648` | `2026-11-27T20:46:25Z` | `MIT` (`LICENSE`) | Modular Rust workspace separating API transport, runtime session/permissions/compaction/usage, scoped tools, and SDK event streams; explicit approval tokens and path-scope tests. | Maps to `workspace.py`, `registry.py`, `runner.py`, `budget.py`, `events.py`, `llm.py`. Adapted to Python 3.11 + Tkinter, fixed verification recipes instead of general bash, and no ambient `CLAUDE.md`/`AGENTS.md` auto-loading as instructions. |
| [`Windy3f3f3f3f/how-claude-code-works`](https://github.com/Windy3f3f3f3f/how-claude-code-works) | `b578d1279f6461ab0deccf3b82c9dd0deaceff3b` | `2026-11-29T23:38:05Z` | `MIT` (`LICENSE`) — **Caveat:** third-party explanatory material only; MIT covers these docs, not Claude Code itself. | Deep-dive analysis of `QueryEngine` lifecycle, `query()` loop separation of immutable config vs mutable state, layered tool registration/filtering, defense-in-depth permission rules, and progressive context compression. | Maps to `engine.py`, `registry.py`, `context.py`, `plan.py`, `file_tools.py`. Adapted to a synchronous serial model/tool loop (no async streaming generators, parallel writes, or subagents) and deterministic checkpoint compaction instead of LLM-only summarization. |
| [`anthropics/claude-code`](https://github.com/anthropics/claude-code) & [Architecture Guide](https://code.claude.com/docs/en/how-claude-code-works) | `e57d9b7ab960f16828911520e991df989ca2c3f1` | `2026-12-04T16:31:03Z` | Proprietary (`LICENSE.md`: All rights reserved, Commercial Terms of Service). **Caveat:** public repo does not expose the proprietary runtime source. | Read-eval-act agentic loop, read/write/edit/search/execution tools, tiered permission evaluation (hooks -> deny -> ask -> permission mode -> allow), automatic compaction with persistent state. | Maps to `engine.py` (PREPROCESS/PLAN/GENERATE/VERIFY/REPORT), `file_tools.py`, `runner.py` (per-execution approval), `context.py`, `gui.py`/`cli.py`. Scoped to single-run architecture-to-repo generation with host phase gates, evidence hashing, and no general shell or web-fetch tools. |

### 1.1 `ultraworkers/claw-code`

- **URL:** `https://github.com/ultraworkers/claw-code` (default branch `main`)
- **Verified files & directories:**
  - Top-level docs: `README.md`, `USAGE.md`, `how_to_run.md`, `LICENSE`
  - Workspace manifest: `rust/Cargo.toml`
  - `rust/crates/api/src/`: `client.rs`, `error.rs`, `http_client.rs`, `prompt_cache.rs`, `providers/openai_compat.rs`
  - `rust/crates/runtime/src/`: `conversation.rs`, `permissions.rs`, `permission_enforcer.rs`, `policy_engine.rs`, `approval_tokens.rs`, `file_ops.rs`, `bash.rs`, `bash_validation.rs`, `compact.rs`, `summary_compression.rs`, `usage.rs`, `sandbox.rs`, `session.rs`
  - `rust/crates/tools/src/`: `lib.rs`, `lane_completion.rs`, and `rust/crates/tools/tests/path_scope_enforcement.rs`
  - `rust/crates/sdk/src/`: `registry.rs`, `session/events.rs`, `session/reconciliation.rs`
- **Mechanism paraphrase:** Separates provider HTTP/OpenAI-compatible transport from a central runtime enforcing permission policies, approval tokens, usage tracking, session state, and path-scoped file/command tools, with offline `doctor` and `config validate` diagnostics.
- **Our implementation & differences:**
  - `workspace.py` & `file_tools.py`: enforces strict relative POSIX path checks, symlink/junction/reparse-point/hardlink rejection, case-collision detection, and SHA256 optimistic concurrency.
  - `registry.py` & `runner.py`: replaces arbitrary `bash` validation with five fixed `Recipe` enums (`PY_INSTALL`, `PY_TEST`, `NODE_LOCK`, `NODE_INSTALL`, `NODE_TEST`) gated by phase and explicit per-operation/per-hash user consent.
  - `events.py` & `budget.py`: structured redacted `RunEvent` queue and `Decimal`-based token/cost/attempt reservations.
  - Unlike Claw, our shipped agent never loads ambient `CLAUDE.md` or `AGENTS.md` files into system prompts.

### 1.2 `Windy3f3f3f3f/how-claude-code-works`

- **URL:** `https://github.com/Windy3f3f3f3f/how-claude-code-works` (default branch `main`)
- **Verified files & sections:**
  - `en/docs/01-overview.md`: §1.3 Core Design Principles (defense-in-depth security, centralized state + immutable updates, progressive compression).
  - `en/docs/02-agent-loop.md`: §2.3 `QueryEngine` lifecycle (`submitMessage()`), §2.4 `query()` core loop separating immutable configuration parameters from mutable loop state.
  - `en/docs/04-tool-system.md`: §4.1 tool interface definition, §4.2 layered tool registration and runtime context filtering, §4.4 tool execution lifecycle and structured error propagation.
  - `en/docs/11-permission-security.md`: §12.1–12.3 defense-in-depth architecture, permission modes (`default`, `plan`, etc.), and rule matching.
  - Additional chapters observed in tree: `03-context-engineering.md`, `05-code-editing-strategy.md`, `10-plan-mode.md`, `15-task-system.md`.
- **License caveat:** `LICENSE` is MIT for this documentation repository only; it is third-party architectural analysis and does not grant open-source rights over Anthropic's Claude Code.
- **Our implementation & differences:**
  - `engine.py` & `registry.py`: mirrors the serial model/tool iteration loop, immutable `RunRequest`/`Settings` vs. per-run mutable state, phase-filtered tool schemas (`schemas(phase)`), and structured `ToolResult` feedback.
  - `context.py` & `plan.py`: replaces async generator streaming and LLM-synthesized compaction summaries with synchronous worker calls and deterministic compaction backed by an authoritative host `checkpoint.json` and `plan.json`.

### 1.3 `anthropics/claude-code` & Official Architecture Guide

- **URLs:** `https://github.com/anthropics/claude-code` (default branch `main`) and `https://code.claude.com/docs/en/how-claude-code-works`
- **Verified repo contents:** `README.md`, `CHANGELOG.md`, `SECURITY.md`, `LICENSE.md`, `plugins/`, `examples/`, `scripts/`.
- **License & scope caveat:** `LICENSE.md` states `© Anthropic PBC. All rights reserved. Use is subject to Anthropic's Commercial Terms of Service`. The public GitHub repository hosts docs, plugins, and examples rather than the full proprietary runtime harness.
- **Mechanism paraphrase (from official docs):** An autonomous read-eval-act loop feeds prompt + context + tool schemas to the model, dispatches requested file/search/command tools under a sequential permission check (`Hooks -> Deny -> Ask -> Permission Mode -> Allow`), returns results, and compacts older turns when approaching context limits while keeping durable state on disk.
- **Our implementation & differences:**
  - `engine.py`: structures the run into explicit host-transitioned phases (`PREPROCESS -> PLAN -> GENERATE -> VERIFY -> REPORT`) rather than an open-ended interactive terminal REPL.
  - `verify.py` & `report.py`: adds host-owned artifact gates, SHA256-invalidated verification evidence, and `RUN_REPORT.md` generation.
  - Omits web fetch/search, MCP servers, hooks, and subagents in the shipped desktop agent to keep the attack surface and verification boundary small.

---

## 2. DeepSeek Official API & Pricing Verification (2026-12-04)

**No paid or live API calls were executed in Phase 0.** Facts verified against official DeepSeek documentation (`api-docs.deepseek.com`):

- **Base URL:** `https://api.deepseek.com` (official OpenAI-compatible TLS endpoint).
- **Mandatory model ID:** `deepseek-v4-pro` (official API only, no local weight deployment; never substitute `deepseek-chat` or Flash models).
- **Native tool calls:** `deepseek-v4-pro` supports native function/tool calling (`tools`, `tool_choice="auto"`) in both thinking and non-thinking modes. All tool arguments returned by the model are still validated locally with JSON Schema Draft 2020-12.
- **Thinking mode control:** Thinking mode is enabled by default on DeepSeek V4. In v1, non-thinking mode is explicitly requested via:
  ```python
  extra_body = {"thinking": {"type": "disabled"}}
  ```
  This avoids multi-turn `reasoning_content` replay requirements (where omitting `reasoning_content` in thinking mode can trigger HTTP 400) and ensures reasoning traces are never logged or persisted. Note that in non-thinking mode `top_p` behaves normally (unlike thinking mode where it is fixed).
- **Observed pricing (2026-12-04, estimates only — not invoices):**
  - **Peak hours** (Mon–Fri 01:00–04:00 & 06:00–10:00 UTC):
    - Input (cache miss): `$1.32` / 1M tokens
    - Input (cache hit): `$0.044` / 1M tokens
    - Output: `$3.96` / 1M tokens
  - **Off-peak hours** (10:00–01:00 UTC, weekends & Chinese public holidays):
    - Input (cache miss): `$0.66` / 1M tokens
    - Input (cache hit): `$0.022` / 1M tokens
    - Output: `$1.98` / 1M tokens
  - **Budgeting rule:** Preflight reservations in `budget.py` use `Decimal` and conservative peak uncached rates (`$1.32` input / `$3.96` output per 1M tokens).

---

## 3. Platform, Packaging & Dependency Verification (2026-12-04)

- **Local Windows host inspected:**
  - OS: Windows x64 (`Microsoft Windows NT 10.0.26300.0`)
  - Python 3.11 target: `3.11.5` (64-bit, `Tkinter 8.6`, `pip 23.2.1`) via `py -3.11`
  - Secondary runtime for Node adapter tests: Node.js `v24.16.0`, npm `10.8.2`
  - Git: `2.45.1.windows.1`; Docker CLI present
- **PyInstaller compatibility:** `pyinstaller==6.22.3` (win_amd64 wheel) officially supports Python `>=3.8,<3.16` (including Python 3.11 x64) and Windows `--onefile` builds (`console=False`). Must be built on Windows x64 (not cross-compiled from Linux).
- **Critical `openai` / `httpx` version finding:**
  - `openai==3.63.0` switched its HTTP dependency to `httpx2<3,>=2.12.0`.
  - `openai==2.54.0` requires `httpx<1,>=0.23.0` and `requires_python>=3.10`, matching our explicit `httpx.Timeout(...)` dependency requirement.
  - Therefore, Phase 1 pins `openai==2.54.0` with `httpx==0.29.0` (to be verified in a clean Python 3.11 venv via `pip install`).
- **GitHub Actions verified versions & commit SHAs:**
  - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`
  - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0`
  - `actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2`

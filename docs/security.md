# Security & Threat Model

**Status:** Phase 0 Security Specification (2026-12-04)

## 1. Trust Boundaries

Architecture Code Agent operates across four untrusted boundaries:
1. **Input Documents (`*.md` and embedded PlantUML / YAML / SQL / CSV):** Treated strictly as untrusted data. Never executed, never fetched over URLs, never followed via `!include` / `!includeurl` / file paths, and never injected as `system` role prompts.
2. **Remote LLM Responses (`deepseek-v4-pro`):** Treated as untrusted proposals. All tool calls undergo local JSON Schema Draft 2020-12 validation (rejecting unknown keys, duplicate JSON keys, NaN/Infinity, oversized payloads, wrong phases, and duplicate/conflicting call IDs).
3. **Generated Source & Package Manifests:** Treated as untrusted code. Never executed during `PREPROCESS`, `PLAN`, or `GENERATE`, and never read as instructions to the agent (even if named `AGENTS.md` or `README.md`).
4. **Remote Transmission Boundary:** Selected input Markdown files and bounded workspace snippets are transmitted over TLS to `https://api.deepseek.com`. The GUI displays a clear notice and requires explicit user action (`Run`); CLI requires `--accept-remote-processing`. Unrelated host files are never read or transmitted.

---

## 2. Credential & Settings Protection

- **Precedence:** Explicit UI/runtime input > `DEEPSEEK_API_KEY` environment variable > Windows DPAPI saved blob. API keys are **never** accepted as CLI command-line arguments.
- **Storage location:** `%APPDATA%/ArchitectureCodeAgent/config.json` (non-secret settings) and `%APPDATA%/ArchitectureCodeAgent/key.dpapi` (opt-in encrypted API key). Never stored in `_MEIPASS`, the executable folder, repo files, or `.agent/` run artifacts.
- **Encryption:** Windows DPAPI current-user protection (`win32crypt.CryptProtectData` / `CryptUnprotectData` via `pywin32`), written atomically. **No plaintext fallback** — if DPAPI protection is unavailable (or on non-Windows without a verified secure backend), key persistence is disabled and keys remain in memory for the current session only.
- **Lifecycle:**
  - `Remember securely on this Windows account` is opt-in (unchecked by default).
  - `Forget saved key` deletes `key.dpapi` and clears the masked entry (`show="*"`).
  - Corrupt `config.json` falls back to safe defaults with a warning; corrupt `key.dpapi` fails safe and prompts reentry.
- **Redaction:** `Redactor` recursively scrubs known API keys, authorization headers, and heuristic token/secret patterns from all `RunEvent` records, `events.jsonl`, `RUN_REPORT.md`, GUI logs, and error dialogs. Provider reasoning text (`reasoning_content`) and full HTTP response bodies are never persisted or displayed.

---

## 3. Workspace & Filesystem Containment

Model file tools (`list_dir`, `read_file`, `write_file`, `edit_file`) operate strictly inside `<selected-output>/run-.../project/`.

- **Path validation:** Relative POSIX separators only (`/`). Rejects:
  - Absolute paths, `..` traversal, empty segments, backslashes (`\`), drive prefixes (`C:`), UNC paths (`\\...`), colons / NTFS Alternate Data Streams (`foo:bar`), NUL and control characters, trailing dots or spaces, Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, including extensions and superscript digits), Windows forbidden characters (`<>:"|?*`), paths >240 chars, and case-fold collisions on all OSes.
- **Link & race guards:** Root is resolved once; every target is verified with `is_relative_to(root)`, and every existing ancestor is checked via `lstat` and Windows reparse-point attributes to reject symlinks, junctions, reparse points, and hardlinked regular files (`st_nlink > 1`). Checks repeat immediately before reads/writes and atomic temp-sibling + `os.replace`.
- **Protected paths & secret detection:** Blocks `.agent`, `.git`, `.venv`, `node_modules`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.env`, `.npmrc`, `.yarnrc*`, `.pypirc`, `pip.conf`, `pip.ini`, private keys, and credential-named files (`.env.example` allowed with placeholders only). Rejects binary/invalid UTF-8 content and heuristic secret values in generated writes.
- **Quotas:** 20 MiB total generated source, max 500 files, 256 KiB per UTF-8 text file, 24 KiB per tool result, 512 KiB tool arguments.
- **Known limitation (TOCTOU):** Because checks are user-space, a local attacker with write access to the output directory could race between `lstat` and file open. Mitigation: create an exclusive fresh run directory and run against untrusted inputs inside an isolated account or disposable VM.

---

## 4. Verification Execution Policy (Explicitly Not an OS Sandbox)

**Critical Disclosure:** An allow-listed command enum and `cwd=project` are **not an OS sandbox**. Once approved, `PY_INSTALL`, `PY_TEST`, `NODE_LOCK`, `NODE_INSTALL`, and `NODE_TEST` execute package resolvers or generated test code with the **full privileges of the current Windows user account** (including local filesystem and network access).

- **Default off:** Verification execution is disabled by default (`allow_execution=False`).
- **Per-operation consent:** Even when enabled, every actual execution triggers an approval prompt displaying: exact recipe, resolved `argv`, `cwd`, current source manifest SHA256, summary of dependencies/test script, network-access warning, and current-user privilege warning. Approvals apply to that single operation and current manifest hash only (never remembered globally). Denied recipes are recorded as `skipped` and are not re-prompted repeatedly for the same state.
- **CLI non-interactive gate:** `--allow-execution` still prompts per recipe; `--approve-reviewed-execution` is strictly for isolated CI or pre-reviewed environments and is logged in `verification.json` / `RUN_REPORT.md`.
- **Fixed recipe list (`runner.py`):**
  - `PY_INSTALL`: create `.venv` via `[python, "-m", "venv", <venv>]`, then `<venv-python> -m pip install --isolated --disable-pip-version-check -r requirements.txt` (pre-checks `requirements.txt` against a strict PEP 508 package-name allow-list and rejects all `-*` option flags including `-r`/`-c`/`--trusted-host`, local archive filenames `.whl`/`.zip`/`.tar.gz`/`.tgz`/`.tar.bz2`, `@` URLs, VCS refs, local paths, editable installs, and `pip.conf`/`pip.ini`/`.pypirc`).
  - `PY_TEST`: `<venv-python> -m pytest -q` (with `PYTEST_ADDOPTS=-p no:cacheprovider`).
  - `NODE_LOCK`: `<node> <npm-cli.js> install --package-lock-only --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/` (recursively validates semver specs including prerelease/build tags across `dependencies`, `devDependencies`, `optionalDependencies`, `peerDependencies`, and `overrides`, rejecting tarballs, URLs, git/file/link protocols, and `.npmrc`/`.yarnrc*`).
  - `NODE_INSTALL`: `<node> <npm-cli.js> ci --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/` (blocks direct model writes to `package-lock.json`/`npm-shrinkwrap.json`/`yarn.lock`, requires `package-lock.json` to match the hash generated by `NODE_LOCK` in the same run, and validates every `resolved` URL starts with `https://registry.npmjs.org/` with a non-empty `integrity` hash).
  - `NODE_TEST`: `<node> <npm-cli.js> test --ignore-scripts` (pre-inspects `package.json` test script; `--ignore-scripts` does not restrict the test script itself).
- **Trusted interpreter resolution:** Resolves `py.exe -3.11` / explicit user-configured Python or installed `node.exe` + `npm-cli.js` outside `project/` and `cwd`. **Never** uses frozen `sys.executable` as a Python interpreter or `cmd.exe`/`powershell.exe`/shell strings (`shell=False`, `CREATE_NO_WINDOW`).
- **Child environment & cleanup:** Passes a curated environment omitting `DEEPSEEK_API_KEY`, tokens, proxy credentials, and `PYTHONPATH`. Uses Windows Job Objects (`kill-on-close` where practical) plus `psutil` recursive tree termination on timeout/Stop/close. Detached hostile processes cannot be guaranteed terminated without OS containerization; disposable VM execution is recommended for untrusted inputs.

---

## 5. Operational Safeguards & Documented Limitations

- **Hard run budgets:** 60 HTTP attempts, 180 tool calls, 20 min wall clock, 1M cumulative tokens, USD 3.00 peak estimated cost cap, 48K input context target, 8,192 output tokens/turn, max 3 repair cycles, max 2 compactions without progress. Cost caps are best-effort preflight/settlement estimates using `Decimal`, not a provider billing guarantee.
- **Unsigned Windows binary:** `ArchitectureCodeAgent.exe` is unsigned and will trigger Windows SmartScreen warnings on first launch; verify SHA256 checksums before execution.
- **Verification honesty:** Passing local unit tests demonstrates MVP behavior under controlled inputs; it does not certify production SLA (`99.99%` uptime), 1,000-user concurrency, HA replication, or penetration-test security.

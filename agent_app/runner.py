"""Allow-listed verification command runner with explicit consent and process tree cleanup."""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import psutil

from .errors import PolicyError
from .events import Redactor
from .models import ApprovalRequest, Approve, Cancel, Emit, Phase, RunEvent, utc_now_iso
from .workspace import Workspace, sha256_bytes

MAX_CAPTURE_BYTES = 1024 * 1024  # 1 MiB combined output cap
TAIL_CHARS = 4096

_SAFE_PIP_REQ_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?:\[[A-Za-z0-9_, -]+\])?\s*"
    r"(?:(?:~=|==|!=|<=|>=|<|>|===)\s*[A-Za-z0-9.*+_!-]+"
    r"(?:\s*,\s*(?:~=|==|!=|<=|>=|<|>|===)\s*[A-Za-z0-9.*+_!-]+)*)?"
    r"(?:\s*;\s*[^#@\r\n\\]+)?$"
)
_LOCAL_ARCHIVE_SUFFIXES = (
    ".whl",
    ".zip",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tar.xz",
    ".tar",
    ".egg",
)
_SAFE_NPM_SEMVER_TOKEN_RE = re.compile(
    r"^(?:\*|[~^>=<]*[0-9xX]+(?:\.[0-9xX]+){0,2}"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$"
)
_NPM_REGISTRY_PREFIX = "https://registry.npmjs.org/"


def _is_safe_npm_semver(spec: str) -> bool:
    branches = spec.split("||")
    if not branches:
        return False
    for branch in branches:
        tokens = [t for t in branch.strip().split() if t]
        if not tokens:
            return False
        for idx, tok in enumerate(tokens):
            if tok == "-":
                if idx == 0 or idx == len(tokens) - 1:
                    return False
                continue
            if not _SAFE_NPM_SEMVER_TOKEN_RE.match(tok):
                return False
    return True


class Recipe(StrEnum):
    PY_INSTALL = "PY_INSTALL"
    PY_TEST = "PY_TEST"
    NODE_LOCK = "NODE_LOCK"
    NODE_INSTALL = "NODE_INSTALL"
    NODE_TEST = "NODE_TEST"


@dataclass(slots=True)
class CommandResult:
    recipe: str
    argv_display: list[str]
    exit_code: int
    duration_ms: int
    stdout_tail: str
    stderr_tail: str
    timed_out: bool
    cancelled: bool
    skipped: bool
    workspace_hash: str
    evidence_id: str
    manifest_file_hash: str = ""


def _is_under(path: Path, parent: Path) -> bool:
    try:
        return path.resolve(strict=False).is_relative_to(parent.resolve(strict=False))
    except OSError:
        return False


def _is_trusted_binary(candidate: Path, project_root: Path, *, allow_cwd: bool = False) -> bool:
    if not candidate.is_file():
        return False
    if _is_under(candidate, project_root):
        return False
    if not allow_cwd and _is_under(candidate, Path.cwd().resolve(strict=False)):
        return False
    return True


def _resolve_trusted_python(project_root: Path) -> Path | None:
    if sys.platform == "win32":
        py_launcher = shutil.which("py")
        if py_launcher and _is_trusted_binary(Path(py_launcher), project_root):
            try:
                proc = subprocess.run(
                    [py_launcher, "-3.11", "-c", "import sys; print(sys.executable)"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    cand = Path(proc.stdout.strip())
                    if _is_trusted_binary(cand, project_root):
                        return cand
            except OSError:
                pass

    # Fallback: scan PATH excluding project and cwd (never frozen sys.executable)
    path_dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    for d in path_dirs:
        dp = Path(d)
        if _is_under(dp, project_root) or _is_under(dp, Path.cwd()):
            continue
        exe_name = "python.exe" if sys.platform == "win32" else "python3"
        cand = dp / exe_name
        if _is_trusted_binary(cand, project_root):
            return cand
    if not getattr(sys, "frozen", False):
        cand = Path(sys.executable)
        if _is_trusted_binary(cand, project_root):
            return cand
    return None


def _resolve_trusted_node(project_root: Path) -> tuple[Path | None, Path | None]:
    path_dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    exe_name = "node.exe" if sys.platform == "win32" else "node"
    for d in path_dirs:
        dp = Path(d)
        if _is_under(dp, project_root) or _is_under(dp, Path.cwd()):
            continue
        node_cand = dp / exe_name
        if _is_trusted_binary(node_cand, project_root):
            npm_cli = node_cand.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
            if not npm_cli.is_file() and sys.platform != "win32":
                npm_cli = (
                    node_cand.parent.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
                )
            if npm_cli.is_file():
                return node_cand, npm_cli
    return None, None


class CommandRunner:
    """Executes fixed verification recipes with consent, curated env, and tree cleanup."""

    def __init__(
        self,
        workspace: Workspace,
        cancel: Cancel,
        approve: Approve,
        emit: Emit,
        redactor: Redactor,
        *,
        allow_execution: bool = False,
        python_executable: Path | None = None,
        node_executable: Path | None = None,
        npm_cli_js: Path | None = None,
        popen_factory: Callable[..., Any] | None = None,
        remaining_seconds_fn: Callable[[], float] | None = None,
    ) -> None:
        self._workspace = workspace
        self._cancel = cancel
        self._approve = approve
        self._emit = emit
        self._redactor = redactor
        self._allow_execution = allow_execution
        self._popen_factory = popen_factory or subprocess.Popen
        self._remaining_seconds_fn = remaining_seconds_fn

        self._explicit_python = python_executable is not None
        self._explicit_node = node_executable is not None
        self._python = (
            python_executable
            if python_executable is not None
            else _resolve_trusted_python(workspace.project)
        )
        if node_executable is not None:
            self._node = node_executable
            self._npm_cli = npm_cli_js or (
                node_executable.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
            )
        else:
            self._node, self._npm_cli = _resolve_trusted_node(workspace.project)

        self._denied: set[tuple[str, str]] = set()
        self._trusted_lock_hash: str | None = None
        self._cmd_counter = 0
        self._lock = threading.Lock()
        self._active_proc: Any = None
        self._job_handle: Any = None
        self._active_token: str | None = None
        self._pre_spawn_child_pids: set[int] = set()

    def available_recipes(self) -> list[str]:
        recipes: list[str] = []
        if self._python is not None and _is_trusted_binary(
            self._python, self._workspace.project, allow_cwd=self._explicit_python
        ):
            recipes.extend([Recipe.PY_INSTALL.value, Recipe.PY_TEST.value])
        if (
            self._node is not None
            and self._npm_cli is not None
            and _is_trusted_binary(
                self._node, self._workspace.project, allow_cwd=self._explicit_node
            )
            and self._npm_cli.is_file()
        ):
            recipes.extend(
                [Recipe.NODE_LOCK.value, Recipe.NODE_INSTALL.value, Recipe.NODE_TEST.value]
            )
        return recipes

    def _venv_python(self) -> Path:
        if sys.platform == "win32":
            return self._workspace.project / ".venv" / "Scripts" / "python.exe"
        return self._workspace.project / ".venv" / "bin" / "python"

    def _review_requirements(self) -> tuple[str, str]:
        for forbidden_cfg in ("pip.conf", "pip.ini", ".pypirc"):
            if (self._workspace.project / forbidden_cfg).exists():
                raise PolicyError(
                    "POLICY_DENIED",
                    f"Forbidden pip configuration file in project: {forbidden_cfg}",
                )
        req_path = self._workspace.project / "requirements.txt"
        if not req_path.is_file():
            raise PolicyError("RUNTIME_MISSING", "requirements.txt does not exist.")
        raw = req_path.read_bytes()
        text = raw.decode("utf-8", errors="strict")
        lines: list[str] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            code_part = line.split("#", 1)[0].strip()
            if not code_part:
                continue
            low = code_part.lower()
            pkg_head = re.split(r"[\s\[<>=!~;]", code_part, maxsplit=1)[0].lower()
            if (
                code_part.startswith("-")
                or "\\" in code_part
                or "/" in code_part
                or "@" in code_part
                or ".." in code_part
                or "://" in low
                or any(low.startswith(p) for p in ("git+", "hg+", "svn+", "bzr+", "file:"))
                or pkg_head.endswith(_LOCAL_ARCHIVE_SUFFIXES)
                or low.endswith(_LOCAL_ARCHIVE_SUFFIXES)
                or not _SAFE_PIP_REQ_RE.match(code_part)
            ):
                raise PolicyError(
                    "POLICY_DENIED",
                    f"Unsafe dependency specification on requirements.txt line {idx}: {code_part}",
                )
            lines.append(code_part)
        if not lines:
            raise PolicyError("RUNTIME_MISSING", "requirements.txt contains no packages.")
        return sha256_bytes(raw), ", ".join(lines[:10])

    def _check_npm_spec_obj(self, obj: Any, context: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                self._check_npm_spec_obj(v, f"{context}.{k}")
            return
        if not isinstance(obj, str):
            raise PolicyError("POLICY_DENIED", f"Non-string npm dependency spec at {context}.")
        spec = obj.strip()
        if (
            not spec
            or ":" in spec
            or "/" in spec
            or "\\" in spec
            or "@" in spec
            or ".tgz" in spec.lower()
            or not _is_safe_npm_semver(spec)
        ):
            raise PolicyError(
                "POLICY_DENIED",
                f"Unsafe npm dependency spec for {context}: {obj}",
            )

    def _validate_lock_deps(self, deps: dict[str, Any], context: str) -> None:
        for name, entry in deps.items():
            if not isinstance(entry, dict):
                raise PolicyError("POLICY_DENIED", f"Invalid lockfile entry at {context}.{name}.")
            if entry.get("link"):
                raise PolicyError("POLICY_DENIED", f"Linked dependency forbidden: {context}.{name}")
            if not entry.get("bundled"):
                resolved = entry.get("resolved")
                integrity = entry.get("integrity")
                if not isinstance(resolved, str) or not resolved.startswith(_NPM_REGISTRY_PREFIX):
                    raise PolicyError(
                        "POLICY_DENIED",
                        f"Unsafe resolved URL in package-lock.json at {context}.{name}: {resolved}",
                    )
                if not isinstance(integrity, str) or not integrity.strip():
                    raise PolicyError(
                        "POLICY_DENIED",
                        f"Missing integrity hash in package-lock.json at {context}.{name}.",
                    )
            nested = entry.get("dependencies")
            if isinstance(nested, dict):
                self._validate_lock_deps(nested, f"{context}.{name}.dependencies")

    def _review_package_lock(self) -> None:
        for forbidden_lock in ("npm-shrinkwrap.json", "yarn.lock"):
            if (self._workspace.project / forbidden_lock).exists():
                raise PolicyError(
                    "POLICY_DENIED",
                    f"Forbidden lockfile in project: {forbidden_lock}",
                )
        lock_path = self._workspace.project / "package-lock.json"
        if not lock_path.is_file():
            raise PolicyError("RUNTIME_MISSING", "package-lock.json missing; run NODE_LOCK first.")
        raw = lock_path.read_bytes()
        lock_hash = sha256_bytes(raw)
        if self._trusted_lock_hash is None or lock_hash != self._trusted_lock_hash:
            raise PolicyError(
                "POLICY_DENIED",
                "package-lock.json was not generated by NODE_LOCK in this run.",
            )
        try:
            data = json.loads(raw.decode("utf-8", errors="strict"))
        except Exception as exc:
            raise PolicyError("POLICY_DENIED", f"Invalid package-lock.json: {exc}") from exc
        if not isinstance(data, dict):
            raise PolicyError("POLICY_DENIED", "package-lock.json must be a JSON object.")

        packages = data.get("packages")
        if packages is not None:
            if not isinstance(packages, dict):
                raise PolicyError("POLICY_DENIED", "Invalid packages section in package-lock.json.")
            for pkg_key, entry in packages.items():
                if pkg_key == "":
                    continue
                if not isinstance(entry, dict):
                    raise PolicyError(
                        "POLICY_DENIED", f"Invalid lockfile package entry: {pkg_key!r}"
                    )
                if entry.get("link"):
                    raise PolicyError("POLICY_DENIED", f"Linked package forbidden: {pkg_key!r}")
                if entry.get("inBundle") or entry.get("bundled"):
                    continue
                resolved = entry.get("resolved")
                integrity = entry.get("integrity")
                if not isinstance(resolved, str) or not resolved.startswith(_NPM_REGISTRY_PREFIX):
                    raise PolicyError(
                        "POLICY_DENIED",
                        f"Unsafe resolved URL in package-lock.json for {pkg_key!r}: {resolved}",
                    )
                if not isinstance(integrity, str) or not integrity.strip():
                    raise PolicyError(
                        "POLICY_DENIED",
                        f"Missing integrity hash in package-lock.json for {pkg_key!r}.",
                    )

        deps = data.get("dependencies")
        if deps is not None:
            if not isinstance(deps, dict):
                raise PolicyError(
                    "POLICY_DENIED", "Invalid dependencies section in package-lock.json."
                )
            self._validate_lock_deps(deps, "dependencies")

    def _review_package_json(self, *, require_test: bool) -> tuple[str, str]:
        for forbidden_rc in (".npmrc", ".yarnrc", ".yarnrc.yml", ".yarnrc.yaml"):
            if (self._workspace.project / forbidden_rc).exists():
                raise PolicyError(
                    "POLICY_DENIED",
                    f"Forbidden npm configuration file in project: {forbidden_rc}",
                )
        pkg_path = self._workspace.project / "package.json"
        if not pkg_path.is_file():
            raise PolicyError("RUNTIME_MISSING", "package.json does not exist.")
        raw = pkg_path.read_bytes()
        data = json.loads(raw.decode("utf-8", errors="strict"))
        if not isinstance(data, dict):
            raise PolicyError("INVALID_ARGS", "package.json must be a JSON object.")
        for sec in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
            "overrides",
        ):
            deps = data.get(sec)
            if deps is not None:
                if not isinstance(deps, dict):
                    raise PolicyError("POLICY_DENIED", f"Invalid {sec} section in package.json.")
                self._check_npm_spec_obj(deps, sec)
        test_script = str((data.get("scripts") or {}).get("test", "")).strip()
        if require_test and not test_script:
            raise PolicyError("RUNTIME_MISSING", "package.json defines no scripts.test.")
        return sha256_bytes(raw), test_script or "package.json dependencies"

    def _curated_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        keep = (
            "SYSTEMROOT",
            "WINDIR",
            "COMSPEC",
            "PATHEXT",
            "TEMP",
            "TMP",
            "LOCALAPPDATA",
            "USERPROFILE",
            "HOME",
        )
        for key in keep:
            val = os.environ.get(key)
            if val:
                env[key] = val

        # Curated PATH excluding project/cwd
        safe_dirs: list[str] = []
        cwd = Path.cwd().resolve(strict=False)
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if not d:
                continue
            dp = Path(d)
            if _is_under(dp, self._workspace.project) or _is_under(dp, cwd):
                continue
            safe_dirs.append(d)
        env["PATH"] = os.pathsep.join(safe_dirs)

        cache_dir = self._workspace.meta / "runner_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        empty_npmrc = cache_dir / "empty.npmrc"
        empty_npmrc.write_text("", encoding="utf-8")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTEST_ADDOPTS"] = "-p no:cacheprovider"
        env["PIP_NO_INPUT"] = "1"
        env["PIP_ISOLATED"] = "1"
        env["PIP_CACHE_DIR"] = str(cache_dir / "pip")
        env["PIP_CONFIG_FILE"] = "NUL" if sys.platform == "win32" else "/dev/null"
        env["npm_config_cache"] = str(cache_dir / "npm")
        env["npm_config_userconfig"] = str(empty_npmrc)
        env["npm_config_registry"] = "https://registry.npmjs.org/"
        env["npm_config_update_notifier"] = "false"
        return env

    def _next_evidence_id(self) -> str:
        self._cmd_counter += 1
        return f"CMD-{self._cmd_counter:03d}"

    def _spawn_and_wait(
        self,
        argv: list[str],
        env: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[int, str, str, bool, bool]:
        if sys.platform.startswith("linux"):
            try:
                ctypes.CDLL("libc.so.6").prctl(36, 1, 0, 0, 0)
            except Exception:
                pass

        spawn_token = uuid.uuid4().hex
        child_env = dict(env)
        child_env["_ACA_RUNNER_TOKEN"] = spawn_token

        pre_pids: set[int] = set()
        if sys.platform != "win32":
            try:
                pre_pids = {c.pid for c in psutil.Process(os.getpid()).children(recursive=True)}
            except Exception:
                pre_pids = set()

        kwargs: dict[str, Any] = {
            "cwd": str(self._workspace.project),
            "env": child_env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "shell": False,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            kwargs["start_new_session"] = True

        proc = self._popen_factory(argv, **kwargs)
        with self._lock:
            self._active_proc = proc
            self._active_token = spawn_token
            self._pre_spawn_child_pids = pre_pids
            if sys.platform == "win32":
                try:
                    import win32api  # type: ignore[import-untyped]
                    import win32job  # type: ignore[import-untyped]

                    job = win32job.CreateJobObject(None, "")
                    info = win32job.QueryInformationJobObject(
                        job, win32job.JobObjectExtendedLimitInformation
                    )
                    info["BasicLimitInformation"]["LimitFlags"] |= (
                        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    )
                    win32job.SetInformationJobObject(
                        job, win32job.JobObjectExtendedLimitInformation, info
                    )
                    proc_handle = getattr(proc, "_handle", None)
                    if proc_handle:
                        win32job.AssignProcessToJobObject(job, proc_handle)
                        self._job_handle = job
                    else:
                        win32api.CloseHandle(job)
                except Exception:
                    self._job_handle = None

        out_buf = bytearray()
        err_buf = bytearray()
        buf_lock = threading.Lock()
        total_captured = 0

        def drain(stream: Any, target: bytearray) -> None:
            nonlocal total_captured
            if stream is None:
                return
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    with buf_lock:
                        room = MAX_CAPTURE_BYTES - total_captured
                        if room > 0:
                            take = chunk[:room]
                            target.extend(take)
                            total_captured += len(take)
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=drain, args=(proc.stdout, out_buf), daemon=True)
        t_err = threading.Thread(target=drain, args=(proc.stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + max(0.1, timeout_seconds)
        timed_out = False
        cancelled = False
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            if self._cancel.is_set():
                cancelled = True
                self.terminate()
                break
            if time.monotonic() >= deadline:
                timed_out = True
                self.terminate()
                break
            time.sleep(0.05)

        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        exit_code = proc.poll()
        if exit_code is None:
            exit_code = -1

        with self._lock:
            self._active_proc = None
            self._active_token = None
            self._pre_spawn_child_pids = set()
            if self._job_handle is not None and sys.platform == "win32":
                try:
                    import win32api  # type: ignore[import-untyped]

                    win32api.CloseHandle(self._job_handle)
                except Exception:
                    pass
                self._job_handle = None

        stdout_tail = self._redactor.clean_str(
            bytes(out_buf).decode("utf-8", errors="replace")[-TAIL_CHARS:]
        )
        stderr_tail = self._redactor.clean_str(
            bytes(err_buf).decode("utf-8", errors="replace")[-TAIL_CHARS:]
        )
        return int(exit_code), stdout_tail, stderr_tail, timed_out, cancelled

    def run(self, recipe: str, timeout_seconds: int) -> CommandResult:
        """Validate recipe, obtain explicit per-operation consent, and execute."""
        if recipe not in {r.value for r in Recipe}:
            raise PolicyError("INVALID_ARGS", f"Unknown verification recipe: {recipe!r}")
        available = set(self.available_recipes())
        if recipe not in available:
            raise PolicyError("RUNTIME_MISSING", f"Required runtime for {recipe} is unavailable.")

        snap = self._workspace.snapshot()
        ws_hash = snap["manifest_hash"]
        manifest_hash = ""
        summary = ""
        argv_steps: list[list[str]] = []

        if recipe == Recipe.PY_INSTALL.value:
            assert self._python is not None
            manifest_hash, summary = self._review_requirements()
            venv_py = self._venv_python()
            if not venv_py.is_file():
                argv_steps.append(
                    [str(self._python), "-m", "venv", str(self._workspace.project / ".venv")]
                )
            argv_steps.append(
                [
                    str(venv_py),
                    "-m",
                    "pip",
                    "install",
                    "--isolated",
                    "--disable-pip-version-check",
                    "-r",
                    "requirements.txt",
                ]
            )
            default_max = 300
        elif recipe == Recipe.PY_TEST.value:
            manifest_hash, summary = self._review_requirements()
            venv_py = self._venv_python()
            if not venv_py.is_file():
                raise PolicyError("RUNTIME_MISSING", "Project .venv missing; run PY_INSTALL first.")
            has_tests = (self._workspace.project / "tests").is_dir() or any(
                p.startswith("test_") or "/test_" in p for p in snap["files"]
            )
            if not has_tests:
                raise PolicyError("RUNTIME_MISSING", "No tests directory or test files found.")
            argv_steps.append([str(venv_py), "-m", "pytest", "-q"])
            default_max = 120
        elif recipe == Recipe.NODE_LOCK.value:
            assert self._node is not None and self._npm_cli is not None
            manifest_hash, summary = self._review_package_json(require_test=False)
            argv_steps.append(
                [
                    str(self._node),
                    str(self._npm_cli),
                    "install",
                    "--package-lock-only",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                    "--registry=https://registry.npmjs.org/",
                ]
            )
            default_max = 300
        elif recipe == Recipe.NODE_INSTALL.value:
            assert self._node is not None and self._npm_cli is not None
            manifest_hash, summary = self._review_package_json(require_test=False)
            self._review_package_lock()
            argv_steps.append(
                [
                    str(self._node),
                    str(self._npm_cli),
                    "ci",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                    "--registry=https://registry.npmjs.org/",
                ]
            )
            default_max = 300
        else:  # NODE_TEST
            assert self._node is not None and self._npm_cli is not None
            manifest_hash, summary = self._review_package_json(require_test=True)
            argv_steps.append([str(self._node), str(self._npm_cli), "test", "--ignore-scripts"])
            default_max = 120

        display_argv = argv_steps[-1]
        ev_id = self._next_evidence_id()
        state_key = (recipe, ws_hash)

        if not self._allow_execution or state_key in self._denied:
            return CommandResult(
                recipe=recipe,
                argv_display=display_argv,
                exit_code=-1,
                duration_ms=0,
                stdout_tail="",
                stderr_tail="Execution disabled or previously denied for this workspace state.",
                timed_out=False,
                cancelled=False,
                skipped=True,
                workspace_hash=ws_hash,
                evidence_id=ev_id,
                manifest_file_hash=manifest_hash,
            )

        warning_text = (
            "WARNING: Not an OS sandbox. Executed code runs with full current-user "
            "filesystem and network privileges. Manifest/script summary: " + summary
        )
        req = ApprovalRequest(
            recipe=recipe,
            argv=display_argv,
            cwd=self._workspace.project,
            manifest_hash=ws_hash,
            warning=warning_text,
        )
        if not self._approve(req):
            self._denied.add(state_key)
            return CommandResult(
                recipe=recipe,
                argv_display=display_argv,
                exit_code=-1,
                duration_ms=0,
                stdout_tail="",
                stderr_tail="Execution denied by user.",
                timed_out=False,
                cancelled=False,
                skipped=True,
                workspace_hash=ws_hash,
                evidence_id=ev_id,
                manifest_file_hash=manifest_hash,
            )

        effective_timeout = float(min(max(1, timeout_seconds), default_max))
        if self._remaining_seconds_fn is not None:
            effective_timeout = min(effective_timeout, max(1.0, self._remaining_seconds_fn()))

        self._emit(
            RunEvent(
                kind="command_start",
                phase=Phase.VERIFY,
                message=f"Running verification recipe {recipe}.",
                data={"recipe": recipe, "evidence_id": ev_id, "workspace_hash": ws_hash},
                at=utc_now_iso(),
            )
        )

        t0 = time.monotonic()
        env = self._curated_env()
        last_rc = 0
        last_out = ""
        last_err = ""
        timed_out = False
        cancelled = False

        for step_argv in argv_steps:
            last_rc, last_out, last_err, timed_out, cancelled = self._spawn_and_wait(
                step_argv, env, effective_timeout
            )
            if last_rc != 0 or timed_out or cancelled:
                break

        if recipe == Recipe.NODE_LOCK.value and last_rc == 0 and not timed_out and not cancelled:
            lock_path = self._workspace.project / "package-lock.json"
            if lock_path.is_file():
                self._trusted_lock_hash = sha256_bytes(lock_path.read_bytes())

        duration_ms = int((time.monotonic() - t0) * 1000)
        res = CommandResult(
            recipe=recipe,
            argv_display=display_argv,
            exit_code=last_rc,
            duration_ms=duration_ms,
            stdout_tail=last_out,
            stderr_tail=last_err,
            timed_out=timed_out,
            cancelled=cancelled,
            skipped=False,
            workspace_hash=ws_hash,
            evidence_id=ev_id,
            manifest_file_hash=manifest_hash,
        )
        self._emit(
            RunEvent(
                kind="command_end",
                phase=Phase.VERIFY,
                message=f"Recipe {recipe} finished (exit={last_rc}, timed_out={timed_out}).",
                data={
                    "recipe": recipe,
                    "evidence_id": ev_id,
                    "exit_code": last_rc,
                    "duration_ms": duration_ms,
                },
                at=utc_now_iso(),
            )
        )
        return res

    def terminate(self) -> None:
        """Terminate any active child process tree owned by this runner."""
        with self._lock:
            proc = self._active_proc
            job_handle = self._job_handle
            active_token = self._active_token
            pre_pids = set(self._pre_spawn_child_pids)
        if job_handle is not None and sys.platform == "win32":
            try:
                import win32job  # type: ignore[import-untyped]

                win32job.TerminateJobObject(job_handle, 1)
            except Exception:
                pass
        if proc is None:
            return
        try:
            pid = getattr(proc, "pid", None)
            if pid:
                if sys.platform != "win32" and hasattr(os, "killpg"):
                    try:
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                    except OSError:
                        pass
                try:
                    parent = psutil.Process(pid)
                    children = parent.children(recursive=True)
                    for child in children:
                        try:
                            child.kill()
                        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                            pass
                    for child in children:
                        try:
                            child.wait(timeout=2)
                        except (
                            psutil.NoSuchProcess,
                            psutil.TimeoutExpired,
                            psutil.AccessDenied,
                            OSError,
                        ):
                            pass
                    parent.kill()
                    try:
                        parent.wait(timeout=2)
                    except (
                        psutil.NoSuchProcess,
                        psutil.TimeoutExpired,
                        psutil.AccessDenied,
                        OSError,
                    ):
                        pass
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                if sys.platform != "win32":
                    self._reap_posix_detached(active_token, pre_pids)
            else:
                proc.kill()
        except Exception:
            pass

    def _reap_posix_detached(self, active_token: str | None, pre_pids: set[int]) -> None:
        """Reap reparented subreaper descendants and token-tagged detached processes on POSIX."""
        me = os.getpid()
        targets: dict[int, psutil.Process] = {}
        try:
            for child in psutil.Process(me).children(recursive=True):
                if child.pid not in pre_pids and child.pid != me:
                    targets[child.pid] = child
        except Exception:
            pass
        if active_token:
            for cand in psutil.process_iter(["pid"]):
                if cand.pid == me or cand.pid in pre_pids or cand.pid in targets:
                    continue
                try:
                    if cand.environ().get("_ACA_RUNNER_TOKEN") == active_token:
                        targets[cand.pid] = cand
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue
        for victim in targets.values():
            try:
                victim.kill()
                victim.wait(timeout=2)
            except (psutil.NoSuchProcess, psutil.TimeoutExpired, psutil.AccessDenied, OSError):
                pass
        if hasattr(os, "waitpid") and hasattr(os, "WNOHANG"):
            while True:
                try:
                    reaped_pid, _ = os.waitpid(-1, os.WNOHANG)
                    if reaped_pid == 0:
                        break
                except ChildProcessError:
                    break
                except OSError:
                    break

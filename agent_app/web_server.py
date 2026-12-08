"""Localhost REST + Server-Sent Events backend for Architecture Code Agent Web Studio."""

from __future__ import annotations

import contextlib
import hashlib
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Any

from . import __version__
from .config import (
    API_KEY_ENV_VAR,
    GENERIC_KEY_ENV_VAR,
    OPENROUTER_KEY_ENV_VAR,
    REQUIRED_MODEL,
    config_dir,
    delete_key,
    format_terminal_status,
    is_official_submission_run,
    load_key,
    load_settings,
    resolve_key,
    save_key,
    save_settings,
    validate_settings,
)
from .engine import AgentEngine, effective_loop_caps
from .errors import AgentError, InputError, PolicyError
from .events import Redactor
from .llm import DeepSeekClient, probe
from .models import (
    OLLAMA_DUMMY_KEY,
    PROVIDER_PRESETS,
    VALID_PROVIDERS,
    ApprovalRequest,
    Approve,
    Emit,
    Phase,
    RunEvent,
    RunRequest,
    RunResult,
    RunStatus,
    Settings,
    Usage,
    utc_now_iso,
)
from .preprocess import preprocess
from .workspace import sha256_bytes

MAX_BUFFERED_EVENTS = 3000
MAX_PREVIEW_FILE_BYTES = 256 * 1024
MAX_HASH_FILE_BYTES = 2 * 1024 * 1024
_RUN_ID_RE = re.compile(r"^run-[A-Za-z0-9_-]{6,80}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
_SKIP_PROJECT_DIRS = frozenset(
    {
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".git",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)


@dataclass(slots=True)
class _PendingApproval:
    id: str
    request: ApprovalRequest
    event: threading.Event
    approved: bool = False


def _settings_to_public_dict(s: Settings) -> dict[str, Any]:
    return {
        "provider": s.provider,
        "base_url": s.base_url,
        "model": s.model,
        "max_calls": s.max_calls,
        "max_tools": s.max_tools,
        "max_seconds": s.max_seconds,
        "max_tokens": s.max_tokens,
        "max_cost_usd": str(s.max_cost_usd),
        "context_tokens": s.context_tokens,
        "output_tokens": s.output_tokens,
        "loop_cap_scale": s.loop_cap_scale,
    }


def _parse_settings_payload(payload: dict[str, Any], current: Settings) -> Settings:
    prov = str(payload.get("provider", current.provider)).strip() or "deepseek"
    if prov not in VALID_PROVIDERS:
        raise InputError("SETTINGS_INVALID", f"Unknown provider {prov!r}.")

    if "base_url" in payload and payload["base_url"] is not None:
        base_url = str(payload["base_url"]).strip()
    elif prov != current.provider:
        base_url = PROVIDER_PRESETS.get(prov, "")
    else:
        base_url = current.base_url

    if "model" in payload and payload["model"] is not None:
        model = str(payload["model"]).strip()
    elif prov != current.provider:
        model = REQUIRED_MODEL if prov == "deepseek" else ""
    else:
        model = current.model

    if "loop_cap_scale" in payload and payload["loop_cap_scale"] is not None:
        scale = float(payload["loop_cap_scale"])
    elif prov != current.provider:
        scale = 1.0 if prov == "deepseek" else 3.0
    else:
        scale = current.loop_cap_scale

    try:
        cost = Decimal(str(payload.get("max_cost_usd", current.max_cost_usd)).strip())
        candidate = Settings(
            provider=prov,
            base_url=base_url,
            model=model,
            max_calls=int(payload.get("max_calls", current.max_calls)),
            max_tools=int(payload.get("max_tools", current.max_tools)),
            max_seconds=int(payload.get("max_seconds", current.max_seconds)),
            max_tokens=int(payload.get("max_tokens", current.max_tokens)),
            max_cost_usd=cost,
            context_tokens=int(payload.get("context_tokens", current.context_tokens)),
            output_tokens=int(payload.get("output_tokens", current.output_tokens)),
            loop_cap_scale=scale,
        )
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise InputError("SETTINGS_INVALID", f"Invalid numeric setting: {exc}") from exc

    validate_settings(candidate)
    return candidate


def _env_has_key(provider: str) -> bool:
    if provider == "deepseek":
        return bool(os.environ.get(API_KEY_ENV_VAR, "").strip())
    if provider == "openrouter":
        return bool(
            os.environ.get(OPENROUTER_KEY_ENV_VAR, "").strip()
            or os.environ.get(GENERIC_KEY_ENV_VAR, "").strip()
        )
    if provider == "ollama":
        return True
    return bool(os.environ.get(GENERIC_KEY_ENV_VAR, "").strip())


def _read_json_if_exists(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


class StudioController:
    """Thread-safe controller coordinating AgentEngine runs, approvals, and SSE telemetry."""

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        config_base_dir: Path | None = None,
        engine_factory: Callable[[Emit, Approve], Any] | None = None,
        probe_fn: Callable[..., Usage] | None = None,
    ) -> None:
        self._repo_root = (repo_root or Path(__file__).resolve().parent.parent).resolve()
        self._config_base_dir = config_base_dir
        self._engine_factory = engine_factory
        self._probe_fn = probe_fn or probe

        self._lock = threading.Lock()
        self._settings = load_settings(base_dir=config_base_dir)
        self._redactor = Redactor()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._pending_approval: _PendingApproval | None = None

        self._run_state = "idle"
        self._status_display = "Idle"
        self._active_phase = Phase.PREPROCESS.value
        self._calls_used = 0
        self._total_tokens = 0
        self._est_cost = Decimal("0")
        self._cancelled_unknown_calls = 0
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._reason = ""

        self._output_parent = self._repo_root / "runs"
        self._known_runs_before: set[str] = set()
        self._active_run_root: Path | None = None
        self._last_run_root: Path | None = None
        self._events: list[dict[str, Any]] = []
        self._event_seq = 0
        self._subscribers: set[Queue[tuple[str, dict[str, Any]]]] = set()

    def discover_examples(self) -> list[dict[str, str]]:
        examples_dir = self._repo_root / "examples"
        items: list[dict[str, str]] = []
        if not examples_dir.is_dir():
            return items
        for child in sorted(examples_dir.iterdir()):
            if not child.is_dir():
                continue
            doc = child / "Architecture_Documentation.md"
            views = child / "Architecture_View.md"
            if doc.is_file() and views.is_file():
                label = child.name.replace("_", " ").title()
                items.append(
                    {
                        "id": child.name,
                        "label": label,
                        "doc_path": str(doc),
                        "views_path": str(views),
                    }
                )
        return items

    def list_recent_runs(self, output_parent: Path | None = None) -> list[dict[str, Any]]:
        parent = (output_parent or self._output_parent).resolve()
        if not parent.is_dir():
            return []
        dirs: list[tuple[float, Path]] = []
        try:
            for child in parent.iterdir():
                if child.is_dir() and _RUN_ID_RE.match(child.name):
                    try:
                        mtime = child.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    dirs.append((mtime, child))
        except OSError:
            return []

        dirs.sort(key=lambda pair: (pair[0], pair[1].name), reverse=True)
        out: list[dict[str, Any]] = []
        for mtime, d in dirs[:15]:
            ts = datetime.fromtimestamp(mtime, tz=UTC).isoformat().replace("+00:00", "Z")
            out.append(
                {
                    "id": d.name,
                    "root": str(d),
                    "output_parent": str(parent),
                    "updated_at": ts,
                    "has_plan": (d / ".agent" / "plan.json").is_file(),
                    "has_report": (d / "RUN_REPORT.md").is_file(),
                }
            )
        return out

    def _saved_keys_map(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        for prov in VALID_PROVIDERS:
            if prov == "ollama":
                out[prov] = False
            else:
                out[prov] = load_key(provider=prov, base_dir=self._config_base_dir) is not None
        return out

    def get_state(self, *, output_parent: Path | None = None) -> dict[str, Any]:
        with self._lock:
            s = replace(self._settings)
            pending = self._pending_approval
            approval_dict = None
            if pending is not None:
                req = pending.request
                approval_dict = {
                    "id": pending.id,
                    "recipe": req.recipe,
                    "argv": list(req.argv),
                    "cwd": str(req.cwd),
                    "manifest_hash": req.manifest_hash,
                    "warning": req.warning,
                }
            active_root = self._active_run_root or self._last_run_root
            active_id = active_root.name if active_root is not None else None
            eff_parent = output_parent or (
                active_root.parent if active_root is not None else self._output_parent
            )
            state = {
                "version": __version__,
                "settings": _settings_to_public_dict(s),
                "official_submission_run": is_official_submission_run(s),
                "effective_caps": {ph.value: cap for ph, cap in effective_loop_caps(s).items()},
                "provider_presets": dict(PROVIDER_PRESETS),
                "saved_keys": self._saved_keys_map(),
                "env_keys": {p: _env_has_key(p) for p in VALID_PROVIDERS},
                "examples": self.discover_examples(),
                "default_output_parent": str(self._output_parent),
                "run_state": self._run_state,
                "status_display": self._status_display,
                "active_phase": self._active_phase,
                "telemetry": {
                    "calls_used": self._calls_used,
                    "max_calls": s.max_calls,
                    "total_tokens": self._total_tokens,
                    "max_tokens": s.max_tokens,
                    "estimated_cost_usd": str(self._est_cost),
                    "cancelled_unknown_calls": self._cancelled_unknown_calls,
                    "started_at": self._started_at,
                    "finished_at": self._finished_at,
                    "reason": self._reason,
                },
                "pending_approval": approval_dict,
                "active_run_id": active_id,
                "active_run_output_parent": str(eff_parent),
                "last_run_root": str(self._last_run_root) if self._last_run_root else None,
            }
        state["recent_runs"] = self.list_recent_runs(eff_parent)
        return state

    def subscribe(
        self,
    ) -> tuple[Queue[tuple[str, dict[str, Any]]], dict[str, Any], list[dict[str, Any]]]:
        q: Queue[tuple[str, dict[str, Any]]] = Queue(maxsize=512)
        state = self.get_state()
        with self._lock:
            events_copy = list(self._events)
            self._subscribers.add(q)
        return q, state, events_copy

    def unsubscribe(self, q: Queue[tuple[str, dict[str, Any]]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait((event_type, payload))
            except Full:
                with contextlib.suppress(Empty):
                    q.get_nowait()
                with contextlib.suppress(Full):
                    q.put_nowait((event_type, payload))

    def update_settings(self, payload: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise InputError("RUN_ACTIVE", "Cannot modify settings while a run is active.")
            updated = _parse_settings_payload(payload, self._settings)
            self._settings = updated
        if persist:
            save_settings(updated, base_dir=self._config_base_dir)
        state = self.get_state()
        self._broadcast("state", state)
        return state

    def forget_key(self, provider: str) -> dict[str, Any]:
        prov = provider.strip() or "deepseek"
        if prov not in VALID_PROVIDERS:
            raise InputError("SETTINGS_INVALID", f"Unknown provider {prov!r}.")
        delete_key(provider=prov, base_dir=self._config_base_dir)
        return {"ok": True, "saved_keys": self._saved_keys_map()}

    def run_probe(self, payload: dict[str, Any]) -> dict[str, Any]:
        settings_raw = payload.get("settings")
        with self._lock:
            base_settings = replace(self._settings)
        cfg = (
            _parse_settings_payload(settings_raw, base_settings)
            if isinstance(settings_raw, dict)
            else base_settings
        )
        explicit_key = str(payload.get("api_key", "") or "").strip() or None
        key = resolve_key(
            explicit_key,
            provider=cfg.provider,
            base_dir=self._config_base_dir,
        )
        if not (cfg.provider == "ollama" and key == OLLAMA_DUMMY_KEY):
            self._redactor.add_secret(key)

        try:
            if self._probe_fn is probe:
                usage = probe(
                    key,
                    cfg.model,
                    threading.Event(),
                    provider=cfg.provider,
                    base_url=cfg.base_url,
                )
            else:
                usage = self._probe_fn(key, cfg.model, threading.Event())
        except Exception as exc:
            clean_err = self._redactor.clean_str(str(exc))
            raise InputError("PROBE_FAILED", clean_err) from exc

        return {
            "ok": True,
            "message": (
                f"Connected to {cfg.provider} ({cfg.model}) — "
                f"in={usage.input_tokens}, out={usage.output_tokens} tokens."
            ),
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        }

    def preview_preprocess(self, payload: dict[str, Any]) -> dict[str, Any]:
        doc_text = payload.get("doc_text")
        views_text = payload.get("views_text")
        doc_name = "Architecture_Documentation.md"
        views_name = "Architecture_View.md"
        doc_sha: str | None = None
        views_sha: str | None = None

        if not isinstance(doc_text, str) or not isinstance(views_text, str):
            doc_path_str = str(payload.get("doc_path", "") or "").strip()
            views_path_str = str(payload.get("views_path", "") or "").strip()
            if not doc_path_str or not views_path_str:
                raise InputError(
                    "INPUT_INVALID",
                    "Provide doc_path and views_path (or inline doc_text and views_text).",
                )
            doc_p = Path(doc_path_str)
            views_p = Path(views_path_str)
            if not doc_p.is_file():
                raise InputError("INPUT_INVALID", f"Documentation file not found: {doc_p}")
            if not views_p.is_file():
                raise InputError("INPUT_INVALID", f"Views file not found: {views_p}")
            if doc_p.resolve() == views_p.resolve():
                raise InputError("INPUT_INVALID", "Documentation and views must be distinct files.")
            doc_raw = doc_p.read_bytes()
            views_raw = views_p.read_bytes()
            if len(doc_raw) + len(views_raw) > 1024 * 1024:
                raise InputError("INPUT_TOO_LARGE", "Combined input files exceed 1 MiB.")
            try:
                doc_text = doc_raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                views_text = views_raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError as exc:
                raise InputError("INPUT_INVALID", "Input files must be valid UTF-8.") from exc
            doc_name = doc_p.name
            views_name = views_p.name
            doc_sha = sha256_bytes(doc_raw)
            views_sha = sha256_bytes(views_raw)
        else:
            if len(doc_text.encode("utf-8")) + len(views_text.encode("utf-8")) > 1024 * 1024:
                raise InputError("INPUT_TOO_LARGE", "Combined input files exceed 1 MiB.")

        arch = preprocess(
            doc_text,
            views_text,
            doc_filename=doc_name,
            views_filename=views_name,
            doc_raw_sha256=doc_sha,
            views_raw_sha256=views_sha,
        )
        return {"ok": True, "architecture": arch}

    def stage_uploaded_inputs(self, payload: dict[str, Any]) -> dict[str, Any]:
        doc_text = payload.get("doc_text")
        views_text = payload.get("views_text")
        if not isinstance(doc_text, str) or not doc_text.strip():
            raise InputError("INPUT_INVALID", "Uploaded documentation Markdown is empty.")
        if not isinstance(views_text, str) or not views_text.strip():
            raise InputError("INPUT_INVALID", "Uploaded views Markdown is empty.")
        if len(doc_text.encode("utf-8")) + len(views_text.encode("utf-8")) > 1024 * 1024:
            raise InputError("INPUT_TOO_LARGE", "Combined uploaded files exceed 1 MiB.")

        raw_doc_name = _SAFE_FILENAME_RE.sub("_", str(payload.get("doc_name") or "doc.md"))
        raw_views_name = _SAFE_FILENAME_RE.sub("_", str(payload.get("views_name") or "views.md"))
        if not raw_doc_name.lower().endswith(".md"):
            raw_doc_name += ".md"
        if not raw_views_name.lower().endswith(".md"):
            raw_views_name += ".md"
        if raw_doc_name == raw_views_name:
            raw_views_name = f"views_{raw_views_name}"

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)
        stage_dir = config_dir(self._config_base_dir) / "studio_uploads" / stamp
        stage_dir.mkdir(parents=True, exist_ok=True)
        doc_path = stage_dir / raw_doc_name
        views_path = stage_dir / raw_views_name
        doc_path.write_text(doc_text, encoding="utf-8", newline="\n")
        views_path.write_text(views_text, encoding="utf-8", newline="\n")
        return {
            "ok": True,
            "doc_path": str(doc_path),
            "views_path": str(views_path),
        }

    def _detect_active_run_root_locked(self) -> None:
        if self._active_run_root is not None or not self._output_parent.is_dir():
            return
        try:
            for child in self._output_parent.iterdir():
                if (
                    child.is_dir()
                    and _RUN_ID_RE.match(child.name)
                    and child.name not in self._known_runs_before
                ):
                    self._active_run_root = child
                    break
        except OSError:
            pass

    def _worker_emit(self, ev: RunEvent) -> None:
        cleaned_msg = self._redactor.clean_str(ev.message)
        cleaned_data = self._redactor.clean(ev.data)
        with self._lock:
            self._detect_active_run_root_locked()
            self._active_phase = ev.phase.value
            if "calls_used" in cleaned_data:
                self._calls_used = int(cleaned_data["calls_used"])
            if "total_tokens" in cleaned_data:
                self._total_tokens = int(cleaned_data["total_tokens"])
            if "estimated_cost_usd" in cleaned_data:
                with contextlib.suppress(InvalidOperation):
                    self._est_cost = Decimal(str(cleaned_data["estimated_cost_usd"]))
            if "cancelled_unknown_calls" in cleaned_data:
                self._cancelled_unknown_calls = int(cleaned_data["cancelled_unknown_calls"])

            self._event_seq += 1
            record = {
                "seq": self._event_seq,
                "kind": ev.kind,
                "phase": ev.phase.value,
                "message": cleaned_msg,
                "data": cleaned_data,
                "at": ev.at,
            }
            self._events.append(record)
            if len(self._events) > MAX_BUFFERED_EVENTS:
                self._events = self._events[-MAX_BUFFERED_EVENTS:]

        self._broadcast("run_event", record)
        self._broadcast("state", self.get_state())

    def _worker_approve(self, request: ApprovalRequest) -> bool:
        if self._cancel.is_set():
            return False
        pending = _PendingApproval(
            id=secrets.token_hex(8),
            request=request,
            event=threading.Event(),
            approved=False,
        )
        with self._lock:
            if self._cancel.is_set():
                return False
            self._pending_approval = pending
        self._broadcast("state", self.get_state())
        pending.event.wait()
        with self._lock:
            if self._pending_approval is pending:
                self._pending_approval = None
        self._broadcast("state", self.get_state())
        return pending.approved

    def start_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        doc_str = str(payload.get("doc_path", "") or "").strip()
        views_str = str(payload.get("views_path", "") or "").strip()
        out_str = str(payload.get("output_parent", "") or "").strip()
        if not doc_str or not views_str or not out_str:
            raise InputError(
                "INPUT_INVALID",
                "Select Architecture_Documentation.md, Architecture_View.md, and Output parent.",
            )

        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise InputError("RUN_ACTIVE", "A generation run is already in progress.")
            base_settings = replace(self._settings)

        settings_raw = payload.get("settings")
        cfg = (
            _parse_settings_payload(settings_raw, base_settings)
            if isinstance(settings_raw, dict)
            else base_settings
        )
        validate_settings(cfg)

        explicit_key = str(payload.get("api_key", "") or "").strip() or None
        key = resolve_key(
            explicit_key,
            provider=cfg.provider,
            base_dir=self._config_base_dir,
        )
        if not (cfg.provider == "ollama" and key == OLLAMA_DUMMY_KEY):
            self._redactor.add_secret(key)

        with contextlib.suppress(Exception):
            save_settings(cfg, base_dir=self._config_base_dir)

        remember_warning: str | None = None
        if bool(payload.get("remember_key")) and explicit_key:
            try:
                save_key(explicit_key, provider=cfg.provider, base_dir=self._config_base_dir)
            except PolicyError as exc:
                remember_warning = f"{exc.message} Key kept for this run only."

        out_parent = Path(out_str).resolve()
        existing_runs: set[str] = set()
        if out_parent.is_dir():
            with contextlib.suppress(OSError):
                existing_runs = {
                    c.name for c in out_parent.iterdir() if c.is_dir() and _RUN_ID_RE.match(c.name)
                }

        allow_exec = bool(payload.get("allow_execution", False))
        req = RunRequest(
            doc=Path(doc_str),
            views=Path(views_str),
            output_parent=out_parent,
            settings=replace(cfg),
            allow_execution=allow_exec,
        )

        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise InputError("RUN_ACTIVE", "A generation run is already in progress.")
            self._settings = cfg
            self._output_parent = out_parent
            self._known_runs_before = existing_runs
            self._active_run_root = None
            self._cancel.clear()
            self._pending_approval = None
            self._run_state = "running"
            self._status_display = "Running"
            self._active_phase = Phase.PREPROCESS.value
            self._calls_used = 0
            self._total_tokens = 0
            self._est_cost = Decimal("0")
            self._cancelled_unknown_calls = 0
            self._started_at = utc_now_iso()
            self._finished_at = None
            self._reason = ""
            self._events = []
            self._event_seq = 0

            def run_worker() -> None:
                try:
                    engine = (
                        self._engine_factory(self._worker_emit, self._worker_approve)
                        if self._engine_factory is not None
                        else AgentEngine(DeepSeekClient, self._worker_emit, self._worker_approve)
                    )
                    res: RunResult = engine.run(req, key, self._cancel)
                    self._finish_worker(res=res, error=None)
                except Exception as exc:
                    self._finish_worker(res=None, error=self._redactor.clean_str(str(exc)))

            self._worker = threading.Thread(target=run_worker, daemon=True)
            self._worker.start()

        state = self.get_state()
        self._broadcast("state", state)
        return {"ok": True, "warning": remember_warning, "state": state}

    def _finish_worker(self, *, res: RunResult | None, error: str | None) -> None:
        with self._lock:
            s = replace(self._settings)
            self._finished_at = utc_now_iso()
            if res is not None:
                if res.root is not None:
                    self._active_run_root = res.root
                    self._last_run_root = res.root
                self._total_tokens = res.usage.input_tokens + res.usage.output_tokens
                self._est_cost = res.estimated_cost_usd
                self._run_state = res.status.value
                self._reason = self._redactor.clean_str(res.reason)
                self._status_display = format_terminal_status(
                    res.status.value,
                    s.provider,
                    s.model,
                    official=is_official_submission_run(s),
                )
                term_msg = f"Run finished [{self._status_display}]: {self._reason}"
            else:
                self._run_state = RunStatus.FAILED.value
                self._reason = error or "Unhandled worker exception."
                self._status_display = RunStatus.FAILED.value
                term_msg = f"Worker error: {self._reason}"

            self._event_seq += 1
            term_event = {
                "seq": self._event_seq,
                "kind": "terminal",
                "phase": Phase.REPORT.value,
                "message": term_msg,
                "data": {"status": self._run_state, "reason": self._reason},
                "at": self._finished_at,
            }
            self._events.append(term_event)

        self._broadcast("run_event", term_event)
        self._broadcast("state", self.get_state())

    def stop_run(self) -> dict[str, Any]:
        with self._lock:
            self._cancel.set()
            if self._pending_approval is not None:
                self._pending_approval.approved = False
                self._pending_approval.event.set()
                self._pending_approval = None
            if self._worker is not None and self._worker.is_alive():
                self._run_state = "stopping"
                self._status_display = "Stopping..."
        state = self.get_state()
        self._broadcast("state", state)
        return {"ok": True, "state": state}

    def resolve_approval(self, approval_id: str, approved: bool) -> dict[str, Any]:
        with self._lock:
            pending = self._pending_approval
            if pending is None or pending.id != approval_id:
                raise InputError("APPROVAL_STALE", "No matching approval request is pending.")
            pending.approved = bool(approved)
            pending.event.set()
        return {"ok": True}

    def _resolve_run_root(self, run_id: str, output_parent_raw: str | None) -> Path:
        if not _RUN_ID_RE.match(run_id):
            raise InputError("PATH_DENIED", f"Invalid run identifier: {run_id!r}")
        parent = (
            Path(output_parent_raw).resolve()
            if output_parent_raw
            else self._output_parent.resolve()
        )
        candidate = (parent / run_id).resolve()
        if candidate.parent != parent or not candidate.is_dir() or candidate.is_symlink():
            raise InputError("INPUT_INVALID", f"Run directory not found: {run_id}")
        return candidate

    def get_run_summary(self, run_id: str, output_parent_raw: str | None) -> dict[str, Any]:
        run_root = self._resolve_run_root(run_id, output_parent_raw)
        meta_dir = run_root / ".agent"
        project_dir = run_root / "project"
        report_path = run_root / "RUN_REPORT.md"

        files: list[dict[str, Any]] = []
        if project_dir.is_dir() and not project_dir.is_symlink():
            proj_resolved = project_dir.resolve()
            for dirpath, dirnames, filenames in os.walk(proj_resolved, followlinks=False):
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in _SKIP_PROJECT_DIRS and not (Path(dirpath) / d).is_symlink()
                )
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    if fpath.is_symlink():
                        continue
                    try:
                        rel = fpath.resolve().relative_to(proj_resolved).as_posix()
                        st = fpath.stat()
                        fsha = None
                        if st.st_size <= MAX_HASH_FILE_BYTES:
                            fsha = hashlib.sha256(fpath.read_bytes()).hexdigest()
                        files.append({"path": rel, "size": st.st_size, "sha256": fsha})
                    except OSError:
                        continue

        report_md: str | None = None
        if report_path.is_file():
            with contextlib.suppress(OSError, UnicodeDecodeError):
                report_md = report_path.read_text(encoding="utf-8")

        return {
            "id": run_id,
            "root": str(run_root),
            "architecture": _read_json_if_exists(meta_dir / "architecture.json"),
            "plan": _read_json_if_exists(meta_dir / "plan.json"),
            "verification": _read_json_if_exists(meta_dir / "verification.json"),
            "manifest": _read_json_if_exists(meta_dir / "manifest.json"),
            "report_markdown": report_md,
            "files": files,
        }

    def read_run_file(
        self, run_id: str, output_parent_raw: str | None, rel_path: str
    ) -> dict[str, Any]:
        cleaned = (rel_path or "").strip().replace("\\", "/")
        if not cleaned or cleaned.startswith("/") or ":" in cleaned or ".." in cleaned.split("/"):
            raise InputError("PATH_DENIED", f"Invalid project file path: {rel_path!r}")

        run_root = self._resolve_run_root(run_id, output_parent_raw)
        project_root = (run_root / "project").resolve()
        if not project_root.is_dir():
            raise InputError("INPUT_INVALID", "Run project directory does not exist.")

        cur = project_root
        for part in cleaned.split("/"):
            if not part or part in {".", ".."}:
                raise InputError("PATH_DENIED", f"Invalid path segment in {rel_path!r}")
            cur = cur / part
            if cur.is_symlink():
                raise InputError("PATH_DENIED", "Symlinks inside project cannot be read.")

        target = cur.resolve()
        try:
            rel_norm = target.relative_to(project_root).as_posix()
        except ValueError as exc:
            raise InputError("PATH_DENIED", "Path escapes project root.") from exc

        if not target.is_file():
            raise InputError("INPUT_INVALID", f"File not found: {rel_norm}")
        raw = target.read_bytes()
        if len(raw) > MAX_PREVIEW_FILE_BYTES:
            raise InputError(
                "FILE_TOO_LARGE",
                f"File {rel_norm} exceeds {MAX_PREVIEW_FILE_BYTES} bytes preview limit.",
            )
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputError("INPUT_INVALID", f"File {rel_norm} is binary or non-UTF8.") from exc

        return {
            "path": rel_norm,
            "size": len(raw),
            "sha256": sha256_bytes(raw),
            "content": content,
        }

    def open_run_folder(self, run_id: str, output_parent_raw: str | None) -> dict[str, Any]:
        run_root = self._resolve_run_root(run_id, output_parent_raw)
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(run_root))
            return {"ok": True, "opened": True, "root": str(run_root)}
        return {"ok": True, "opened": False, "root": str(run_root)}


def _is_loopback_host_header(host_header: str) -> bool:
    if not host_header:
        return False
    parsed = urllib.parse.urlsplit(f"http://{host_header}")
    hostname = (parsed.hostname or "").lower()
    return hostname in _LOOPBACK_HOSTS


def _is_loopback_origin(origin_header: str) -> bool:
    parsed = urllib.parse.urlsplit(origin_header)
    if parsed.scheme not in {"http", "https"}:
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in _LOOPBACK_HOSTS


class StudioHTTPServer(ThreadingHTTPServer):
    """Threaded loopback HTTP server hosting the Web Studio SPA and JSON/SSE API."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        controller: StudioController,
        *,
        web_dir: Path | None = None,
        csrf_token: str | None = None,
        verbose: bool = False,
    ) -> None:
        self.controller = controller
        self.web_dir = (web_dir or (Path(__file__).resolve().parent / "assets" / "web")).resolve()
        self.csrf_token = csrf_token or secrets.token_urlsafe(24)
        self.verbose = verbose
        super().__init__(server_address, _StudioHandler)


class _StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: StudioHTTPServer

    def handle(self) -> None:
        with contextlib.suppress(
            BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError
        ):
            super().handle()

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.server.verbose:
            super().log_message(fmt, *args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _check_loopback_guards(self, *, require_csrf: bool, query_token: str = "") -> bool:
        host_hdr = self.headers.get("Host", "")
        if not _is_loopback_host_header(host_hdr):
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Forbidden Host header."})
            return False

        origin_hdr = self.headers.get("Origin", "")
        if origin_hdr and not _is_loopback_origin(origin_hdr):
            self._send_json(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin access denied."}
            )
            return False

        if require_csrf:
            provided = self.headers.get("X-ACA-Token", "") or query_token
            if not provided or not secrets.compare_digest(provided, self.server.csrf_token):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Missing or invalid Studio session token."},
                )
                return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        length_str = self.headers.get("Content-Length", "0")
        try:
            length = int(length_str)
        except ValueError as exc:
            raise InputError("INPUT_INVALID", "Invalid Content-Length.") from exc
        if length < 0 or length > 2 * 1024 * 1024:
            raise InputError("INPUT_TOO_LARGE", "Request body exceeds 2 MiB limit.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InputError("INPUT_INVALID", "Request body must be valid UTF-8 JSON.") from exc
        if not isinstance(parsed, dict):
            raise InputError("INPUT_INVALID", "JSON body must be an object.")
        return parsed

    def _serve_index_html(self) -> None:
        index_path = self.server.web_dir / "index.html"
        token_meta = f'<meta name="aca-token" content="{self.server.csrf_token}" />'
        if index_path.is_file():
            html = index_path.read_text(encoding="utf-8")
            if "</head>" in html:
                html = html.replace("</head>", f"  {token_meta}\n</head>", 1)
            else:
                html = token_meta + "\n" + html
        else:
            html = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                f"{token_meta}<title>Architecture Code Agent Studio</title></head>"
                "<body style='background:#090d16;color:#eef3ff;"
                "font-family:sans-serif;padding:32px'>"
                "<h1>Architecture Code Agent Studio</h1>"
                "<p>Frontend bundle not built yet. Run <code>cd web && npm run build</code>.</p>"
                "</body></html>"
            )
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _serve_static(self, url_path: str) -> None:
        if url_path in {"", "/", "/index.html"}:
            self._serve_index_html()
            return

        rel = url_path.lstrip("/")
        web_root = self.server.web_dir
        candidate = (web_root / rel).resolve()
        try:
            candidate.relative_to(web_root)
        except ValueError:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Forbidden path."})
            return

        if candidate.is_file() and not candidate.is_symlink():
            ctype, _ = mimetypes.guess_type(candidate.name)
            if candidate.suffix == ".js":
                ctype = "application/javascript; charset=utf-8"
            elif candidate.suffix == ".css":
                ctype = "text/css; charset=utf-8"
            elif candidate.suffix == ".svg":
                ctype = "image/svg+xml"
            raw = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True
            return

        # SPA client-side route fallback
        self._serve_index_html()

    def _handle_sse(self, query_token: str) -> None:
        if not self._check_loopback_guards(require_csrf=True, query_token=query_token):
            return
        q, state, buffered_events = self.server.controller.subscribe()
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True

            snap = json.dumps({"state": state, "events": buffered_events})
            self.wfile.write(f"event: snapshot\ndata: {snap}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    ev_type, payload = q.get(timeout=15.0)
                    data_str = json.dumps(payload)
                    self.wfile.write(f"event: {ev_type}\ndata: {data_str}\n\n".encode())
                    self.wfile.flush()
                except Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.controller.unsubscribe(q)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not path.startswith("/api/"):
            if not self._check_loopback_guards(require_csrf=False):
                return
            self._serve_static(path)
            return

        if path == "/api/events":
            token_q = (qs.get("token") or [""])[0]
            self._handle_sse(token_q)
            return

        if path == "/api/bootstrap":
            if not self._check_loopback_guards(require_csrf=False):
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "token": self.server.csrf_token})
            return

        if not self._check_loopback_guards(require_csrf=True):
            return

        try:
            ctrl = self.server.controller
            out_parent_q = (qs.get("output_parent") or [None])[0]
            out_parent = Path(out_parent_q) if out_parent_q else None

            if path == "/api/state":
                self._send_json(HTTPStatus.OK, ctrl.get_state(output_parent=out_parent))
                return
            if path == "/api/runs":
                self._send_json(
                    HTTPStatus.OK, {"runs": ctrl.list_recent_runs(output_parent=out_parent)}
                )
                return

            m_sum = re.match(r"^/api/runs/([^/]+)/summary$", path)
            if m_sum:
                summary = ctrl.get_run_summary(urllib.parse.unquote(m_sum.group(1)), out_parent_q)
                self._send_json(HTTPStatus.OK, summary)
                return

            m_file = re.match(r"^/api/runs/([^/]+)/file$", path)
            if m_file:
                rel_p = (qs.get("path") or [""])[0]
                file_data = ctrl.read_run_file(
                    urllib.parse.unquote(m_file.group(1)), out_parent_q, rel_p
                )
                self._send_json(HTTPStatus.OK, file_data)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API route."})
        except InputError as exc:
            status = HTTPStatus.FORBIDDEN if exc.code == "PATH_DENIED" else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"ok": False, "code": exc.code, "error": exc.message})
        except AgentError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "code": exc.code, "error": exc.message}
            )

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if not self._check_loopback_guards(require_csrf=True):
            return
        try:
            body = self._read_json_body()
            if parsed.path == "/api/settings":
                persist = bool(body.get("persist", True))
                settings_obj = body.get("settings", body)
                if not isinstance(settings_obj, dict):
                    raise InputError("SETTINGS_INVALID", "settings must be an object.")
                state = self.server.controller.update_settings(settings_obj, persist=persist)
                self._send_json(HTTPStatus.OK, {"ok": True, "state": state})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API route."})
        except InputError as exc:
            status = HTTPStatus.CONFLICT if exc.code == "RUN_ACTIVE" else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"ok": False, "code": exc.code, "error": exc.message})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if not self._check_loopback_guards(require_csrf=True):
            return
        try:
            body = self._read_json_body()
            ctrl = self.server.controller

            if path == "/api/key/forget":
                prov = str(body.get("provider", "deepseek"))
                self._send_json(HTTPStatus.OK, ctrl.forget_key(prov))
                return
            if path == "/api/probe":
                self._send_json(HTTPStatus.OK, ctrl.run_probe(body))
                return
            if path == "/api/preprocess":
                self._send_json(HTTPStatus.OK, ctrl.preview_preprocess(body))
                return
            if path == "/api/upload-inputs":
                self._send_json(HTTPStatus.OK, ctrl.stage_uploaded_inputs(body))
                return
            if path == "/api/run/start":
                self._send_json(HTTPStatus.OK, ctrl.start_run(body))
                return
            if path == "/api/run/stop":
                self._send_json(HTTPStatus.OK, ctrl.stop_run())
                return
            if path == "/api/run/approval":
                app_id = str(body.get("id", ""))
                approved = bool(body.get("approved", False))
                self._send_json(HTTPStatus.OK, ctrl.resolve_approval(app_id, approved))
                return

            m_open = re.match(r"^/api/runs/([^/]+)/open-folder$", path)
            if m_open:
                out_p = body.get("output_parent")
                res = ctrl.open_run_folder(
                    urllib.parse.unquote(m_open.group(1)),
                    str(out_p) if out_p else None,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API route."})
        except InputError as exc:
            status = (
                HTTPStatus.CONFLICT
                if exc.code in {"RUN_ACTIVE", "APPROVAL_STALE"}
                else HTTPStatus.BAD_REQUEST
            )
            self._send_json(status, {"ok": False, "code": exc.code, "error": exc.message})
        except AgentError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "code": exc.code, "error": exc.message}
            )


def run_studio(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """Start the local Web Studio HTTP server and block until interrupted."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise InputError(
            "SETTINGS_INVALID",
            "Web Studio binds only to loopback (127.0.0.1 / localhost) for local security.",
        )

    controller = StudioController()
    try:
        server = StudioHTTPServer((host, port), controller)
    except OSError:
        server = StudioHTTPServer((host, 0), controller)

    actual_port = server.server_address[1]
    display_host = "localhost" if host in {"127.0.0.1", "localhost"} else host
    url = f"http://{display_host}:{actual_port}"
    print(f"Architecture Code Agent Studio v{__version__} listening at {url}", flush=True)
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nShutting down Studio server...", file=sys.stderr)
    finally:
        controller.stop_run()
        server.server_close()
    return 0

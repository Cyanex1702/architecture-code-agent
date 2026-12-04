"""Redacted event logging and UI-safe bounded queue sink."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from queue import Full, Queue
from typing import Any

from .models import Phase, RunEvent

MAX_EVENT_LOG_BYTES = 5 * 1024 * 1024  # 5 MiB
REDACTED = "[REDACTED]"

_HEURISTIC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), REDACTED),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}"), f"Bearer {REDACTED}"),
    (
        re.compile(
            r"(?i)(DEEPSEEK_API_KEY|OPENAI_API_KEY|API_KEY|SECRET_KEY|AUTHORIZATION)"
            r"(\s*[:=]\s*['\"]?)([^\s'\",;]{4,})(['\"]?)"
        ),
        rf"\1\2{REDACTED}\4",
    ),
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED PRIVATE KEY]",
    ),
)

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "secret",
        "password",
        "token",
        "private_key",
        "reasoning_content",
    }
)


class Redactor:
    """Recursively scrubs known secrets and credential-like patterns from strings and mappings."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        cleaned = {s.strip() for s in secrets if isinstance(s, str) and len(s.strip()) >= 4}
        # Scrub longest secrets first to avoid partial leftovers
        self._secrets: tuple[str, ...] = tuple(sorted(cleaned, key=len, reverse=True))

    def add_secret(self, secret: str) -> None:
        s = secret.strip() if isinstance(secret, str) else ""
        if len(s) >= 4 and s not in self._secrets:
            self._secrets = tuple(sorted((*self._secrets, s), key=len, reverse=True))

    def clean_str(self, text: str) -> str:
        out = text
        for secret in self._secrets:
            if secret in out:
                out = out.replace(secret, REDACTED)
        for pattern, repl in _HEURISTIC_PATTERNS:
            out = pattern.sub(repl, out)
        return out

    def clean(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.clean_str(value)
        if isinstance(value, Path):
            return self.clean_str(str(value))
        if isinstance(value, dict):
            cleaned_dict: dict[Any, Any] = {}
            for k, v in value.items():
                key_str = str(k).lower()
                if key_str in _SENSITIVE_KEY_NAMES and v is not None:
                    cleaned_dict[k] = REDACTED
                else:
                    cleaned_dict[k] = self.clean(v)
            return cleaned_dict
        if isinstance(value, list):
            return [self.clean(item) for item in value]
        if isinstance(value, tuple):
            return [self.clean(item) for item in value]
        return value


class EventSink:
    """Thread-safe bounded event sink writing redacted JSONL and feeding a UI queue."""

    def __init__(
        self,
        queue: Queue[RunEvent] | None,
        log_path: Path,
        redactor: Redactor,
        *,
        max_bytes: int = MAX_EVENT_LOG_BYTES,
    ) -> None:
        self._queue = queue
        self._log_path = log_path
        self._redactor = redactor
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._written_bytes = 0
        self._truncated = False
        self._closed = False
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self._log_path.open("a", encoding="utf-8", newline="\n")
        try:
            self._written_bytes = self._log_path.stat().st_size
        except OSError:
            self._written_bytes = 0

    def _sanitize_event(self, event: RunEvent) -> RunEvent:
        clean_msg = self._redactor.clean_str(event.message)
        clean_data = self._redactor.clean(event.data)
        if not isinstance(clean_data, dict):
            clean_data = {"value": clean_data}
        return RunEvent(
            kind=event.kind,
            phase=event.phase,
            message=clean_msg,
            data=clean_data,
            at=event.at,
        )

    def _serialize_line(self, event: RunEvent) -> bytes:
        payload = asdict(event)
        payload["phase"] = str(event.phase.value if isinstance(event.phase, Phase) else event.phase)
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
        return line.encode("utf-8")

    def _enqueue(self, event: RunEvent) -> None:
        if self._queue is None:
            return
        is_terminal = event.kind in {"terminal", "error", "approval_request"}
        try:
            self._queue.put_nowait(event)
        except Full:
            if not is_terminal:
                return
            # Preserve terminal/control events by dropping oldest item when full
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(event)
            except Exception:
                pass

    def emit(self, event: RunEvent) -> None:
        clean_event = self._sanitize_event(event)
        with self._lock:
            self._enqueue(clean_event)
            if self._closed or self._truncated:
                return
            encoded = self._serialize_line(clean_event)
            if self._written_bytes + len(encoded) > self._max_bytes:
                marker = RunEvent(
                    kind="log_truncated",
                    phase=clean_event.phase,
                    message="Event log byte cap reached; further file entries omitted.",
                    data={"max_bytes": self._max_bytes},
                    at=clean_event.at,
                )
                marker_bytes = self._serialize_line(marker)
                self._handle.write(marker_bytes.decode("utf-8"))
                self._handle.flush()
                self._written_bytes += len(marker_bytes)
                self._truncated = True
                return
            self._handle.write(encoded.decode("utf-8"))
            self._handle.flush()
            self._written_bytes += len(encoded)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._handle.flush()
                os.fsync(self._handle.fileno())
            except OSError:
                pass
            finally:
                self._handle.close()

"""Tests for Tkinter AgentWindow state, event polling, approval routing, Stop, and redaction."""

from __future__ import annotations

import threading
import time
import tkinter as tk
from decimal import Decimal
from pathlib import Path
from tkinter import messagebox

import pytest

from agent_app import gui
from agent_app.models import (
    ApprovalRequest,
    Phase,
    RunEvent,
    RunResult,
    RunStatus,
    Settings,
    Usage,
    utc_now_iso,
)


def _create_hidden_tk() -> tk.Tk:
    try:
        root = tk.Tk()
        root.withdraw()
        return root
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable in headless environment: {exc}")


def test_gui_window_validation_run_approval_and_redaction(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _create_hidden_tk()
    monkeypatch.setattr(gui, "load_settings", lambda: Settings())
    monkeypatch.setattr(gui, "load_key", lambda: None)
    monkeypatch.setattr(gui, "save_settings", lambda _s: None)
    monkeypatch.setattr(gui, "save_key", lambda _k: None)
    monkeypatch.setattr(gui, "delete_key", lambda: None)

    errors: list[str] = []
    monkeypatch.setattr(
        messagebox, "showerror", lambda title, msg, **_kw: errors.append(f"{title}: {msg}")
    )
    monkeypatch.setattr(messagebox, "askyesno", lambda *_a, **_kw: True)

    doc_p, view_p = tiny_fixture_paths
    secret = "sk-gui-secret-999999"
    approved_calls: list[bool] = []

    class FakeEngine:
        def __init__(self, emit, approve) -> None:
            self._emit = emit
            self._approve = approve

        def run(self, req, key, cancel):
            assert key == secret
            self._emit(
                RunEvent(
                    "phase", Phase.PLAN, f"Planning with {secret}", {"calls_used": 1}, utc_now_iso()
                )
            )
            ok = self._approve(
                ApprovalRequest("PY_TEST", ["pytest", "-q"], tmp_path, "h1", "Not sandbox")
            )
            approved_calls.append(ok)
            return RunResult(
                status=RunStatus.SUCCESS,
                root=tmp_path,
                reason="ok",
                usage=Usage(10, 5, 0),
                estimated_cost_usd=Decimal("0.0005"),
            )

    win = gui.AgentWindow(root, engine_factory=FakeEngine)
    try:
        # Missing inputs triggers error dialog
        win.start()
        assert len(errors) == 1

        win._key_var.set(secret)
        win._doc_var.set(str(doc_p))
        win._views_var.set(str(view_p))
        win._out_var.set(str(tmp_path))
        win._allow_exec_var.set(True)

        win.start()
        assert str(win._run_btn["state"]) == "disabled"
        assert str(win._stop_btn["state"]) == "normal"

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and win._worker is not None and win._worker.is_alive():
            win.poll_events()
            root.update()
            time.sleep(0.02)
        win.poll_events()
        root.update()

        assert approved_calls == [True]
        assert str(win._run_btn["state"]) == "normal"
        assert str(win._open_out_btn["state"]) == "normal"
        log_contents = win._log_text.get("1.0", "end")
        assert secret not in log_contents
        assert "[REDACTED]" in log_contents
    finally:
        if win._poll_job:
            try:
                root.after_cancel(win._poll_job)
            except Exception:
                pass
        root.destroy()


def test_gui_stop_unblocks_pending_approval_without_deadlock(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _create_hidden_tk()
    monkeypatch.setattr(gui, "load_settings", lambda: Settings())
    monkeypatch.setattr(gui, "load_key", lambda: None)

    doc_p, view_p = tiny_fixture_paths
    approval_started = threading.Event()
    approval_results: list[bool] = []

    class WaitingEngine:
        def __init__(self, emit, approve) -> None:
            self._approve = approve

        def run(self, req, key, cancel):
            approval_started.set()
            res = self._approve(ApprovalRequest("PY_TEST", ["pytest"], tmp_path, "h1", "warning"))
            approval_results.append(res)
            return RunResult(
                status=RunStatus.CANCELLED,
                root=tmp_path,
                reason="stopped",
                usage=Usage(0, 0, 0),
                estimated_cost_usd=Decimal("0"),
            )

    win = gui.AgentWindow(root, engine_factory=WaitingEngine)
    try:
        win._key_var.set("sk-stop-test-123456")
        win._doc_var.set(str(doc_p))
        win._views_var.set(str(view_p))
        win._out_var.set(str(tmp_path))

        # Block messagebox.askyesno on a threading.Event so we can test Stop while dialog pending
        # Instead of blocking modal, call worker approval directly then stop
        def trigger_approval() -> None:
            approved = win._worker_approve(
                ApprovalRequest("PY_TEST", ["pytest"], tmp_path, "h", "w")
            )
            approval_results.append(approved)

        # Put approval in queue without polling yet, then call stop()
        t = threading.Thread(target=trigger_approval, daemon=True)
        t.start()
        deadline = time.monotonic() + 2.0
        while win._control_queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)

        # Simulate poll receiving approval & setting _pending_approval, or stop directly after
        kind, pending = win._control_queue.get_nowait()
        assert kind == "approval"
        win._pending_approval = pending
        win.stop()
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert approval_results == [False]
        assert win._cancel.is_set()
    finally:
        if win._poll_job:
            try:
                root.after_cancel(win._poll_job)
            except Exception:
                pass
        root.destroy()

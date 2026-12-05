"""Tests for Tkinter AgentWindow state, event polling, approval routing, Stop, and redaction."""

from __future__ import annotations

import gc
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


@pytest.fixture(scope="module")
def tk_root():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable in headless environment: {exc}")
    yield root
    try:
        root.destroy()
    except Exception:
        pass
    gc.collect()


def test_gui_window_validation_run_approval_and_redaction(
    tk_root: tk.Tk,
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
                    "phase",
                    Phase.PLAN,
                    f"Planning with {secret}",
                    {"calls_used": 1, "total_tokens": 50, "estimated_cost_usd": "0.0001"},
                    utc_now_iso(),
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

    sub = tk.Toplevel(tk_root)
    sub.withdraw()
    win = gui.AgentWindow(sub, engine_factory=FakeEngine)  # type: ignore[arg-type]
    try:
        win.start()
        assert len(errors) == 1

        win._key_var.set(secret)
        win._toggle_show_key()
        assert str(win._key_entry["show"]) == ""
        win._toggle_show_key()
        assert str(win._key_entry["show"]) == "*"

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
            sub.update()
            time.sleep(0.02)
        if win._worker is not None:
            win._worker.join(timeout=2.0)
        win.poll_events()
        sub.update()

        assert approved_calls == [True]
        assert str(win._run_btn["state"]) == "normal"
        assert str(win._open_out_btn["state"]) == "normal"
        log_contents = win._log_text.get("1.0", "end")
        assert secret not in log_contents
        assert "[REDACTED]" in log_contents
    finally:
        if win._poll_job:
            try:
                sub.after_cancel(win._poll_job)
            except Exception:
                pass
        sub.destroy()


def test_gui_stop_unblocks_pending_approval_without_deadlock(
    tk_root: tk.Tk,
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui, "load_settings", lambda: Settings())
    monkeypatch.setattr(gui, "load_key", lambda: None)

    doc_p, view_p = tiny_fixture_paths
    approval_results: list[bool] = []

    sub = tk.Toplevel(tk_root)
    sub.withdraw()
    win = gui.AgentWindow(sub)  # type: ignore[arg-type]
    try:
        win._key_var.set("sk-stop-test-123456")
        win._doc_var.set(str(doc_p))
        win._views_var.set(str(view_p))
        win._out_var.set(str(tmp_path))

        def trigger_approval() -> None:
            approved = win._worker_approve(
                ApprovalRequest("PY_TEST", ["pytest"], tmp_path, "h", "w")
            )
            approval_results.append(approved)

        t = threading.Thread(target=trigger_approval, daemon=True)
        t.start()
        deadline = time.monotonic() + 2.0
        while win._control_queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)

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
                sub.after_cancel(win._poll_job)
            except Exception:
                pass
        sub.destroy()


def test_gui_startup_status_uses_configured_max_calls_and_logs_config_warnings(
    tk_root: tk.Tk,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui, "load_settings", lambda: Settings(max_calls=25))
    monkeypatch.setattr(gui, "load_key", lambda: None)
    monkeypatch.setattr(
        gui,
        "pop_config_warnings",
        lambda: ["Settings file corrupt; reset to defaults."],
    )

    sub = tk.Toplevel(tk_root)
    sub.withdraw()
    win = gui.AgentWindow(sub)  # type: ignore[arg-type]
    try:
        assert "Calls: 0/25" in win._status_var.get()
        assert "0/60" not in win._status_var.get()
        log_contents = win._log_text.get("1.0", "end")
        assert "Settings file corrupt; reset to defaults." in log_contents

        # Exercise Test connection probe + Forget key
        forgotten: list[bool] = []
        monkeypatch.setattr(gui, "delete_key", lambda: forgotten.append(True))
        monkeypatch.setattr(messagebox, "showinfo", lambda *_a, **_kw: None)
        win._key_var.set("sk-probe-12345678")
        win._probe_fn = lambda _k, _m, _c: Usage(5, 2, 0)
        win._test_connection()
        deadline = time.monotonic() + 2.0
        while win._control_queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        win.poll_events()
        assert "Probe succeeded" in win._log_text.get("1.0", "end")
        win._forget_key()
        assert forgotten == [True]
    finally:
        if win._poll_job:
            try:
                sub.after_cancel(win._poll_job)
            except Exception:
                pass
        sub.destroy()


def test_gui_provider_dropdown_defaults_presets_and_testing_warning(
    tk_root: tk.Tk,
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui, "load_settings", lambda: Settings())
    monkeypatch.setattr(gui, "load_key", lambda **_kw: None)
    monkeypatch.setattr(gui, "save_settings", lambda _s: None)
    errors: list[str] = []
    monkeypatch.setattr(
        messagebox, "showerror", lambda title, msg, **_kw: errors.append(f"{title}: {msg}")
    )

    doc_p, view_p = tiny_fixture_paths
    sub = tk.Toplevel(tk_root)
    sub.withdraw()
    win = gui.AgentWindow(sub)  # type: ignore[arg-type]
    try:
        # Fresh start defaults to DeepSeek with no testing-mode warning
        assert win._provider_label_var.get() == "DeepSeek (official, required for submission)"
        assert win._base_url_var.get() == "https://api.deepseek.com"
        assert str(win._base_url_entry["state"]) == "readonly"
        assert win._model_var.get() == "deepseek-v4-pro"
        assert win._testing_warn_var.get() == ""

        # Switching to Ollama populates localhost URL, clears model, shows plain-text warning
        win.set_provider("ollama")
        assert win._provider_label_var.get() == "Ollama (local, testing only)"
        assert win._base_url_var.get() == "http://localhost:11434/v1"
        assert str(win._base_url_entry["state"]) == "readonly"
        assert win._model_var.get() == ""
        assert (
            win._testing_warn_var.get()
            == "Testing mode: not using deepseek-v4-pro. Results do not count as the official run."
        )
        assert "cost: $0 (local)" in win._status_var.get()

        # Starting Ollama with empty model is rejected cleanly
        win._doc_var.set(str(doc_p))
        win._views_var.set(str(view_p))
        win._out_var.set(str(tmp_path))
        win.start()
        assert any("Model ID is required" in e for e in errors)

        # Switching to Custom makes Base URL editable and shows non-DeepSeek unknown cost
        win.set_provider("custom")
        assert str(win._base_url_entry["state"]) == "normal"
        assert win._base_url_var.get() == ""
        assert "cost: unknown (non-DeepSeek provider)" in win._status_var.get()
        assert "Testing mode: not using deepseek-v4-pro" in win._testing_warn_var.get()
        assert "USD cost cap is not enforced" in win._testing_warn_var.get()

        # Switching back to DeepSeek restores official defaults and clears warning
        win.set_provider("deepseek")
        assert win._base_url_var.get() == "https://api.deepseek.com"
        assert win._model_var.get() == "deepseek-v4-pro"
        assert win._testing_warn_var.get() == ""
    finally:
        if win._poll_job:
            try:
                sub.after_cancel(win._poll_job)
            except Exception:
                pass
        sub.destroy()

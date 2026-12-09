"""Tkinter/ttk desktop GUI for Architecture Code Agent."""

from __future__ import annotations

import os
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Empty, Full, Queue
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .config import (
    REQUIRED_MODEL,
    config_dir,
    delete_key,
    format_terminal_status,
    is_official_submission_run,
    load_key,
    load_settings,
    pop_config_warnings,
    resolve_key,
    save_key,
    save_settings,
    validate_settings,
)
from .engine import AgentEngine
from .errors import InputError, PolicyError
from .events import Redactor
from .llm import DeepSeekClient, probe
from .models import (
    DEEPSEEK_BASE_URL,
    OLLAMA_DUMMY_KEY,
    PROVIDER_PRESETS,
    ApprovalRequest,
    Phase,
    RunEvent,
    RunRequest,
    RunResult,
    RunStatus,
    Settings,
)

MAX_LOG_LINES = 3000
POLL_INTERVAL_MS = 100

PROVIDER_LABELS: dict[str, str] = {
    "deepseek": "DeepSeek (official, required for submission)",
    "ollama": "Ollama (local, testing only)",
    "openrouter": "OpenRouter (testing only)",
    "custom": "Custom OpenAI-compatible server (testing only)",
}
LABEL_TO_PROVIDER: dict[str, str] = {label: pid for pid, label in PROVIDER_LABELS.items()}
TESTING_MODE_WARNING = (
    "Testing mode: not using deepseek-v4-pro. Results do not count as the official run."
)


@dataclass(slots=True)
class _PendingApproval:
    request: ApprovalRequest
    event: threading.Event
    approved: bool = False


class _SettingsDialog(tk.Toplevel):
    """Modal settings editor with numeric validation and reset to defaults."""

    def __init__(self, parent: tk.Misc, current: Settings) -> None:
        super().__init__(parent)
        self.title("Settings")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.result: Settings | None = None

        frame = ttk.Frame(self, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")

        self._current = current
        self._vars: dict[str, tk.StringVar] = {
            "max_calls": tk.StringVar(value=str(current.max_calls)),
            "max_tools": tk.StringVar(value=str(current.max_tools)),
            "max_seconds": tk.StringVar(value=str(current.max_seconds)),
            "max_tokens": tk.StringVar(value=str(current.max_tokens)),
            "max_cost_usd": tk.StringVar(value=str(current.max_cost_usd)),
            "context_tokens": tk.StringVar(value=str(current.context_tokens)),
            "output_tokens": tk.StringVar(value=str(current.output_tokens)),
            "loop_cap_scale": tk.StringVar(value=str(current.loop_cap_scale)),
        }

        labels = [
            ("max_calls", "Max HTTP attempts"),
            ("max_tools", "Max tool calls"),
            ("max_seconds", "Max wall time (seconds)"),
            ("max_tokens", "Max cumulative tokens"),
            ("max_cost_usd", "Max estimated cost (USD, DeepSeek only)"),
            ("context_tokens", "Context window target (tokens)"),
            ("output_tokens", "Max output tokens per turn"),
            ("loop_cap_scale", "Loop cap scale (1-10)"),
        ]
        for row_idx, (key, lbl) in enumerate(labels):
            ttk.Label(frame, text=lbl).grid(row=row_idx, column=0, sticky="w", pady=3, padx=(0, 8))
            ttk.Entry(frame, textvariable=self._vars[key], width=28).grid(
                row=row_idx, column=1, sticky="ew", pady=3
            )

        btns = ttk.Frame(frame)
        btns.grid(row=len(labels), column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(btns, text="Reset Defaults", command=self._reset).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=4)
        ttk.Button(btns, text="Save", command=self._save).pack(side="left", padx=4)

        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _reset(self) -> None:
        d = Settings()
        self._current = d
        self._vars["max_calls"].set(str(d.max_calls))
        self._vars["max_tools"].set(str(d.max_tools))
        self._vars["max_seconds"].set(str(d.max_seconds))
        self._vars["max_tokens"].set(str(d.max_tokens))
        self._vars["max_cost_usd"].set(str(d.max_cost_usd))
        self._vars["context_tokens"].set(str(d.context_tokens))
        self._vars["output_tokens"].set(str(d.output_tokens))
        self._vars["loop_cap_scale"].set(str(d.loop_cap_scale))

    def _save(self) -> None:
        try:
            cost = Decimal(self._vars["max_cost_usd"].get().strip())
            prov = self._current.provider
            burl = self._current.base_url or PROVIDER_PRESETS.get(prov, DEEPSEEK_BASE_URL)
            mdl = self._current.model or REQUIRED_MODEL
            candidate = Settings(
                provider=prov,
                base_url=burl,
                model=mdl,
                max_calls=int(self._vars["max_calls"].get().strip()),
                max_tools=int(self._vars["max_tools"].get().strip()),
                max_seconds=int(self._vars["max_seconds"].get().strip()),
                max_tokens=int(self._vars["max_tokens"].get().strip()),
                max_cost_usd=cost,
                context_tokens=int(self._vars["context_tokens"].get().strip()),
                output_tokens=int(self._vars["output_tokens"].get().strip()),
                loop_cap_scale=float(self._vars["loop_cap_scale"].get().strip()),
            )
            validate_settings(candidate)
        except (ValueError, InvalidOperation, InputError) as exc:
            messagebox.showerror("Invalid Settings", str(exc), parent=self)
            return

        self.result = candidate
        self.destroy()


class AgentWindow:
    """Main Tkinter desktop window managing single-run worker and safe event polling."""

    def __init__(
        self,
        root: tk.Tk,
        engine_factory: Callable[..., AgentEngine] | None = None,
        *,
        probe_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._root = root
        self._engine_factory = engine_factory
        self._probe_fn = probe_fn or probe
        self._settings = load_settings()

        self._event_queue: Queue[RunEvent] = Queue(maxsize=500)
        self._control_queue: Queue[tuple[str, Any]] = Queue()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._pending_approval: _PendingApproval | None = None
        self._closing = False
        self._last_run_root: Path | None = None
        self._redactor = Redactor()
        self._poll_job: str | None = None

        self._calls_used = 0
        self._total_tokens = 0
        self._est_cost = Decimal("0")
        self._cancelled_unknown_calls = 0

        self._root.title("Architecture Code Agent")
        self._root.minsize(960, 680)
        try:
            self._root.geometry("1120x800")
        except Exception:
            pass
        self._configure_fonts()
        self._build_ui()
        self._sync_ui_from_settings()
        self._update_status("Idle")
        self._load_saved_key(self._current_provider())
        for warn in pop_config_warnings():
            self._append_log(warn)
        self._root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._poll_job = self._root.after(POLL_INTERVAL_MS, self.poll_events)

    def _configure_fonts(self) -> None:
        for fname in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            try:
                tkfont.nametofont(fname).configure(size=11)
            except Exception:
                pass

    def _build_ui(self) -> None:
        self._root.columnconfigure(0, weight=1)
        self._root.rowconfigure(0, weight=1)

        main = ttk.Frame(self._root, padding=10)
        main.grid(row=0, column=0, sticky="nsew")
        main.columnconfigure(1, weight=1)
        main.rowconfigure(12, weight=1)

        # Header
        hdr = ttk.Frame(main)
        hdr.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        hdr.columnconfigure(0, weight=1)
        ttk.Label(hdr, text="Architecture Code Agent", font=("TkDefaultFont", 14, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        self._settings_btn = ttk.Button(hdr, text="Settings", command=self._open_settings)
        self._settings_btn.grid(row=0, column=1, sticky="e")

        # Provider dropdown (above API key)
        ttk.Label(main, text="Provider").grid(row=1, column=0, sticky="w", pady=3)
        self._provider_label_var = tk.StringVar(value=PROVIDER_LABELS["deepseek"])
        self._provider_combo = ttk.Combobox(
            main,
            textvariable=self._provider_label_var,
            values=list(PROVIDER_LABELS.values()),
            state="readonly",
        )
        self._provider_combo.grid(row=1, column=1, columnspan=3, sticky="ew", padx=6, pady=3)
        self._provider_combo.bind("<<ComboboxSelected>>", self._on_provider_changed)

        # Plain-text testing-mode warning (shown whenever non-DeepSeek / non-official)
        self._testing_warn_var = tk.StringVar(value="")
        self._testing_warn_lbl = ttk.Label(
            main,
            textvariable=self._testing_warn_var,
            foreground="#7a3e00",
        )
        self._testing_warn_lbl.grid(row=2, column=1, columnspan=3, sticky="w", padx=6, pady=(0, 2))
        self._testing_warn_lbl.grid_remove()

        # Base URL & Model fields
        ttk.Label(main, text="Base URL").grid(row=3, column=0, sticky="w", pady=3)
        self._base_url_var = tk.StringVar(value=DEEPSEEK_BASE_URL)
        self._base_url_entry = ttk.Entry(main, textvariable=self._base_url_var, state="readonly")
        self._base_url_entry.grid(row=3, column=1, columnspan=3, sticky="ew", padx=6, pady=3)

        ttk.Label(main, text="Model").grid(row=4, column=0, sticky="w", pady=3)
        self._model_var = tk.StringVar(value=REQUIRED_MODEL)
        self._model_entry = ttk.Entry(main, textvariable=self._model_var)
        self._model_entry.grid(row=4, column=1, columnspan=3, sticky="ew", padx=6, pady=3)
        self._model_var.trace_add("write", lambda *_a: self._refresh_testing_warning())

        # API Key row
        ttk.Label(main, text="API key").grid(row=5, column=0, sticky="w", pady=3)
        self._key_var = tk.StringVar()
        self._key_entry = ttk.Entry(main, textvariable=self._key_var, show="*")
        self._key_entry.grid(row=5, column=1, sticky="ew", padx=6, pady=3)

        key_btns = ttk.Frame(main)
        key_btns.grid(row=5, column=2, columnspan=2, sticky="e")
        self._show_key = False
        self._show_btn = ttk.Button(key_btns, text="Show", width=7, command=self._toggle_show_key)
        self._show_btn.pack(side="left", padx=2)
        self._test_btn = ttk.Button(key_btns, text="Test connection", command=self._test_connection)
        self._test_btn.pack(side="left", padx=2)

        # Remember row
        self._remember_var = tk.BooleanVar(value=False)
        rem_frame = ttk.Frame(main)
        rem_frame.grid(row=6, column=1, columnspan=3, sticky="w", padx=6, pady=(0, 6))
        self._remember_chk = ttk.Checkbutton(
            rem_frame,
            text="Remember securely on this Windows account",
            variable=self._remember_var,
        )
        self._remember_chk.pack(side="left")
        self._forget_btn = ttk.Button(rem_frame, text="Forget saved key", command=self._forget_key)
        self._forget_btn.pack(side="left", padx=(10, 0))

        # Input selectors
        self._doc_var = tk.StringVar()
        self._views_var = tk.StringVar()
        self._out_var = tk.StringVar()

        ttk.Label(main, text="Architecture doc").grid(row=7, column=0, sticky="w", pady=3)
        self._doc_entry = ttk.Entry(main, textvariable=self._doc_var)
        self._doc_entry.grid(row=7, column=1, columnspan=2, sticky="ew", padx=6, pady=3)
        self._doc_btn = ttk.Button(main, text="Browse...", command=self._browse_doc)
        self._doc_btn.grid(row=7, column=3, sticky="e", pady=3)

        ttk.Label(main, text="Architecture views").grid(row=8, column=0, sticky="w", pady=3)
        self._views_entry = ttk.Entry(main, textvariable=self._views_var)
        self._views_entry.grid(row=8, column=1, columnspan=2, sticky="ew", padx=6, pady=3)
        self._views_btn = ttk.Button(main, text="Browse...", command=self._browse_views)
        self._views_btn.grid(row=8, column=3, sticky="e", pady=3)

        ttk.Label(main, text="Output parent").grid(row=9, column=0, sticky="w", pady=3)
        self._out_entry = ttk.Entry(main, textvariable=self._out_var)
        self._out_entry.grid(row=9, column=1, columnspan=2, sticky="ew", padx=6, pady=3)
        self._out_btn = ttk.Button(main, text="Browse...", command=self._browse_out)
        self._out_btn.grid(row=9, column=3, sticky="e", pady=3)

        # Execution opt-in + target mode + notice
        opt_frame = ttk.Frame(main)
        opt_frame.grid(row=10, column=0, columnspan=4, sticky="ew", pady=(4, 2))
        self._desktop_target_var = tk.BooleanVar(value=(self._settings.target_mode == "desktop"))
        self._desktop_target_chk = ttk.Checkbutton(
            opt_frame,
            text="Generate standalone desktop GUI application (instead of a web-based server)",
            variable=self._desktop_target_var,
        )
        self._desktop_target_chk.pack(anchor="w")
        self._allow_exec_var = tk.BooleanVar(value=False)
        self._allow_exec_chk = ttk.Checkbutton(
            opt_frame,
            text="Allow verification commands (approval still required per recipe/hash)",
            variable=self._allow_exec_var,
        )
        self._allow_exec_chk.pack(anchor="w")
        ttk.Label(
            opt_frame,
            text=(
                "Notice: selected documents & workspace code snippets "
                "are sent to the configured API endpoint."
            ),
            foreground="#444444",
        ).pack(anchor="w", pady=(2, 0))

        # Action bar + phase strip
        ctrl = ttk.Frame(main)
        ctrl.grid(row=11, column=0, columnspan=4, sticky="ew", pady=6)
        self._run_btn = ttk.Button(ctrl, text="Run", command=self.start)
        self._run_btn.pack(side="left", padx=(0, 4))
        self._stop_btn = ttk.Button(ctrl, text="Stop", command=self.stop, state="disabled")
        self._stop_btn.pack(side="left", padx=4)
        self._phase_var = tk.StringVar(value="Phase: Idle")
        ttk.Label(ctrl, textvariable=self._phase_var, width=15).pack(side="left", padx=8)

        self._phase_badges: dict[Phase, ttk.Label] = {}
        for ph in (Phase.PREPROCESS, Phase.PLAN, Phase.GENERATE, Phase.VERIFY, Phase.REPORT):
            lbl = ttk.Label(ctrl, text=ph.value.title(), relief="groove", padding=(6, 2))
            lbl.pack(side="left", padx=2)
            self._phase_badges[ph] = lbl

        self._open_out_btn = ttk.Button(
            ctrl, text="Open output folder", command=self._open_output_folder, state="disabled"
        )
        self._open_out_btn.pack(side="right")

        # Log area
        log_frame = ttk.Frame(main)
        log_frame.grid(row=12, column=0, columnspan=4, sticky="nsew", pady=(4, 4))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)

        log_font = ("Consolas", 11) if sys.platform == "win32" else ("TkFixedFont", 11)
        self._log_text = tk.Text(log_frame, state="disabled", wrap="word", height=14, font=log_font)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(log_frame, orient="vertical", command=self._log_text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self._log_text.configure(yscrollcommand=sb.set)

        self._follow_tail_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(log_frame, text="Follow tail", variable=self._follow_tail_var).grid(
            row=1, column=0, sticky="w", pady=(2, 0)
        )

        # Status bar
        self._status_var = tk.StringVar(
            value="Status: Idle  Calls: 0/60  Tokens: 0  Estimated cost: $0.00"
        )
        ttk.Label(main, textvariable=self._status_var, relief="sunken", anchor="w", padding=4).grid(
            row=13, column=0, columnspan=4, sticky="ew"
        )

    def _current_provider(self) -> str:
        return LABEL_TO_PROVIDER.get(self._provider_label_var.get(), "deepseek")

    def _sync_ui_from_settings(self) -> None:
        prov = self._settings.provider if self._settings.provider in PROVIDER_LABELS else "deepseek"
        self._provider_label_var.set(PROVIDER_LABELS[prov])
        self._base_url_entry.configure(state="normal")
        burl = self._settings.base_url if prov == "custom" else PROVIDER_PRESETS[prov]
        self._base_url_var.set(burl)
        if prov != "custom":
            self._base_url_entry.configure(state="readonly")
        self._model_var.set(self._settings.model)
        self._desktop_target_var.set(self._settings.target_mode == "desktop")
        self._refresh_testing_warning()

    def _refresh_testing_warning(self) -> None:
        prov = self._current_provider()
        mdl = self._model_var.get().strip()
        burl = self._base_url_var.get().strip()
        official = (
            prov == "deepseek" and mdl == REQUIRED_MODEL and burl.rstrip("/") == DEEPSEEK_BASE_URL
        )
        if not official:
            warn_msg = TESTING_MODE_WARNING
            if prov in ("openrouter", "custom"):
                warn_msg += " USD cost cap is not enforced (token/call/time caps still apply)."
            self._testing_warn_var.set(warn_msg)
            self._testing_warn_lbl.grid()
        else:
            self._testing_warn_var.set("")
            self._testing_warn_lbl.grid_remove()

    def set_provider(self, provider: str) -> None:
        """Select a provider by ID ('deepseek', 'ollama', 'openrouter', 'custom') and update UI."""
        if provider not in PROVIDER_LABELS:
            raise InputError("SETTINGS_INVALID", f"Unknown provider {provider!r}.")
        self._provider_label_var.set(PROVIDER_LABELS[provider])
        self._on_provider_changed()

    def _on_provider_changed(self, _event: object = None) -> None:
        prov = self._current_provider()
        self._base_url_entry.configure(state="normal")
        self._base_url_var.set(PROVIDER_PRESETS[prov])
        if prov != "custom":
            self._base_url_entry.configure(state="readonly")
        self._model_var.set(REQUIRED_MODEL if prov == "deepseek" else "")
        self._load_saved_key(prov)
        self._refresh_testing_warning()
        self._update_status("Idle")

    def _collect_validated_settings(self) -> Settings:
        prov = self._current_provider()
        burl = self._base_url_var.get().strip() if prov == "custom" else PROVIDER_PRESETS[prov]
        mdl = self._model_var.get().strip()
        tmode = "desktop" if self._desktop_target_var.get() else "auto"
        candidate = replace(
            self._settings, provider=prov, base_url=burl, model=mdl, target_mode=tmode
        )
        validate_settings(candidate)
        return candidate

    def _load_saved_key(self, provider: str = "deepseek") -> None:
        stored = load_key() if provider == "deepseek" else load_key(provider=provider)
        if stored:
            self._key_var.set(stored)
            self._remember_var.set(True)
            if not (provider == "ollama" and stored == OLLAMA_DUMMY_KEY):
                self._redactor.add_secret(stored)
        else:
            self._key_var.set("")
            self._remember_var.set(False)

    def _toggle_show_key(self) -> None:
        self._show_key = not self._show_key
        self._key_entry.configure(show="" if self._show_key else "*")
        self._show_btn.configure(text="Hide" if self._show_key else "Show")

    def _forget_key(self) -> None:
        prov = self._current_provider()
        if prov == "deepseek":
            delete_key()
        else:
            delete_key(provider=prov)
        self._key_var.set("")
        self._remember_var.set(False)
        self._append_log(f"Saved credential for '{prov}' removed from local Windows DPAPI store.")

    def _browse_doc(self) -> None:
        p = filedialog.askopenfilename(
            title="Select Architecture Documentation",
            filetypes=[("Markdown files", "*.md"), ("All files", "*.*")],
        )
        if p:
            self._doc_var.set(p)

    def _browse_views(self) -> None:
        p = filedialog.askopenfilename(
            title="Select Architecture Views",
            filetypes=[("Markdown files", "*.md"), ("All files", "*.*")],
        )
        if p:
            self._views_var.set(p)

    def _browse_out(self) -> None:
        p = filedialog.askdirectory(title="Select Output Parent Directory")
        if p:
            self._out_var.set(p)

    def _open_settings(self) -> None:
        dlg = _SettingsDialog(self._root, self._settings)
        self._root.wait_window(dlg)
        if dlg.result is not None:
            self._settings = dlg.result
            self._sync_ui_from_settings()
            try:
                save_settings(self._settings)
            except Exception as exc:
                messagebox.showwarning("Settings Save Failed", str(exc), parent=self._root)
            self._update_status("Idle")

    def _set_running_ui(self, running: bool) -> None:
        state_idle = "disabled" if running else "normal"
        for widget in (
            self._run_btn,
            self._settings_btn,
            self._model_entry,
            self._key_entry,
            self._test_btn,
            self._remember_chk,
            self._forget_btn,
            self._doc_entry,
            self._doc_btn,
            self._views_entry,
            self._views_btn,
            self._out_entry,
            self._out_btn,
            self._desktop_target_chk,
            self._allow_exec_chk,
        ):
            widget.configure(state=state_idle)
        self._provider_combo.configure(state="disabled" if running else "readonly")
        if running:
            self._base_url_entry.configure(state="disabled")
        else:
            self._base_url_entry.configure(
                state="normal" if self._current_provider() == "custom" else "readonly"
            )
        self._stop_btn.configure(state="normal" if running else "disabled")
        if not running and self._last_run_root and self._last_run_root.is_dir():
            self._open_out_btn.configure(state="normal")
        elif running:
            self._open_out_btn.configure(state="disabled")

    def _open_output_folder(self) -> None:
        if self._last_run_root and self._last_run_root.is_dir():
            if sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(str(self._last_run_root))

    def _test_connection(self) -> None:
        try:
            cfg = self._collect_validated_settings()
        except InputError as exc:
            messagebox.showerror("Invalid Configuration", str(exc), parent=self._root)
            return
        try:
            key = (
                resolve_key(self._key_var.get())
                if cfg.provider == "deepseek"
                else resolve_key(self._key_var.get(), provider=cfg.provider)
            )
        except InputError as exc:
            messagebox.showerror("API Key Required", str(exc), parent=self._root)
            return
        if not (cfg.provider == "ollama" and key == OLLAMA_DUMMY_KEY):
            self._redactor.add_secret(key)
        self._test_btn.configure(state="disabled")
        self._append_log(
            f"Probing {cfg.provider} API connection at {cfg.base_url} (model={cfg.model})..."
        )

        def worker() -> None:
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
                self._control_queue.put(
                    (
                        "probe_ok",
                        f"Probe succeeded (in={usage.input_tokens}, out={usage.output_tokens}).",
                    )
                )
            except Exception as exc:
                self._control_queue.put(("probe_err", self._redactor.clean_str(str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _format_local_time(self, iso_ts: str | None = None) -> str:
        if iso_ts:
            try:
                parsed = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
                return parsed.astimezone().strftime("%H:%M:%S")
            except ValueError:
                pass
        return datetime.now().strftime("%H:%M:%S")

    def _append_log(self, line: str, *, timestamp: str | None = None) -> None:
        clean = self._redactor.clean_str(line)
        ts = self._format_local_time(timestamp)
        prefix = "" if clean.startswith("[") else f"[{ts}] "
        self._log_text.configure(state="normal")
        self._log_text.insert("end", f"{prefix}{clean}\n")
        line_count = int(self._log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            excess = line_count - MAX_LOG_LINES
            self._log_text.delete("1.0", f"{excess + 1}.0")
        self._log_text.configure(state="disabled")
        if self._follow_tail_var.get():
            self._log_text.see("end")

    def _update_status(self, status_label: str) -> None:
        extra = ""
        if self._cancelled_unknown_calls > 0:
            noun = "call" if self._cancelled_unknown_calls == 1 else "calls"
            extra = f"  (cost of {self._cancelled_unknown_calls} cancelled {noun} unknown)"
        prov = self._current_provider()
        if prov == "ollama":
            cost_str = "cost: $0 (local)"
        elif prov != "deepseek":
            cost_str = "cost: unknown (non-DeepSeek provider)"
        else:
            cost_str = f"Estimated cost: ${self._est_cost:.4f}"
        self._status_var.set(
            f"Status: {status_label}  Calls: {self._calls_used}/{self._settings.max_calls}  "
            f"Tokens: {self._total_tokens}  {cost_str}{extra}"
        )

    def _highlight_phase(self, active: Phase) -> None:
        self._phase_var.set(f"Phase: {active.value}")
        for ph, lbl in self._phase_badges.items():
            lbl.configure(relief="solid" if ph == active else "groove")

    def _worker_emit(self, event: RunEvent) -> None:
        try:
            self._event_queue.put_nowait(event)
        except Full:
            try:
                self._event_queue.get_nowait()
                self._event_queue.put_nowait(event)
            except Exception:
                pass

    def _worker_approve(self, request: ApprovalRequest) -> bool:
        if self._cancel.is_set():
            return False
        pending = _PendingApproval(request=request, event=threading.Event(), approved=False)
        self._control_queue.put(("approval", pending))
        pending.event.wait()
        return pending.approved

    def start(self) -> None:
        """Validate inputs, persist opt-in key, and launch background generation worker."""
        if self._worker is not None and self._worker.is_alive():
            return

        doc_str = self._doc_var.get().strip()
        views_str = self._views_var.get().strip()
        out_str = self._out_var.get().strip()
        if not doc_str or not views_str or not out_str:
            messagebox.showerror(
                "Missing Inputs",
                "Select Architecture documentation, views, and output parent directory.",
                parent=self._root,
            )
            return

        try:
            self._settings = self._collect_validated_settings()
        except InputError as exc:
            messagebox.showerror("Invalid Configuration", str(exc), parent=self._root)
            return

        prov = self._settings.provider
        try:
            key = (
                resolve_key(self._key_var.get())
                if prov == "deepseek"
                else resolve_key(self._key_var.get(), provider=prov)
            )
        except InputError as exc:
            messagebox.showerror("API Key Required", str(exc), parent=self._root)
            return

        if not (prov == "ollama" and key == OLLAMA_DUMMY_KEY):
            self._redactor.add_secret(key)

        try:
            save_settings(self._settings)
        except Exception:
            pass

        entered_raw = self._key_var.get().strip()
        if self._remember_var.get() and entered_raw:
            try:
                if prov == "deepseek":
                    save_key(entered_raw)
                else:
                    save_key(entered_raw, provider=prov)
            except PolicyError as exc:
                messagebox.showwarning(
                    "Credential Persistence Unavailable",
                    f"{exc.message} Key will be kept for this session only.",
                    parent=self._root,
                )

        official = is_official_submission_run(self._settings)
        self._cancel.clear()
        self._calls_used = 0
        self._total_tokens = 0
        self._est_cost = Decimal("0")
        self._cancelled_unknown_calls = 0
        self._last_run_root = None
        self._set_running_ui(True)
        self._update_status("Running")
        self._append_log(
            f"Starting run (provider={prov}, base_url={self._settings.base_url}, "
            f"model={self._settings.model}, official_submission_run={str(official).lower()}, "
            f"output_parent={out_str})."
        )

        req = RunRequest(
            doc=Path(doc_str),
            views=Path(views_str),
            output_parent=Path(out_str),
            settings=replace(self._settings),
            allow_execution=self._allow_exec_var.get(),
        )

        def run_worker() -> None:
            try:
                engine = (
                    self._engine_factory(self._worker_emit, self._worker_approve)
                    if self._engine_factory is not None
                    else AgentEngine(DeepSeekClient, self._worker_emit, self._worker_approve)
                )
                res = engine.run(req, key, self._cancel)
                self._control_queue.put(("terminal", res))
            except Exception as exc:
                self._control_queue.put(("worker_error", self._redactor.clean_str(str(exc))))

        self._worker = threading.Thread(target=run_worker, daemon=False)
        self._worker.start()

    def stop(self) -> None:
        """Request cooperative cancellation and unblock any pending approval dialog."""
        self._cancel.set()
        if self._pending_approval is not None:
            self._pending_approval.approved = False
            self._pending_approval.event.set()
            self._pending_approval = None
        self._stop_btn.configure(state="disabled")
        prov_name = (
            "DeepSeek" if self._current_provider() == "deepseek" else self._current_provider()
        )
        self._update_status(f"Stopping, waiting for {prov_name}...")
        self._append_log(f"Stopping, waiting for {prov_name}...")

    def poll_events(self) -> None:
        """Drain event and control queues on the main Tk thread."""
        for _ in range(100):
            try:
                ev = self._event_queue.get_nowait()
            except Empty:
                break
            self._highlight_phase(ev.phase)
            local_ts = self._format_local_time(ev.at)
            self._append_log(f"[{local_ts}] [{ev.phase.value}] {ev.kind}: {ev.message}")
            if "calls_used" in ev.data:
                self._calls_used = int(ev.data["calls_used"])
            if "total_tokens" in ev.data:
                self._total_tokens = int(ev.data["total_tokens"])
            if "estimated_cost_usd" in ev.data:
                try:
                    self._est_cost = Decimal(str(ev.data["estimated_cost_usd"]))
                except InvalidOperation:
                    pass
            if "cancelled_unknown_calls" in ev.data:
                self._cancelled_unknown_calls = int(ev.data["cancelled_unknown_calls"])
            self._update_status("Stopping..." if self._cancel.is_set() else "Running")

        while True:
            try:
                kind, payload = self._control_queue.get_nowait()
            except Empty:
                break
            if kind == "probe_ok":
                self._test_btn.configure(state="normal")
                self._append_log(payload)
                messagebox.showinfo("Connection Test", payload, parent=self._root)
            elif kind == "probe_err":
                self._test_btn.configure(state="normal")
                self._append_log(f"Probe failed: {payload}")
                messagebox.showerror("Connection Test Failed", payload, parent=self._root)
            elif kind == "approval":
                pending: _PendingApproval = payload
                if self._cancel.is_set() or self._closing:
                    pending.approved = False
                    pending.event.set()
                else:
                    self._pending_approval = pending
                    req: ApprovalRequest = pending.request
                    prompt_msg = (
                        f"Recipe: {req.recipe}\n"
                        f"Command: {' '.join(req.argv)}\n"
                        f"Working directory: {req.cwd}\n"
                        f"Manifest SHA256: {req.manifest_hash}\n\n"
                        f"{req.warning}\n\n"
                        "Allow this exact operation?"
                    )
                    pending.approved = bool(
                        messagebox.askyesno(
                            "Verification Execution Approval",
                            prompt_msg,
                            parent=self._root,
                        )
                    )
                    self._pending_approval = None
                    pending.event.set()
            elif kind == "terminal":
                res: RunResult = payload
                self._last_run_root = res.root
                self._total_tokens = res.usage.input_tokens + res.usage.output_tokens
                self._est_cost = res.estimated_cost_usd
                self._set_running_ui(False)
                status_disp = format_terminal_status(
                    res.status.value,
                    self._settings.provider,
                    self._settings.model,
                    official=is_official_submission_run(self._settings),
                )
                self._update_status(status_disp)
                self._append_log(f"Run finished [{status_disp}] at {res.root}: {res.reason}")
                if self._closing:
                    self._root.destroy()
                    return
            elif kind == "worker_error":
                self._set_running_ui(False)
                self._update_status(RunStatus.FAILED.value)
                self._append_log(f"Worker error: {payload}")
                if self._closing:
                    self._root.destroy()
                    return

        if self._closing and (self._worker is None or not self._worker.is_alive()):
            self._root.destroy()
            return

        self._poll_job = self._root.after(POLL_INTERVAL_MS, self.poll_events)

    def on_close(self) -> None:
        """Handle window close cleanly without joining worker thread on Tk thread."""
        if self._worker is not None and self._worker.is_alive():
            if not messagebox.askyesno(
                "Run Active",
                "A generation run is still active. Cancel and exit?",
                parent=self._root,
            ):
                return
            self._closing = True
            self.stop()
            return
        if self._poll_job is not None:
            try:
                self._root.after_cancel(self._poll_job)
            except Exception:
                pass
        self._root.destroy()


def _enable_dpi_awareness() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def launch() -> int:
    """Launch desktop Tkinter GUI; log redacted startup diagnostic on Tk init failure."""
    _enable_dpi_awareness()
    try:
        root = tk.Tk()
    except Exception as exc:
        try:
            diag_dir = config_dir()
            diag_dir.mkdir(parents=True, exist_ok=True)
            (diag_dir / "startup_error.log").write_text(
                f"Tk initialization failed: {type(exc).__name__}: {exc}\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        return 1

    AgentWindow(root)
    root.mainloop()
    return 0

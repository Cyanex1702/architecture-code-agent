"""Single-run orchestration state machine, phase loops, and stall/batch enforcement."""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from .budget import Budget
from .config import (
    format_terminal_status,
    is_official_submission_run,
    sanitize_base_url_for_log,
    validate_settings,
)
from .context import Context, checkpoint
from .errors import AgentError, Cancelled, InputError, ProviderError, check_cancel
from .events import EventSink, Redactor
from .llm import ModelClient
from .models import (
    OLLAMA_DUMMY_KEY,
    Approve,
    Cancel,
    Emit,
    Json,
    Phase,
    RunEvent,
    RunRequest,
    RunResult,
    RunStatus,
    Settings,
    ToolResult,
    utc_now_iso,
)
from .plan import PlanStore
from .preprocess import preprocess
from .registry import ToolRegistry
from .report import write_report
from .resources import load_generate_prompt, load_plan_prompt, load_prompt
from .runner import CommandRunner
from .verify import Verifier, check_artifacts
from .workspace import Workspace, sha256_bytes

PHASE_LOOP_CAPS: dict[Phase, int] = {
    Phase.PLAN: 8,
    Phase.GENERATE: 32,
    Phase.VERIFY: 20,
}
MAX_EMPTY_STREAK = 2
MAX_EMPTY_STREAK_LOCAL = 4
MAX_NO_PROGRESS_SIG = 3
MAX_COMPACTIONS_NO_PROGRESS = 2
MAX_REPAIR_CYCLES = 3
MAX_REJECTED_FINISH_STREAK = 3


def effective_loop_caps(settings: Settings) -> dict[Phase, int]:
    """Return effective phase iteration caps scaled by ``settings.loop_cap_scale``."""
    return {
        phase: max(1, math.ceil(cap * settings.loop_cap_scale))
        for phase, cap in PHASE_LOOP_CAPS.items()
    }


def _architecture_index(arch: Json) -> Json:
    return {
        "title": arch.get("title"),
        "sources": arch.get("sources"),
        "requirements_ids": [r["id"] for r in arch.get("requirements", [])],
        "observations_count": len(arch.get("observations", [])),
        "components": [c["name"] for c in arch.get("components", [])],
        "artifacts": [
            {"id": a["id"], "kind": a["kind"], "declared_paths": a["declared_paths"]}
            for a in arch.get("artifacts", [])
        ],
        "file_references": arch.get("file_references", []),
        "diagrams_summary": [
            {
                "id": d["id"],
                "name": d["name"],
                "view": d["view"],
                "inferred_kind": d["inferred_kind"],
            }
            for d in arch.get("diagrams", [])
        ],
        "warnings_count": len(arch.get("warnings", [])),
    }


class AgentEngine:
    """Orchestrates PREPROCESS -> PLAN -> GENERATE -> VERIFY -> REPORT for a single run."""

    def __init__(
        self,
        client_factory: Callable[..., ModelClient],
        emit: Emit,
        approve: Approve,
        *,
        clock: Callable[[], float] | None = None,
        runner_factory: Callable[..., CommandRunner] | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._emit = emit
        self._approve = approve
        self._clock = clock
        self._runner_factory = runner_factory

        # Per-run active handles (cleared on exit)
        self._client: ModelClient | None = None
        self._plan_store: PlanStore | None = None
        self._verifier: Verifier | None = None
        self._architecture: Json | None = None
        self._workspace: Workspace | None = None
        self._runner: CommandRunner | None = None
        self._seen_call_ids: set[str] = set()
        self._allow_execution_active: bool = False
        self._emit_fn: Emit = emit
        self._redactor: Redactor = Redactor([])
        self._tool_rejections: list[Json] = []

    def _emit_tool_result(
        self,
        phase: Phase,
        tool_name: str,
        res: ToolResult,
        turn_num: int,
    ) -> None:
        if res.ok:
            self._emit_event(
                "tool_result",
                phase,
                f"{tool_name} -> {res.code}",
                {"tool": tool_name, "ok": True, "code": res.code},
            )
            return
        raw_msg = str(res.data.get("message", "") or "")
        if not raw_msg:
            for tail_key in ("stderr_tail", "stdout_tail"):
                tail_val = res.data.get(tail_key)
                if isinstance(tail_val, str) and tail_val.strip():
                    non_empty = [ln.strip() for ln in tail_val.splitlines() if ln.strip()]
                    if non_empty:
                        raw_msg = non_empty[-1]
                        break
        clean_msg = self._redactor.clean_str(raw_msg)[:300]
        self._tool_rejections.append(
            {
                "turn": turn_num,
                "phase": phase.value,
                "tool": tool_name,
                "code": res.code,
                "message": clean_msg,
            }
        )
        msg_line = (
            f"{tool_name} -> {res.code}: {clean_msg}" if clean_msg else f"{tool_name} -> {res.code}"
        )
        self._emit_event(
            "tool_result",
            phase,
            msg_line,
            {"tool": tool_name, "ok": False, "code": res.code, "message": clean_msg},
        )

    def _emit_event(self, kind: str, phase: Phase, message: str, data: Json | None = None) -> None:
        self._emit_fn(
            RunEvent(
                kind=kind,
                phase=phase,
                message=message,
                data=data or {},
                at=utc_now_iso(),
            )
        )

    def _next_missing_planned_file(self) -> str | None:
        if self._plan_store is None or self._workspace is None:
            return None
        plan_doc = self._plan_store.get() or {}
        plan_inner = plan_doc.get("plan")
        if not isinstance(plan_inner, dict):
            return None
        for entry in plan_inner.get("files", []):
            if not isinstance(entry, dict):
                continue
            rel = entry.get("path")
            if isinstance(rel, str) and rel and not (self._workspace.project / rel).is_file():
                return rel
        return None

    def _check_phase_gate(self, phase: Phase) -> list[str]:
        assert self._workspace is not None and self._plan_store is not None
        if phase == Phase.PLAN:
            return self._plan_store.validate_plan_ready()
        if phase == Phase.GENERATE:
            issues = check_artifacts(self._workspace, self._plan_store.get())
            return [i["message"] for i in issues]
        if phase == Phase.VERIFY:
            assert self._verifier is not None
            ev = self._verifier.evaluate()
            issues = [i["message"] for i in ev["artifact_issues"]]
            issues.extend(ev["plan_blockers"])
            if self._allow_execution_active:
                avail = set(self._runner.available_recipes()) if self._runner else set()
                plan_inner = (self._plan_store.get() or {}).get("plan") or {}
                req_recipes = set(plan_inner.get("verification_recipes", []))
                any_skipped = any(c["skipped"] for c in ev["commands"])
                if (
                    plan_inner.get("stack") != "other"
                    and req_recipes.issubset(avail)
                    and not any_skipped
                ):
                    issues.extend(ev["blocking_reasons"])
            return list(dict.fromkeys(issues))
        return []

    def _loop(
        self,
        phase: Phase,
        context: Context,
        registry: ToolRegistry,
        budget: Budget,
        cancel: Cancel,
    ) -> Json:
        assert self._client is not None
        assert self._workspace is not None
        assert self._plan_store is not None
        assert self._architecture is not None

        registry.reset_completion_candidate()
        tools = registry.schemas(phase)
        max_iters = effective_loop_caps(budget._settings)[phase]
        max_empty_streak = (
            MAX_EMPTY_STREAK if budget._settings.provider == "deepseek" else MAX_EMPTY_STREAK_LOCAL
        )

        empty_streak = 0
        rejected_finish_streak = 0
        last_rejection_msg = ""
        reads = 0
        submits = 0
        finishes = 0
        no_tool_turns = 0
        last_sig: tuple[Any, ...] | None = None
        same_sig_count = 0
        last_manifest_hash = self._workspace.snapshot()["manifest_hash"]
        last_plan_rev = self._plan_store.revision
        compactions_no_progress = 0
        length_retried = False
        repair_cycles = 0
        saw_test_failure = False
        edited_since_failure = False

        for _step in range(1, max_iters + 1):
            check_cancel(cancel)
            budget.check()

            evidence_snap = self._verifier.evaluate() if self._verifier else {}
            cp = checkpoint(
                self._workspace,
                self._architecture,
                self._plan_store.get(),
                evidence_snap,
            )
            messages = context.pack(cp, tools)
            if context.compacted_last_pack:
                self._emit_event(
                    "context_compacted",
                    phase,
                    "Context compacted oldest batch; re-seeded from checkpoint.",
                    {"compaction_count": context.compaction_count},
                )
                cur_hash = self._workspace.snapshot()["manifest_hash"]
                if cur_hash == last_manifest_hash and self._plan_store.revision == last_plan_rev:
                    compactions_no_progress += 1
                    if compactions_no_progress > MAX_COMPACTIONS_NO_PROGRESS:
                        raise AgentError(
                            "NO_PROGRESS",
                            f"Phase {phase.value} compacted {compactions_no_progress} "
                            "times without progress.",
                        )
                else:
                    compactions_no_progress = 0

            extra_complete_kw: dict[str, Any] = {}
            try:
                complete_sig = inspect.signature(self._client.complete)
                if "plan_revision" in complete_sig.parameters:
                    extra_complete_kw["plan_revision"] = self._plan_store.revision
                if "phase" in complete_sig.parameters:
                    extra_complete_kw["phase"] = phase
            except (TypeError, ValueError):
                pass

            try:
                turn = self._client.complete(
                    messages,
                    tools,
                    budget._settings.output_tokens,
                    cancel,
                    **extra_complete_kw,
                )
                length_retried = False
            except ProviderError as exc:
                if exc.code in ("PROVIDER_LENGTH", "CONTEXT_LIMIT") and not length_retried:
                    length_retried = True
                    context.reset_batches()
                    context.inject_user_note(
                        f"Previous response hit {exc.code}; continue concisely from checkpoint."
                    )
                    self._emit_event(
                        "context_reset",
                        phase,
                        f"Resetting conversation history from checkpoint after {exc.code}.",
                        {"code": exc.code},
                    )
                    continue
                raise

            if not turn.calls:
                no_tool_turns += 1
                empty_streak += 1
                context.append_turn(turn, [])
                if empty_streak >= max_empty_streak:
                    raise AgentError(
                        "NO_PROGRESS",
                        f"Model returned {empty_streak} consecutive turns with no tool "
                        f"calls in {phase.value} (limit {max_empty_streak}).",
                    )
                missing = self._check_phase_gate(phase)
                if budget._settings.provider != "deepseek":
                    if getattr(turn, "had_prose_tool_call", False):
                        snippet = getattr(turn, "prose_trailing_snippet", None)
                        if snippet:
                            hint = (
                                "I found a tool call, but there is extra text after it: "
                                f"'{snippet}'. Send only the JSON."
                            )
                        else:
                            hint = (
                                "I found a tool call inside prose. Send it as the whole reply "
                                "or use real tool calling."
                            )
                    elif phase == Phase.PLAN:
                        if (self._plan_store.get() or {}).get("plan") is not None and not missing:
                            hint = (
                                "The plan is already accepted. Reply with a real tool call: "
                                "finish_phase with {phase: PLAN, summary: <one line>, "
                                "blockers: []}. Do not resubmit the plan."
                            )
                        else:
                            hint = (
                                "Your last reply had no tool call. Reply with a real tool call "
                                "(not text). To submit the plan call submit_plan with "
                                "{expected_revision, plan}."
                            )
                    elif phase in (Phase.GENERATE, Phase.VERIFY):
                        if not missing:
                            hint = (
                                f"All required checks for {phase.value} are satisfied. "
                                "Reply with a real tool call: call finish_phase now with "
                                f"{{phase: {phase.value}, summary: <one line>, blockers: []}}."
                            )
                        elif phase == Phase.GENERATE:
                            next_file = self._next_missing_planned_file()
                            if next_file:
                                hint = (
                                    "Your last reply had no tool call. Write the next missing "
                                    f"planned file {next_file!r} by calling write_file with "
                                    f'{{"path": "{next_file}", "content": "<full file text>"}} '
                                    "(omit expected_sha256 for new files)."
                                )
                            else:
                                hint = (
                                    "Your last reply had no tool call. Reply with a real tool "
                                    "call (not text)."
                                )
                        else:
                            hint = (
                                "Your last reply had no tool call. Reply with a real tool call "
                                "(not text)."
                            )
                    else:
                        hint = (
                            "Your last reply had no tool call. Reply with a real tool call "
                            "(not text)."
                        )
                    raw_text = (turn.content or "").lstrip()
                    if (
                        raw_text.startswith("<tool_response>")
                        or '"ok":true,"code"' in raw_text
                        or '"ok": true, "code"' in raw_text
                    ):
                        hint += " Do not write tool results yourself. The host writes them."
                else:
                    hint = (
                        "No tool calls were returned. Complete required actions or "
                        "call finish_phase alone."
                    )
                if missing:
                    hint += f" Missing gate items: {missing[:5]}"
                context.inject_user_note(hint)
                continue

            # Validate unique tool call IDs across the run
            batch_ids: set[str] = set()
            for call in turn.calls:
                if call.id in batch_ids or call.id in self._seen_call_ids:
                    raise ProviderError(
                        "PROVIDER_PROTOCOL",
                        f"Duplicate or reused tool_call id: {call.id!r}",
                    )
                batch_ids.add(call.id)
                self._seen_call_ids.add(call.id)

            has_finish = any(c.name == "finish_phase" for c in turn.calls)
            results: list[ToolResult] = []
            accepted_candidate: Json | None = None
            last_gate_issues: list[str] = []
            for call in turn.calls:
                check_cancel(cancel)
                if call.name in {"read_architecture", "read_source", "list_dir", "read_file"}:
                    reads += 1
                elif call.name == "submit_plan":
                    submits += 1
                elif call.name == "finish_phase":
                    finishes += 1
                if call.name == "finish_phase" and has_finish and len(turn.calls) > 1:
                    res = ToolResult(
                        False,
                        "INVALID_BATCH",
                        {"message": ("finish_phase must be the only tool call in its response.")},
                    )
                    last_rejection_msg = self._redactor.clean_str(str(res.data.get("message", "")))[
                        :300
                    ]
                    results.append(res)
                    self._emit_tool_result(phase, call.name, res, _step)
                    continue
                res = registry.dispatch(call, phase)
                if len(turn.calls) == 1 and call.name == "finish_phase" and res.ok:
                    gate_issues = self._check_phase_gate(phase)
                    if gate_issues:
                        last_gate_issues = list(gate_issues[:6])
                        registry.reset_completion_candidate()
                        if (
                            phase == Phase.PLAN
                            and (self._plan_store.get() or {}).get("plan") is None
                        ):
                            next_step = (
                                f"No approved plan exists. Call submit_plan with "
                                f"expected_revision={self._plan_store.revision} and a complete "
                                "plan. Do not call finish_phase until submit_plan returns ok:true."
                            )
                        elif phase == Phase.GENERATE:
                            next_step = (
                                "Create or update all missing planned files before calling "
                                "finish_phase."
                            )
                        elif phase == Phase.VERIFY:
                            next_step = (
                                "Run required verification commands and complete pending todos "
                                "before calling finish_phase."
                            )
                        else:
                            next_step = (
                                "Resolve all listed gate issues before calling finish_phase."
                            )
                        res = ToolResult(
                            False,
                            "FINISH_REJECTED",
                            {
                                "message": f"finish_phase refused: {'; '.join(gate_issues[:6])}",
                                "next_step": next_step,
                                "issues": gate_issues[:6],
                            },
                        )
                    else:
                        accepted_candidate = registry.completion_candidate()
                if not res.ok and isinstance(res.data.get("message"), str):
                    last_rejection_msg = self._redactor.clean_str(res.data["message"])[:300]
                results.append(res)
                self._emit_tool_result(phase, call.name, res, _step)

            context.append_turn(turn, results)

            lone_finish_rejected = (
                len(turn.calls) == 1
                and turn.calls[0].name == "finish_phase"
                and results[0].code == "FINISH_REJECTED"
            )
            if lone_finish_rejected:
                rejected_finish_streak += 1
                if rejected_finish_streak >= MAX_REJECTED_FINISH_STREAK:
                    raise AgentError(
                        "NO_PROGRESS",
                        f"finish_phase was refused {rejected_finish_streak} times: "
                        f"{'; '.join(last_gate_issues)}",
                    )
            else:
                empty_streak = 0
                rejected_finish_streak = 0

            if phase == Phase.VERIFY:
                for call, res in zip(turn.calls, results, strict=True):
                    if call.name in {"write_file", "edit_file"} and res.ok and saw_test_failure:
                        edited_since_failure = True
                    elif call.name == "run_command" and res.code == "TEST_FAILED":
                        if edited_since_failure:
                            repair_cycles += 1
                            edited_since_failure = False
                            if repair_cycles >= MAX_REPAIR_CYCLES:
                                raise AgentError(
                                    "NO_PROGRESS",
                                    f"Exceeded maximum {MAX_REPAIR_CYCLES} failed "
                                    "test repair cycles.",
                                )
                        saw_test_failure = True

            cur_hash = self._workspace.snapshot()["manifest_hash"]
            cur_rev = self._plan_store.revision
            if cur_hash != last_manifest_hash or cur_rev != last_plan_rev:
                last_manifest_hash = cur_hash
                last_plan_rev = cur_rev
                compactions_no_progress = 0

            if accepted_candidate is not None:
                return accepted_candidate

            call_sigs = tuple(
                (c.name, sha256_bytes(c.arguments.encode("utf-8")), r.code)
                for c, r in zip(turn.calls, results, strict=True)
            )
            sig = (phase.value, cur_rev, cur_hash, call_sigs)
            if sig == last_sig:
                same_sig_count += 1
                if same_sig_count >= MAX_NO_PROGRESS_SIG:
                    raise AgentError(
                        "NO_PROGRESS",
                        f"Phase {phase.value} stalled with identical state/results "
                        f"{same_sig_count} times.",
                    )
            else:
                last_sig = sig
                same_sig_count = 1

        raise AgentError(
            "NO_PROGRESS",
            f"{phase.value} reached its limit of {max_iters} turns. "
            f"Last host feedback: {last_rejection_msg or 'none'}. "
            f"Turns used: reads={reads}, submits={submits}, finishes={finishes}, "
            f"no-tool turns={no_tool_turns}.",
        )

    def run(self, request: RunRequest, key: str, cancel: Cancel) -> RunResult:
        """Execute a complete bounded generation run."""
        validate_settings(request.settings)
        secrets = (
            []
            if (request.settings.provider == "ollama" and key == OLLAMA_DUMMY_KEY)
            else ([key] if key else [])
        )
        redactor = Redactor(secrets)
        self._redactor = redactor
        self._tool_rejections = []
        official = is_official_submission_run(request.settings)
        clean_url = sanitize_base_url_for_log(request.settings.base_url)
        self._seen_call_ids = set()
        self._allow_execution_active = bool(request.allow_execution)
        phase_timeline: list[Json] = []

        # Create workspace exclusively before starting sink/run
        ws = Workspace.create(request.output_parent)
        self._workspace = ws
        sink = EventSink(queue=None, log_path=ws.meta / "events.jsonl", redactor=redactor)

        def combined_emit(ev: RunEvent) -> None:
            sink.emit(ev)
            self._emit(ev)

        self._emit_fn = combined_emit
        caps = effective_loop_caps(request.settings)
        caps_str = f"{caps[Phase.PLAN]}/{caps[Phase.GENERATE]}/{caps[Phase.VERIFY]}"
        self._emit_event(
            "header",
            Phase.PREPROCESS,
            f"provider={request.settings.provider} base_url={clean_url} "
            f"model={request.settings.model} official_submission_run={str(official).lower()} "
            f"caps={caps_str}",
            {
                "provider": request.settings.provider,
                "base_url": clean_url,
                "model": request.settings.model,
                "official_submission_run": official,
                "loop_cap_scale": request.settings.loop_cap_scale,
                "effective_caps": {p.value: c for p, c in caps.items()},
            },
        )
        budget = (
            Budget(request.settings, clock=self._clock) if self._clock else Budget(request.settings)
        )

        status = RunStatus.FAILED
        reason = "Run did not complete."
        runner: CommandRunner | None = None
        client: ModelClient | None = None
        plan_store: PlanStore | None = None
        verifier: Verifier | None = None
        arch: Json | None = None

        try:
            check_cancel(cancel)
            phase_timeline.append(
                {"phase": Phase.PREPROCESS.value, "at": utc_now_iso(), "detail": "start"}
            )
            self._emit_event(
                "phase", Phase.PREPROCESS, "Validating and preprocessing input documents."
            )

            if request.doc.resolve() == request.views.resolve():
                raise InputError(
                    "INPUT_INVALID",
                    "Architecture documentation and views must be distinct files.",
                )
            doc_raw = request.doc.read_bytes() if request.doc.is_file() else b""
            views_raw = request.views.read_bytes() if request.views.is_file() else b""
            doc_text = ws.read_input(request.doc)
            views_text = ws.read_input(request.views)
            if len(doc_raw) + len(views_raw) > 1024 * 1024:
                raise InputError("INPUT_TOO_LARGE", "Combined input files exceed 1 MiB.")

            # Copy normalized inputs into .agent/input/
            input_dir = ws.meta / "input"
            input_dir.mkdir(parents=True, exist_ok=True)
            (input_dir / "Architecture_Documentation.md").write_text(
                doc_text, encoding="utf-8", newline="\n"
            )
            (input_dir / "Architecture_View.md").write_text(
                views_text, encoding="utf-8", newline="\n"
            )

            arch = preprocess(
                doc_text,
                views_text,
                doc_filename=request.doc.name,
                views_filename=request.views.name,
                doc_raw_sha256=sha256_bytes(doc_raw),
                views_raw_sha256=sha256_bytes(views_raw),
            )
            self._architecture = arch
            ws.write_meta("architecture.json", arch)

            plan_store = PlanStore(ws, arch)
            self._plan_store = plan_store
            verifier = Verifier(ws, plan_store)
            self._verifier = verifier

            if self._runner_factory is not None:
                runner = self._runner_factory(
                    ws,
                    cancel,
                    self._approve,
                    combined_emit,
                    redactor,
                    request.allow_execution,
                    budget.remaining_seconds,
                )
            else:
                runner = CommandRunner(
                    ws,
                    cancel,
                    self._approve,
                    combined_emit,
                    redactor,
                    allow_execution=request.allow_execution,
                    remaining_seconds_fn=budget.remaining_seconds,
                )
            self._runner = runner

            client = self._client_factory(key, request.settings, budget, combined_emit)
            self._client = client

            sources = {"documentation": doc_text, "views": views_text}
            registry = ToolRegistry(
                workspace=ws,
                architecture=arch,
                sources=sources,
                plan=plan_store,
                runner=runner,
                budget=budget,
                cancel=cancel,
                record_command=verifier.record,
                provider=request.settings.provider,
            )

            limits_summary = {
                "max_calls": request.settings.max_calls,
                "max_tools": request.settings.max_tools,
                "max_seconds": request.settings.max_seconds,
                "max_tokens": request.settings.max_tokens,
                "max_cost_usd": str(request.settings.max_cost_usd),
            }
            arch_idx = _architecture_index(arch)
            avail_recipes = runner.available_recipes()
            delivery_target = (
                "MANDATORY TARGET FORM FACTOR — STANDALONE DESKTOP APPLICATION (NOT WEB-BASED): "
                "Deliver a native local DESKTOP GUI application (prefer Python 3.11 "
                "standard-library tkinter + sqlite3 with pytest unit tests so PY_INSTALL and "
                "PY_TEST execute offline with zero external servers). Even if the source "
                "architecture prose mentions web browsers, HTML, REST/Express, or cloud "
                "services, implement the user interface as a standalone desktop tkinter window "
                "(intro/menu view, interactive gameplay/workflow views, score/history view, "
                "pause/resume, and credential-protected admin/question editor) backed by local "
                "durable storage (sqlite3 or atomic JSON), and document this desktop adaptation "
                "from the web/cloud prose in docs/architecture-decisions.md. Keep all domain, "
                "state-machine, auth, and persistence logic in headless-importable Python "
                "modules separate from root.mainloop() so automated pytest tests run fast and "
                "never block on an interactive GUI window. Do NOT build a localhost web server "
                "or browser UI."
                if request.settings.target_mode == "desktop"
                else (
                    "Implement the target application form factor as described in the "
                    "architecture documents."
                )
            )

            # PLAN phase
            phase_timeline.append(
                {"phase": Phase.PLAN.value, "at": utc_now_iso(), "detail": "start"}
            )
            self._emit_event("phase", Phase.PLAN, "Planning implementation.")
            plan_ctx = Context(
                load_plan_prompt(request.settings.provider),
                {
                    "phase": Phase.PLAN.value,
                    "delivery_target": delivery_target,
                    "architecture_index": arch_idx,
                    "plan": plan_store.get(),
                    "limits": limits_summary,
                    "available_recipes": avail_recipes,
                },
                request.settings,
            )
            self._loop(Phase.PLAN, plan_ctx, registry, budget, cancel)

            # GENERATE phase
            phase_timeline.append(
                {"phase": Phase.GENERATE.value, "at": utc_now_iso(), "detail": "start"}
            )
            self._emit_event("phase", Phase.GENERATE, "Generating project source, tests, and docs.")
            gen_ctx = Context(
                load_generate_prompt(request.settings.provider),
                {
                    "phase": Phase.GENERATE.value,
                    "delivery_target": delivery_target,
                    "architecture_index": arch_idx,
                    "plan": plan_store.get(),
                    "limits": limits_summary,
                    "available_recipes": avail_recipes,
                },
                request.settings,
            )
            self._loop(Phase.GENERATE, gen_ctx, registry, budget, cancel)

            # VERIFY phase
            phase_timeline.append(
                {"phase": Phase.VERIFY.value, "at": utc_now_iso(), "detail": "start"}
            )
            self._emit_event("phase", Phase.VERIFY, "Verifying generated artifacts and tests.")
            ver_ctx = Context(
                load_prompt("verify"),
                {
                    "phase": Phase.VERIFY.value,
                    "delivery_target": delivery_target,
                    "architecture_index": arch_idx,
                    "plan": plan_store.get(),
                    "limits": limits_summary,
                    "available_recipes": avail_recipes,
                },
                request.settings,
            )
            ver_candidate = self._loop(Phase.VERIFY, ver_ctx, registry, budget, cancel)

            if verifier.is_success():
                status = RunStatus.SUCCESS
                reason = ver_candidate.get("summary") or "Generation and verification passed."
            else:
                ev = verifier.evaluate()
                snap = ws.snapshot()
                if snap["file_count"] > 0 and not ev["artifact_issues"]:
                    status = RunStatus.PARTIAL
                    reason = "; ".join(ev["blocking_reasons"]) or "Verification incomplete."
                elif snap["file_count"] > 0:
                    status = RunStatus.PARTIAL
                    reason = "; ".join(ev["blocking_reasons"]) or "Generated artifacts incomplete."
                else:
                    status = RunStatus.FAILED
                    reason = "; ".join(ev["blocking_reasons"]) or "No usable output produced."

        except Cancelled as exc:
            status = RunStatus.CANCELLED
            reason = exc.message
        except AgentError as exc:
            snap = ws.snapshot()
            usable = (
                snap["file_count"] > 0
                and plan_store is not None
                and plan_store.get().get("plan") is not None
                and exc.code
                not in {"AUTH_FAILED", "INPUT_INVALID", "INPUT_TOO_LARGE", "UML_MISSING"}
            )
            status = RunStatus.PARTIAL if usable else RunStatus.FAILED
            reason = str(exc)
        except Exception as exc:
            status = RunStatus.FAILED
            reason = f"Unexpected internal error: {type(exc).__name__}"
            self._emit_event("error", Phase.REPORT, redactor.clean_str(reason), {"error": str(exc)})
        finally:
            if runner is not None:
                runner.terminate()
            if client is not None:
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

            phase_timeline.append(
                {"phase": Phase.REPORT.value, "at": utc_now_iso(), "detail": status.value}
            )
            ver_summary = (
                verifier.evaluate()
                if verifier is not None
                else {"commands": [], "blocking_reasons": [reason]}
            )
            plan_doc = plan_store.get() if plan_store is not None else None
            settings_summary = {
                "provider": request.settings.provider,
                "base_url": clean_url,
                "model": request.settings.model,
                "official_submission_run": official,
                "target_mode": request.settings.target_mode,
                "max_calls": request.settings.max_calls,
                "max_tools": request.settings.max_tools,
                "max_seconds": request.settings.max_seconds,
                "max_tokens": request.settings.max_tokens,
                "max_cost_usd": str(request.settings.max_cost_usd),
                "loop_cap_scale": request.settings.loop_cap_scale,
                "effective_caps": {
                    p.value: c for p, c in effective_loop_caps(request.settings).items()
                },
                "allow_execution": request.allow_execution,
            }
            report_error: str | None = None
            try:
                write_report(
                    ws,
                    status,
                    reason,
                    arch,
                    plan_doc,
                    ver_summary,
                    budget.snapshot(),
                    settings_summary=settings_summary,
                    phase_timeline=phase_timeline,
                    redactor=redactor,
                    tool_rejections=self._tool_rejections[-8:],
                )
            except Exception as exc:
                report_error = f"REPORT_FAILED: {exc}"

            final_reason = reason if report_error is None else f"{reason} ({report_error})"
            status_display = format_terminal_status(
                status.value,
                request.settings.provider,
                request.settings.model,
                official=official,
            )
            self._emit_event(
                "terminal",
                Phase.REPORT,
                f"Run finished with status={status_display}: {final_reason}",
                {
                    "status": status.value,
                    "status_display": status_display,
                    "official_submission_run": official,
                    "root": str(ws.root),
                    "reason": final_reason,
                    "calls_used": budget.calls_used,
                    "total_tokens": budget.total_tokens,
                    "estimated_cost_usd": str(
                        budget.estimated_cost_usd.quantize(Decimal("0.000001"))
                    ),
                    "cancelled_unknown_calls": budget.cancelled_unknown_calls,
                },
            )
            sink.close()
            self._client = None
            self._runner = None

        return RunResult(
            status=status,
            root=ws.root,
            reason=final_reason,
            usage=budget.usage(),
            estimated_cost_usd=budget.estimated_cost_usd,
        )


def BudgetError_or_no_progress(phase: Phase, cap: int) -> AgentError:
    return AgentError(
        "NO_PROGRESS",
        f"Phase {phase.value} exceeded loop iteration cap ({cap}) without completion.",
    )

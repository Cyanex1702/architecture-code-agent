"""Headless CLI for preprocessing and running Architecture Code Agent."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import (
    BASE_URL_ENV_VAR,
    LOOP_CAP_SCALE_ENV_VAR,
    PROVIDER_ENV_VAR,
    REQUIRED_MODEL,
    format_terminal_status,
    is_official_submission_run,
    load_settings,
    resolve_key,
    sanitize_base_url_for_log,
    validate_settings,
)
from .engine import AgentEngine, effective_loop_caps
from .errors import AgentError, Cancelled, InputError
from .events import Redactor
from .llm import DeepSeekClient
from .models import (
    OLLAMA_DUMMY_KEY,
    PROVIDER_PRESETS,
    VALID_PROVIDERS,
    ApprovalRequest,
    RunEvent,
    RunRequest,
    RunStatus,
    Settings,
)
from .preprocess import preprocess
from .report import write_report
from .workspace import Workspace, sha256_bytes


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for preprocess and run subcommands."""
    parser = argparse.ArgumentParser(
        prog="python -m agent_app",
        description=(
            "Architecture Code Agent headless CLI. DeepSeek (deepseek-v4-pro via official "
            "https://api.deepseek.com) is the default and required for the assignment; "
            "other providers are for testing only."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser(
        "preprocess",
        help="Validate and extract Markdown + PlantUML inputs without API calls.",
    )
    p_pre.add_argument(
        "--doc", type=Path, required=True, help="Path to Architecture_Documentation.md"
    )
    p_pre.add_argument("--views", type=Path, required=True, help="Path to Architecture_View.md")
    p_pre.add_argument("--out", type=Path, required=True, help="Output parent directory")

    p_run = sub.add_parser(
        "run",
        description=(
            "Run architecture-to-repository generation. DeepSeek (deepseek-v4-pro) is the "
            "default and required for the assignment; non-DeepSeek providers are for testing only."
        ),
        help=(
            "Run end-to-end generation (default: official DeepSeek deepseek-v4-pro, "
            "required for the assignment)."
        ),
    )
    p_run.add_argument(
        "--doc", type=Path, required=True, help="Path to Architecture_Documentation.md"
    )
    p_run.add_argument("--views", type=Path, required=True, help="Path to Architecture_View.md")
    p_run.add_argument("--out", type=Path, required=True, help="Output parent directory")
    p_run.add_argument(
        "--accept-remote-processing",
        action="store_true",
        help="Acknowledge sending selected documents and workspace snippets to the configured API.",
    )
    p_run.add_argument(
        "--allow-execution",
        action="store_true",
        help="Allow verification commands (still requires interactive approval per recipe/hash).",
    )
    p_run.add_argument(
        "--approve-reviewed-execution",
        action="store_true",
        help="Non-interactive approval for isolated CI or pre-reviewed environments only.",
    )
    p_run.add_argument(
        "--provider",
        choices=list(VALID_PROVIDERS),
        default=None,
        help=(
            "Provider preset: 'deepseek' (default, required for the assignment) or "
            "'ollama', 'openrouter', 'custom' (testing only; env: AGENT_PROVIDER)."
        ),
    )
    p_run.add_argument(
        "--base-url",
        type=str,
        default=None,
        help="Override provider base URL (env: AGENT_BASE_URL; http:// only for localhost).",
    )
    p_run.add_argument(
        "--model",
        type=str,
        default=None,
        help=(
            "Model ID (default: deepseek-v4-pro for deepseek, required for the assignment; "
            "required with no default for other providers)."
        ),
    )
    p_run.add_argument("--max-calls", type=int, default=None)
    p_run.add_argument("--max-tools", type=int, default=None)
    p_run.add_argument("--max-seconds", type=int, default=None)
    p_run.add_argument("--max-tokens", type=int, default=None)
    p_run.add_argument("--max-cost-usd", type=str, default=None)
    p_run.add_argument("--context-tokens", type=int, default=None)
    p_run.add_argument("--output-tokens", type=int, default=None)
    p_run.add_argument(
        "--loop-cap-scale",
        type=float,
        default=None,
        help=(
            "Scale factor (1.0-10.0) for phase loop caps "
            "(default: 1.0 for deepseek, 3.0 for other providers; env: AGENT_LOOP_CAP_SCALE)."
        ),
    )

    p_studio = sub.add_parser(
        "studio",
        help="Launch the TypeScript/React Web Studio dashboard on localhost.",
    )
    p_studio.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Loopback bind address (default: 127.0.0.1).",
    )
    p_studio.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port to bind (default: 8765; falls back to a free port if occupied).",
    )
    p_studio.add_argument(
        "--no-open",
        action="store_true",
        help="Do not automatically open the Web Studio URL in a browser.",
    )

    return parser.parse_args(argv)


def cli_approve(request: ApprovalRequest) -> bool:
    """Prompt interactively on stderr/stdin for explicit verification execution consent."""
    print("\n--- Verification Execution Approval Required ---", file=sys.stderr)
    print(f"Recipe       : {request.recipe}", file=sys.stderr)
    print(f"Command argv : {request.argv}", file=sys.stderr)
    print(f"Working dir  : {request.cwd}", file=sys.stderr)
    print(f"Manifest hash: {request.manifest_hash}", file=sys.stderr)
    print(f"Warning      : {request.warning}", file=sys.stderr)
    if not sys.stdin or not sys.stdin.isatty():
        print("Non-interactive stdin; denying verification execution.", file=sys.stderr)
        return False
    try:
        answer = input("Approve this exact operation? [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


def _apply_overrides(base: Settings, args: argparse.Namespace) -> Settings:
    cli_prov = getattr(args, "provider", None)
    env_prov = os.environ.get(PROVIDER_ENV_VAR, "").strip() or None
    provider = cli_prov or env_prov or base.provider or "deepseek"
    if provider not in VALID_PROVIDERS:
        raise InputError(
            "SETTINGS_INVALID",
            f"Invalid provider {provider!r}; expected one of {', '.join(VALID_PROVIDERS)}.",
        )

    cli_url = getattr(args, "base_url", None)
    env_url = os.environ.get(BASE_URL_ENV_VAR, "").strip() or None
    if cli_url is not None:
        base_url = cli_url
    elif env_url is not None:
        base_url = env_url
    elif provider != base.provider:
        base_url = PROVIDER_PRESETS.get(provider, "")
    else:
        base_url = base.base_url

    cli_model = getattr(args, "model", None)
    if cli_model is not None:
        model = cli_model
    elif provider != base.provider:
        model = REQUIRED_MODEL if provider == "deepseek" else ""
    else:
        model = base.model

    updates: dict[str, object] = {
        "provider": provider,
        "base_url": base_url,
        "model": model,
    }
    for field_name in (
        "max_calls",
        "max_tools",
        "max_seconds",
        "max_tokens",
        "context_tokens",
        "output_tokens",
    ):
        val = getattr(args, field_name, None)
        if val is not None:
            updates[field_name] = val
    if getattr(args, "max_cost_usd", None) is not None:
        try:
            updates["max_cost_usd"] = Decimal(args.max_cost_usd)
        except InvalidOperation as exc:
            raise InputError(
                "SETTINGS_INVALID", f"Invalid --max-cost-usd: {args.max_cost_usd}"
            ) from exc

    cli_scale = getattr(args, "loop_cap_scale", None)
    env_scale = os.environ.get(LOOP_CAP_SCALE_ENV_VAR, "").strip() or None
    if cli_scale is not None:
        updates["loop_cap_scale"] = cli_scale
    elif env_scale is not None:
        try:
            updates["loop_cap_scale"] = float(env_scale)
        except ValueError as exc:
            raise InputError(
                "SETTINGS_INVALID",
                f"Invalid {LOOP_CAP_SCALE_ENV_VAR}: {env_scale!r}",
            ) from exc
    elif provider != base.provider:
        updates["loop_cap_scale"] = 1.0 if provider == "deepseek" else 3.0

    merged = replace(base, **updates)
    validate_settings(merged)
    return merged


def _run_preprocess(args: argparse.Namespace) -> int:
    if args.doc.resolve() == args.views.resolve():
        raise InputError("INPUT_INVALID", "Documentation and views must be distinct files.")
    ws = Workspace.create(args.out)
    doc_raw = args.doc.read_bytes() if args.doc.is_file() else b""
    views_raw = args.views.read_bytes() if args.views.is_file() else b""
    doc_text = ws.read_input(args.doc)
    views_text = ws.read_input(args.views)
    if len(doc_raw) + len(views_raw) > 1024 * 1024:
        raise InputError("INPUT_TOO_LARGE", "Combined input files exceed 1 MiB.")

    input_dir = ws.meta / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    (input_dir / "Architecture_Documentation.md").write_text(
        doc_text, encoding="utf-8", newline="\n"
    )
    (input_dir / "Architecture_View.md").write_text(views_text, encoding="utf-8", newline="\n")

    arch = preprocess(
        doc_text,
        views_text,
        doc_filename=args.doc.name,
        views_filename=args.views.name,
        doc_raw_sha256=sha256_bytes(doc_raw),
        views_raw_sha256=sha256_bytes(views_raw),
    )
    ws.write_meta("architecture.json", arch)
    write_report(
        ws,
        RunStatus.SUCCESS,
        "Offline preprocessing completed.",
        arch,
        None,
        {"commands": [], "blocking_reasons": []},
        {},
    )
    print(
        json.dumps(
            {
                "status": "PREPROCESS_OK",
                "root": str(ws.root),
                "requirements": [r["id"] for r in arch["requirements"]],
                "diagrams": len(arch["diagrams"]),
                "warnings": len(arch["warnings"]),
            }
        )
    )
    return 0


def main(
    argv: list[str] | None = None,
    *,
    engine_factory: Callable[..., AgentEngine] | None = None,
    key_resolver: Callable[[], str] | None = None,
) -> int:
    """CLI entrypoint returning process exit code (0/2/3/4/130)."""
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return 0 if code == 0 else 2

    try:
        if args.command == "preprocess":
            return _run_preprocess(args)

        if args.command == "studio":
            from .web_server import run_studio

            return run_studio(
                host=args.host,
                port=args.port,
                open_browser=not args.no_open,
            )

        if not args.accept_remote_processing:
            raise InputError(
                "CONSENT_REQUIRED",
                "Remote processing consent required: pass --accept-remote-processing to confirm "
                "sending selected documents and snippets to DeepSeek.",
            )

        settings = _apply_overrides(load_settings(), args)
        if key_resolver is not None:
            key = key_resolver()
        else:
            try:
                key = (
                    resolve_key(None)
                    if settings.provider == "deepseek"
                    else resolve_key(None, provider=settings.provider)
                )
            except InputError:
                if sys.stdin and sys.stdin.isatty():
                    key = getpass.getpass(f"{settings.provider} API key: ").strip()
                    if not key:
                        raise
                else:
                    raise

        secrets = (
            []
            if (settings.provider == "ollama" and key == OLLAMA_DUMMY_KEY)
            else ([key] if key else [])
        )
        redactor = Redactor(secrets)
        official = is_official_submission_run(settings)
        clean_url = sanitize_base_url_for_log(settings.base_url)
        caps = effective_loop_caps(settings)
        caps_str = f"{caps['PLAN']}/{caps['GENERATE']}/{caps['VERIFY']}"
        print(
            f"[HEADER] provider={settings.provider} base_url={clean_url} "
            f"model={settings.model} official_submission_run={str(official).lower()} "
            f"caps={caps_str}",
            file=sys.stderr,
        )
        cancel = threading.Event()
        prev_handler = None
        is_main = threading.current_thread() is threading.main_thread()

        def _sigint_handler(_signum: int, _frame: object) -> None:
            cancel.set()
            print("\n[CANCEL] Cancellation requested; stopping cleanly...", file=sys.stderr)

        if is_main:
            prev_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, _sigint_handler)

        def emit_stderr(ev: RunEvent) -> None:
            msg = redactor.clean_str(ev.message)
            print(f"[{ev.at}] [{ev.phase.value}] {ev.kind}: {msg}", file=sys.stderr)

        if args.approve_reviewed_execution:
            allow_exec = True

            def approve_cb(_req: ApprovalRequest) -> bool:
                return True

        elif args.allow_execution:
            allow_exec = True
            approve_cb = cli_approve
        else:
            allow_exec = False

            def approve_cb(_req: ApprovalRequest) -> bool:
                return False

        try:
            factory = engine_factory or (
                lambda: AgentEngine(DeepSeekClient, emit_stderr, approve_cb)
            )
            engine = factory()
            req = RunRequest(
                doc=args.doc,
                views=args.views,
                output_parent=args.out,
                settings=settings,
                allow_execution=allow_exec,
            )
            result = engine.run(req, key, cancel)
        finally:
            if is_main and prev_handler is not None:
                signal.signal(signal.SIGINT, prev_handler)

        if settings.provider == "ollama":
            cost_disp = "cost: $0 (local)"
        elif settings.provider != "deepseek":
            cost_disp = "cost: unknown (non-DeepSeek provider)"
        else:
            cost_disp = f"${result.estimated_cost_usd}"

        status_disp = format_terminal_status(
            result.status.value,
            settings.provider,
            settings.model,
            official=official,
        )
        print(
            json.dumps(
                {
                    "status": result.status.value,
                    "status_display": status_disp,
                    "provider": settings.provider,
                    "base_url": clean_url,
                    "model": settings.model,
                    "official_submission_run": official,
                    "root": str(result.root) if result.root else None,
                    "reason": redactor.clean_str(result.reason),
                    "estimated_cost_usd": str(result.estimated_cost_usd),
                    "cost": cost_disp,
                }
            )
        )
        if result.status == RunStatus.SUCCESS:
            return 0
        if result.status == RunStatus.PARTIAL:
            return 3
        if result.status == RunStatus.CANCELLED:
            return 130
        return 4

    except Cancelled as exc:
        print(f"[CANCELLED] {exc}", file=sys.stderr)
        return 130
    except InputError as exc:
        print(f"[INPUT_ERROR] {exc}", file=sys.stderr)
        return 2
    except AgentError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 4
    except Exception as exc:
        print(f"[INTERNAL_ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 4

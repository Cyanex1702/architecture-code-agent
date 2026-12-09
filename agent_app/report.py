"""Host-owned manifest builder and RUN_REPORT.md generator."""

from __future__ import annotations

from pathlib import Path

from .config import REQUIRED_MODEL, format_terminal_status, sanitize_base_url_for_log
from .events import Redactor
from .llm import DEEPSEEK_BASE_URL
from .models import Json, RunStatus, utc_now_iso
from .workspace import EXCLUDED_SCAN_DIRS, Workspace


def _render_ascii_tree(paths: list[str]) -> str:
    if not paths:
        return "(empty)"
    tree: dict[str, dict] = {}
    for p in paths:
        node = tree
        for part in p.split("/"):
            node = node.setdefault(part, {})

    lines: list[str] = ["project/"]

    def walk(subtree: dict[str, dict], prefix: str) -> None:
        items = sorted(subtree.items(), key=lambda kv: (len(kv[1]) == 0, kv[0]))
        for idx, (name, children) in enumerate(items):
            last = idx == len(items) - 1
            connector = "`-- " if last else "|-- "
            suffix = "/" if children else ""
            lines.append(f"{prefix}{connector}{name}{suffix}")
            if children:
                walk(children, prefix + ("    " if last else "|   "))

    walk(tree, "")
    return "\n".join(lines)


def build_manifest(workspace: Workspace) -> Json:
    """Build deterministic manifest of generated files under project/."""
    snap = workspace.snapshot()
    file_paths = sorted(snap["files"].keys())
    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "manifest_hash": snap["manifest_hash"],
        "file_count": snap["file_count"],
        "total_bytes": snap["total_bytes"],
        "excluded_patterns": sorted([*EXCLUDED_SCAN_DIRS, ".agent", "*.pyc"]),
        "files": snap["files"],
        "tree": _render_ascii_tree(file_paths),
    }


def write_report(
    workspace: Workspace,
    status: RunStatus,
    reason: str,
    architecture: Json | None,
    plan: Json | None,
    verification: Json,
    budget: Json,
    *,
    settings_summary: Json | None = None,
    phase_timeline: list[Json] | None = None,
    redactor: Redactor | None = None,
    tool_rejections: list[Json] | None = None,
) -> Path:
    """Atomically write manifest.json, verification.json, and host-owned RUN_REPORT.md."""
    scrub = redactor or Redactor()
    manifest = build_manifest(workspace)
    workspace.write_meta("manifest.json", scrub.clean(manifest))
    workspace.write_meta("verification.json", scrub.clean(verification))

    prov = str((settings_summary or {}).get("provider") or budget.get("provider") or "deepseek")
    raw_url = str((settings_summary or {}).get("base_url") or DEEPSEEK_BASE_URL)
    clean_url = sanitize_base_url_for_log(raw_url)
    mdl = str((settings_summary or {}).get("model") or REQUIRED_MODEL)
    if settings_summary is not None and "official_submission_run" in settings_summary:
        official = bool(settings_summary["official_submission_run"])
    else:
        official = (
            prov == "deepseek"
            and mdl.strip() == REQUIRED_MODEL
            and clean_url.rstrip("/") == DEEPSEEK_BASE_URL
        )
    status_display = format_terminal_status(status.value, prov, mdl, official=official)

    tmode = str((settings_summary or {}).get("target_mode") or "desktop")
    lines: list[str] = [
        "# Architecture Code Agent Run Report",
        "",
        f"- **Run ID:** `{workspace.root.name}`",
        f"- **Terminal Status:** `{scrub.clean_str(status_display)}`",
        f"- **Reason:** {scrub.clean_str(reason)}",
        f"- **Generated At (UTC):** {utc_now_iso()}",
        f"- **Provider:** `{scrub.clean_str(prov)}`",
        f"- **Base URL:** `{scrub.clean_str(clean_url)}`",
        f"- **Model:** `{scrub.clean_str(mdl)}`",
        f"- **Target Mode:** `{scrub.clean_str(tmode)}`",
        f"- official_submission_run: {'true' if official else 'false'}",
    ]
    if settings_summary:
        lines.append(f"- **Settings (redacted):** `{scrub.clean(settings_summary)}`")

    lines.extend(["", "## Inputs"])
    if isinstance(architecture, dict) and architecture.get("sources"):
        for src in architecture["sources"]:
            lines.append(
                f"- `{src['id']}`: `{src['filename']}` "
                f"(lines={src['line_count']}, sha256=`{src['sha256']}`)"
            )
    else:
        lines.append("- Inputs did not complete preprocessing.")

    lines.extend(["", "## Phase Timeline"])
    if phase_timeline:
        for item in phase_timeline:
            lines.append(f"- `{item.get('phase')}` ({item.get('at')}): {item.get('detail')}")
    else:
        lines.append("- No phase transitions recorded.")

    lines.extend(["", "## Usage & Cost Estimate (Not an Invoice)"])
    if budget:
        lines.append(
            f"- Calls: {budget.get('calls_used', 0)}/{budget.get('max_calls', 0)} | "
            f"Tools: {budget.get('tools_used', 0)}/{budget.get('max_tools', 0)} | "
            f"Elapsed: {budget.get('elapsed_seconds', 0)}s/{budget.get('max_seconds', 0)}s"
        )
        lines.append(
            f"- Tokens: input={budget.get('input_tokens', 0)} "
            f"(cached={budget.get('cached_input_tokens', 0)}), "
            f"output={budget.get('output_tokens', 0)}, total={budget.get('total_tokens', 0)}"
        )
        rep_prov = str(
            (settings_summary or {}).get("provider") or budget.get("provider") or "deepseek"
        )
        if rep_prov == "ollama":
            lines.append("- Cost: $0 (local)")
        elif rep_prov != "deepseek":
            lines.append(
                "- Cost: unknown (non-DeepSeek provider; USD cap not enforced, "
                "bounded by token/call/time limits)"
            )
        else:
            pver = budget.get("price_version", "")
            lines.append(
                f"- Estimated Cost (USD, conservative peak rate `{pver}`): "
                f"${budget.get('estimated_cost_usd', '0')} / ${budget.get('max_cost_usd', '0')}"
            )
        cancelled_unknown = int(budget.get("cancelled_unknown_calls", 0) or 0)
        if cancelled_unknown > 0:
            noun = "call" if cancelled_unknown == 1 else "calls"
            lines.append(
                f"- Cancelled In-Flight Requests: cost of {cancelled_unknown} cancelled "
                f"{noun} unknown (request sent before cancellation)."
            )

    lines.extend(["", "## Generated Project Tree", "```text", manifest["tree"], "```"])

    lines.extend(["", "## Plan Coverage & Deviations"])
    plan_inner = plan.get("plan") if isinstance(plan, dict) else None
    if isinstance(plan_inner, dict):
        lines.append(
            f"- Project: `{plan_inner.get('project_name')}` | Stack: `{plan_inner.get('stack')}` "
            f"| Plan revision: {plan.get('revision')}"
        )
        for req in plan_inner.get("requirements", []):
            lines.append(
                f"- `{req['id']}` [{req['status']}]: paths={req['paths']} "
                f"tests={req['test_ids']} — {scrub.clean_str(req['rationale'])}"
            )
    else:
        lines.append("- No structured plan was finalized.")

    lines.extend(["", "## Verification Evidence"])
    cmds = verification.get("commands", []) if isinstance(verification, dict) else []
    if cmds:
        for c in cmds:
            lines.append(
                f"- `{c['evidence_id']}` `{c['recipe']}`: exit={c['exit_code']} "
                f"skipped={c['skipped']} timed_out={c['timed_out']} "
                f"hash=`{c['workspace_hash']}`"
            )
    else:
        lines.append("- No verification commands executed.")

    blockers = verification.get("blocking_reasons", []) if isinstance(verification, dict) else []
    if blockers:
        lines.extend(["", "## Remaining Blockers & Gaps"])
        for b in blockers:
            lines.append(f"- {scrub.clean_str(str(b))}")

    lines.extend(["", "## Last tool rejections"])
    if tool_rejections:
        for rej in tool_rejections[-8:]:
            raw_rej_msg = str(rej.get("message", "") or "")
            if not raw_rej_msg:
                for tail_key in ("stderr_tail", "stdout_tail"):
                    tval = rej.get(tail_key)
                    if isinstance(tval, str) and tval.strip():
                        non_empty = [ln.strip() for ln in tval.splitlines() if ln.strip()]
                        if non_empty:
                            raw_rej_msg = non_empty[-1]
                            break
            msg_clean = scrub.clean_str(raw_rej_msg)[:300]
            lines.append(
                f"- Turn {rej.get('turn', '?')} [{rej.get('phase', '')}] "
                f"`{rej.get('tool', '')}` -> `{rej.get('code', '')}`: {msg_clean}"
            )
    else:
        lines.append("- None.")

    lines.extend(
        [
            "",
            "## Limitations & Security Notes",
            "- Allow-listed command execution is NOT an OS sandbox; "
            "verify untrusted outputs in a disposable VM.",
            "- Local unit tests validate MVP functionality and do not certify "
            "production SLA, concurrency, or penetration resistance.",
            "",
        ]
    )

    report_path = workspace.root / "RUN_REPORT.md"
    content = "\n".join(lines)
    # Write RUN_REPORT.md atomically at workspace root
    import os
    import tempfile

    fd, tmp_name = tempfile.mkstemp(prefix=".RUN_REPORT.", suffix=".tmp", dir=str(workspace.root))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, report_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return report_path

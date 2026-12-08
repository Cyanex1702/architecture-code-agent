"""Integration tests for the Web Studio REST + SSE server and CLI subcommand."""

from __future__ import annotations

import json
import re
import threading
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from agent_app.cli import parse_args
from agent_app.models import (
    ApprovalRequest,
    Approve,
    Emit,
    Phase,
    RunEvent,
    RunRequest,
    RunResult,
    RunStatus,
    Usage,
    utc_now_iso,
)
from agent_app.web_server import StudioController, StudioHTTPServer
from agent_app.workspace import Workspace


@pytest.fixture()
def studio_env(tmp_path: Path, repo_root: Path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)

    approval_seen: list[bool] = []

    class _FakeEngine:
        def __init__(self, emit: Emit, approve: Approve) -> None:
            self._emit = emit
            self._approve = approve

        def run(self, req: RunRequest, key: str, cancel: threading.Event) -> RunResult:
            ws = Workspace.create(req.output_parent)
            ws.write_meta(
                "plan.json",
                {
                    "revision": 1,
                    "plan": {
                        "project_name": "demo-app",
                        "stack": "python",
                        "rationale": "Test plan",
                        "manifest_path": "requirements.txt",
                        "files": [
                            {
                                "path": "app.py",
                                "purpose": "Main module",
                                "requirement_ids": ["FR-1"],
                            }
                        ],
                        "requirements": [],
                        "decisions": [],
                        "todos": [
                            {
                                "id": "TODO-1",
                                "description": "Write app.py",
                                "depends_on": [],
                                "status": "done",
                                "evidence": ["app.py"],
                            }
                        ],
                        "verification_recipes": ["PY_TEST"],
                    },
                },
            )
            ws.atomic_write("app.py", "def hello() -> str:\n    return 'world'\n", create_only=True)
            (ws.root / "RUN_REPORT.md").write_text("# Run Report\nSUCCESS\n", encoding="utf-8")

            self._emit(
                RunEvent(
                    kind="tool_result",
                    phase=Phase.GENERATE,
                    message=f"Wrote app.py (secret={key})",
                    data={"calls_used": 2, "total_tokens": 350, "ok": True},
                    at=utc_now_iso(),
                )
            )

            if req.allow_execution:
                ok = self._approve(
                    ApprovalRequest(
                        recipe="PY_TEST",
                        argv=["python", "-m", "pytest"],
                        cwd=ws.project,
                        manifest_hash="a" * 64,
                        warning="Runs local Python tests.",
                    )
                )
                approval_seen.append(ok)

            if cancel.is_set():
                return RunResult(
                    status=RunStatus.CANCELLED,
                    root=ws.root,
                    reason="Cancelled by user.",
                    usage=Usage(100, 50, 0),
                    estimated_cost_usd=Decimal("0.0010"),
                )

            return RunResult(
                status=RunStatus.SUCCESS,
                root=ws.root,
                reason=f"Completed cleanly (key {key} must be scrubbed).",
                usage=Usage(200, 150, 0),
                estimated_cost_usd=Decimal("0.0025"),
            )

    ctrl = StudioController(
        repo_root=repo_root,
        config_base_dir=cfg_dir,
        engine_factory=lambda emit, approve: _FakeEngine(emit, approve),
        probe_fn=lambda _k, _m, _c: Usage(12, 4, 0),
    )
    server = StudioHTTPServer(("127.0.0.1", 0), ctrl)
    port = server.server_address[1]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15.0)
    try:
        yield client, server.csrf_token, approval_seen, tmp_path
    finally:
        client.close()
        ctrl.stop_run()
        server.shutdown()
        server.server_close()


def test_studio_cli_parse_args() -> None:
    ns = parse_args(["studio", "--host", "127.0.0.1", "--port", "9123", "--no-open"])
    assert ns.command == "studio"
    assert ns.host == "127.0.0.1"
    assert ns.port == 9123
    assert ns.no_open is True


def test_studio_spa_bootstrap_and_csrf_origin_guards(studio_env) -> None:
    client, token, _, _ = studio_env

    # 1. GET / injects aca-token meta tag into compiled SPA HTML
    r_html = client.get("/")
    assert r_html.status_code == 200
    assert 'name="aca-token"' in r_html.text
    m = re.search(r'name="aca-token"\s+content="([^"]+)"', r_html.text)
    assert m and m.group(1) == token

    # 2. Missing X-ACA-Token on API route -> 403
    r_no_tok = client.get("/api/state")
    assert r_no_tok.status_code == 403

    # 3. Evil Origin header -> 403 even with valid token
    r_evil_origin = client.get(
        "/api/state",
        headers={"X-ACA-Token": token, "Origin": "https://evil.example"},
    )
    assert r_evil_origin.status_code == 403

    # 4. Non-loopback Host header -> 403
    r_evil_host = client.get(
        "/api/bootstrap",
        headers={"Host": "evil.example:8765"},
    )
    assert r_evil_host.status_code == 403


def test_studio_state_settings_probe_upload_and_preprocess(studio_env, repo_root: Path) -> None:
    client, token, _, _ = studio_env
    hdr = {"X-ACA-Token": token}

    st = client.get("/api/state", headers=hdr).json()
    assert st["settings"]["provider"] == "deepseek"
    assert st["settings"]["model"] == "deepseek-v4-pro"
    assert st["official_submission_run"] is True
    assert any(ex["id"] == "space_fractions" for ex in st["examples"])

    # Settings validation rejects invalid values and saves valid ones
    r_bad = client.put(
        "/api/settings",
        headers=hdr,
        json={"settings": {"max_calls": -5}},
    )
    assert r_bad.status_code == 400

    r_ok = client.put(
        "/api/settings",
        headers=hdr,
        json={"settings": {"max_calls": 45}},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["state"]["settings"]["max_calls"] == 45

    # Probe connection
    r_probe = client.post(
        "/api/probe",
        headers=hdr,
        json={"api_key": "sk-test-probe-secret-9999"},
    )
    assert r_probe.status_code == 200
    assert r_probe.json()["input_tokens"] == 12

    # Offline architecture preview on Space Fractions
    sf_dir = repo_root / "examples" / "space_fractions"
    r_pre = client.post(
        "/api/preprocess",
        headers=hdr,
        json={
            "doc_path": str(sf_dir / "Architecture_Documentation.md"),
            "views_path": str(sf_dir / "Architecture_View.md"),
        },
    )
    assert r_pre.status_code == 200
    arch = r_pre.json()["architecture"]
    assert len(arch["requirements"]) == 4
    assert len(arch["diagrams"]) == 13
    assert len(arch["warnings"]) >= 1

    # Stage uploaded Markdown files
    r_up = client.post(
        "/api/upload-inputs",
        headers=hdr,
        json={
            "doc_name": "doc.md",
            "doc_text": "# Spec\nFR-1: Demo\n",
            "views_name": "views.md",
            "views_text": "```plantuml\n@startuml\nA -> B\n@enduml\n```\n",
        },
    )
    assert r_up.status_code == 200
    assert Path(r_up.json()["doc_path"]).is_file()


def test_studio_run_approval_sse_explorer_and_redaction(studio_env, repo_root: Path) -> None:
    client, token, approval_seen, tmp_path = studio_env
    hdr = {"X-ACA-Token": token}
    out_dir = tmp_path / "runs_out"
    tiny_dir = repo_root / "examples" / "tiny"
    fake_secret = "sk-studio-planted-secret-1234567890"

    r_start = client.post(
        "/api/run/start",
        headers=hdr,
        json={
            "doc_path": str(tiny_dir / "Architecture_Documentation.md"),
            "views_path": str(tiny_dir / "Architecture_View.md"),
            "output_parent": str(out_dir),
            "api_key": fake_secret,
            "allow_execution": True,
        },
    )
    assert r_start.status_code == 200

    # Wait for pending approval prompt and approve it via REST
    approved_id = None
    for _ in range(60):
        st = client.get("/api/state", headers=hdr).json()
        if st["pending_approval"] is not None:
            approved_id = st["pending_approval"]["id"]
            assert st["pending_approval"]["recipe"] == "PY_TEST"
            r_app = client.post(
                "/api/run/approval",
                headers=hdr,
                json={"id": approved_id, "approved": True},
            )
            assert r_app.status_code == 200
            break
        time.sleep(0.05)
    assert approved_id is not None

    # Wait for run completion
    final_state = None
    for _ in range(60):
        st = client.get("/api/state", headers=hdr).json()
        if st["run_state"] == "SUCCESS":
            final_state = st
            break
        time.sleep(0.05)
    assert final_state is not None
    assert approval_seen == [True]
    assert fake_secret not in json.dumps(final_state)

    run_id = final_state["active_run_id"]
    assert run_id is not None

    # Verify SSE snapshot carries redacted buffered events
    with client.stream("GET", f"/api/events?token={token}") as sse:
        assert sse.status_code == 200
        lines: list[str] = []
        for line in sse.iter_lines():
            lines.append(line)
            if line == "" and len(lines) >= 3:
                break
        joined = "\n".join(lines)
        assert "event: snapshot" in joined
        assert fake_secret not in joined

    # Verify run summary & file explorer + path traversal rejection
    r_sum = client.get(
        f"/api/runs/{run_id}/summary",
        params={"output_parent": str(out_dir)},
        headers=hdr,
    )
    assert r_sum.status_code == 200
    sum_json = r_sum.json()
    assert sum_json["plan"]["plan"]["project_name"] == "demo-app"
    assert any(f["path"] == "app.py" for f in sum_json["files"])
    assert "SUCCESS" in sum_json["report_markdown"]

    r_file = client.get(
        f"/api/runs/{run_id}/file",
        params={"output_parent": str(out_dir), "path": "app.py"},
        headers=hdr,
    )
    assert r_file.status_code == 200
    assert "def hello()" in r_file.json()["content"]

    r_escape = client.get(
        f"/api/runs/{run_id}/file",
        params={"output_parent": str(out_dir), "path": "../.agent/plan.json"},
        headers=hdr,
    )
    assert r_escape.status_code == 403

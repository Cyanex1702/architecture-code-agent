"""Cross-platform tests for provider presets, URL validation, keyless Ollama, and reports."""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APIStatusError

from agent_app.budget import Budget
from agent_app.cli import main as cli_main
from agent_app.config import (
    DEEPSEEK_BASE_URL,
    REQUIRED_MODEL,
    is_official_submission_run,
    load_key,
    load_settings,
    preset_base_url,
    resolve_key,
    save_key,
    save_settings,
    validate_base_url,
    validate_settings,
)
from agent_app.errors import InputError, ProviderError
from agent_app.llm import DeepSeekClient, _parse_response
from agent_app.models import OLLAMA_BASE_URL, OPENROUTER_BASE_URL, Settings
from tests.test_plan import _valid_plan_for_tiny


def test_default_config_and_provider_presets(tmp_path: Path) -> None:
    default_cfg = load_settings(base_dir=tmp_path)
    assert default_cfg.provider == "deepseek"
    assert default_cfg.base_url == "https://api.deepseek.com"
    assert default_cfg.model == REQUIRED_MODEL
    assert is_official_submission_run(default_cfg) is True
    assert is_official_submission_run(Settings(loop_cap_scale=3.0)) is False

    assert preset_base_url("deepseek") == DEEPSEEK_BASE_URL
    assert preset_base_url("ollama") == OLLAMA_BASE_URL
    assert preset_base_url("openrouter") == OPENROUTER_BASE_URL
    assert preset_base_url("custom") == ""

    # Persisting a non-DeepSeek provider remembers it on reload, while fresh dir stays DeepSeek
    ollama_cfg = Settings(provider="ollama", model="qwen2.5-coder:7b")
    assert ollama_cfg.base_url == "http://localhost:11434/v1"
    assert is_official_submission_run(ollama_cfg) is False
    save_settings(ollama_cfg, base_dir=tmp_path)
    reloaded = load_settings(base_dir=tmp_path)
    assert reloaded.provider == "ollama"
    assert reloaded.model == "qwen2.5-coder:7b"
    assert load_settings(base_dir=tmp_path / "fresh").provider == "deepseek"


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://api.deepseek.com",
        "https://openrouter.ai/api/v1",
        "http://localhost:11434/v1",
        "http://127.0.0.1:8080/v1",
        "http://[::1]:11434/v1",
    ],
)
def test_base_url_validation_accepts_valid_urls(valid_url: str) -> None:
    assert validate_base_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://files.example.com/v1",
        "file:///etc/passwd",
        "http://api.deepseek.com",
        "http://openrouter.ai/api/v1",
        "http://192.168.1.50:11434/v1",
        "https://user:secret@example.com/v1",
        "http://[::1]@evil.com",
        "http://localhost:99999",
    ],
)
def test_base_url_validation_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(InputError) as exc:
        validate_base_url(bad_url)
    assert exc.value.code == "SETTINGS_INVALID"


def test_deepseek_provider_rejects_non_official_base_url(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(InputError) as exc:
        validate_settings(Settings(provider="deepseek", base_url="http://127.0.0.1:8080/v1"))
    assert exc.value.code == "SETTINGS_INVALID"
    assert "official base URL" in exc.value.message

    # Tampered config.json with provider=deepseek and non-official base_url resets safely to default
    (tmp_path / "config.json").write_text(
        json.dumps({"provider": "deepseek", "base_url": "http://127.0.0.1:8080/v1"}),
        encoding="utf-8",
    )
    loaded = load_settings(base_dir=tmp_path)
    assert loaded.provider == "deepseek"
    assert loaded.base_url == DEEPSEEK_BASE_URL

    # CLI refuses --provider deepseek --base-url <other> and AGENT_BASE_URL <other>
    doc_p, view_p = tiny_fixture_paths
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-never-leak-123456")
    rc1 = cli_main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path / "r1"),
            "--accept-remote-processing",
            "--provider",
            "deepseek",
            "--base-url",
            "http://127.0.0.1:8080/v1",
        ]
    )
    assert rc1 == 2

    monkeypatch.setenv("AGENT_BASE_URL", "http://127.0.0.1:8080/v1")
    rc2 = cli_main(
        [
            "run",
            "--doc",
            str(doc_p),
            "--views",
            str(view_p),
            "--out",
            str(tmp_path / "r2"),
            "--accept-remote-processing",
        ]
    )
    assert rc2 == 2


@pytest.mark.parametrize("provider", ["ollama", "openrouter", "custom"])
def test_non_deepseek_empty_model_is_rejected(provider: str) -> None:
    burl = "https://example.com/v1" if provider == "custom" else preset_base_url(provider)
    s = Settings(provider=provider, base_url=burl)
    assert s.model == ""
    with pytest.raises(InputError) as exc:
        validate_settings(s)
    assert exc.value.code == "SETTINGS_INVALID"
    assert "Model ID is required" in exc.value.message


def test_key_requirements_and_per_provider_dpapi_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("AGENT_API_KEY", raising=False)

    # Ollama works without any key; others refuse to start without one
    assert resolve_key(None, provider="ollama", base_dir=tmp_path) == "ollama"
    for prov in ("deepseek", "openrouter", "custom"):
        with pytest.raises(InputError) as exc:
            resolve_key(None, provider=prov, base_dir=tmp_path)
        assert exc.value.code == "AUTH_MISSING"

    # Per-provider DPAPI storage isolates keys cleanly
    fake_enc = lambda b: b"ENC:" + b[::-1]  # noqa: E731
    fake_dec = lambda b: b[4:][::-1]  # noqa: E731
    save_key("sk-ds-1111111111", provider="deepseek", base_dir=tmp_path, protect_fn=fake_enc)
    save_key("sk-or-2222222222", provider="openrouter", base_dir=tmp_path, protect_fn=fake_enc)

    assert (
        load_key(provider="deepseek", base_dir=tmp_path, unprotect_fn=fake_dec)
        == "sk-ds-1111111111"
    )
    assert (
        load_key(provider="openrouter", base_dir=tmp_path, unprotect_fn=fake_dec)
        == "sk-or-2222222222"
    )
    assert load_key(provider="custom", base_dir=tmp_path, unprotect_fn=fake_dec) is None

    # Official submission report header check (provider=deepseek, official URL, deepseek-v4-pro)
    from agent_app.models import RunStatus
    from agent_app.report import write_report
    from agent_app.workspace import Workspace

    ws_off = Workspace.create(tmp_path / "official_rep")
    rep_off = write_report(
        ws_off,
        RunStatus.SUCCESS,
        "All tests passed.",
        None,
        None,
        {"commands": [], "blocking_reasons": []},
        {
            "calls_used": 2,
            "max_calls": 60,
            "estimated_cost_usd": "0.001200",
            "max_cost_usd": "3.00",
        },
        settings_summary={
            "provider": "deepseek",
            "base_url": DEEPSEEK_BASE_URL,
            "model": REQUIRED_MODEL,
            "official_submission_run": True,
        },
    ).read_text(encoding="utf-8")
    assert "- **Terminal Status:** `SUCCESS`" in rep_off
    assert "- **Provider:** `deepseek`" in rep_off
    assert f"- **Base URL:** `{DEEPSEEK_BASE_URL}`" in rep_off
    assert f"- **Model:** `{REQUIRED_MODEL}`" in rep_off
    assert "- official_submission_run: true" in rep_off


def test_fail_fast_ollama_unreachable_tool_calling_400_and_model_404() -> None:
    # 1. Ollama connection refused -> fail fast (1 attempt, no retries) with exact message
    ollama_attempts = 0

    class UnreachableOllama:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            nonlocal ollama_attempts
            ollama_attempts += 1
            raise APIConnectionError(request=httpx.Request("POST", OLLAMA_BASE_URL))

    s_ollama = Settings(provider="ollama", model="qwen2.5-coder:7b")
    b_ollama = Budget(s_ollama)
    c_ollama = DeepSeekClient(
        "ollama", s_ollama, b_ollama, lambda _e: None, client_factory=UnreachableOllama
    )
    with pytest.raises(ProviderError) as exc_ollama:
        c_ollama.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert ollama_attempts == 1
    assert exc_ollama.value.message == (
        "Could not reach Ollama at http://localhost:11434/v1. "
        "Start Ollama and pull the model first."
    )

    # 2. Model does not support tool calling (HTTP 400 mentioning tools/functions) -> fail fast
    tool_attempts = 0

    class NoToolsClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            nonlocal tool_attempts
            tool_attempts += 1
            req = httpx.Request("POST", OPENROUTER_BASE_URL)
            resp = httpx.Response(400, request=req)
            raise APIStatusError(
                "No endpoints found that support tool use / functions", response=resp, body=None
            )

    s_or = Settings(provider="openrouter", model="some/non-tool-model")
    c_or = DeepSeekClient(
        "sk-or-test-key-12345678", s_or, Budget(s_or), lambda _e: None, client_factory=NoToolsClient
    )
    with pytest.raises(ProviderError) as exc_tools:
        c_or.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert tool_attempts == 1
    assert exc_tools.value.message == (
        "This model does not support tool calling. "
        "Pick a model that does (for example a Qwen 2.5 Coder or Llama 3.1 model)."
    )

    # 3. 404 mentions both model name and provider clearly without retrying
    not_found_attempts = 0

    class NotFoundClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            nonlocal not_found_attempts
            not_found_attempts += 1
            req = httpx.Request("POST", OLLAMA_BASE_URL)
            resp = httpx.Response(404, request=req)
            raise APIStatusError("model not found", response=resp, body=None)

    s_404 = Settings(provider="ollama", model="missing-coder:9b")
    c_404 = DeepSeekClient(
        "ollama", s_404, Budget(s_404), lambda _e: None, client_factory=NotFoundClient
    )
    with pytest.raises(ProviderError) as exc_404:
        c_404.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert not_found_attempts == 1
    assert "missing-coder:9b" in exc_404.value.message
    assert "ollama" in exc_404.value.message


def test_deepseek_400_tool_keywords_keep_protocol_error_and_provider_timeouts_and_labels() -> None:
    from openai import APITimeoutError

    from agent_app.llm import _build_openai_client

    # 1. DeepSeek HTTP 400 mentioning 'tool' or 'function' stays PROVIDER_PROTOCOL
    for err_msg in (
        "Invalid 'messages[3]': tool_call_id 'abc' not found",
        "Duplicate function name in tools",
    ):

        class Ds400Client:
            def __init__(self, _k: str, m: str = err_msg) -> None:
                self._m = m
                self.chat = SimpleNamespace(completions=self)

            def create(self, **_kw):
                req = httpx.Request("POST", DEEPSEEK_BASE_URL)
                resp = httpx.Response(400, request=req)
                raise APIStatusError(self._m, response=resp, body=None)

        s_ds = Settings()
        c_ds = DeepSeekClient(
            "sk-ds-test-12345678", s_ds, Budget(s_ds), lambda _e: None, client_factory=Ds400Client
        )
        with pytest.raises(ProviderError) as exc_ds:
            c_ds.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
        assert exc_ds.value.code == "PROVIDER_PROTOCOL"
        assert "Pick a model" not in exc_ds.value.message

    # 2. Real Ollama message "... does not support tools" triggers friendly message once
    ol_attempts = 0

    class OlNoToolsClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            nonlocal ol_attempts
            ol_attempts += 1
            req = httpx.Request("POST", OLLAMA_BASE_URL)
            resp = httpx.Response(400, request=req)
            raise APIStatusError(
                "registry.ollama.ai/library/smollm:135m does not support tools",
                response=resp,
                body=None,
            )

    s_ol = Settings(provider="ollama", model="smollm:135m")
    c_ol = DeepSeekClient(
        "ollama", s_ol, Budget(s_ol), lambda _e: None, client_factory=OlNoToolsClient
    )
    with pytest.raises(ProviderError) as exc_ol:
        c_ol.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert ol_attempts == 1
    assert "does not support tool calling" in exc_ol.value.message

    # 3. Timeout/connection/retry messages name the active provider cleanly
    class TimeoutRetryClient:
        def __init__(self, _k: str) -> None:
            self.calls = 0
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            self.calls += 1
            if self.calls == 1:
                raise APITimeoutError(request=httpx.Request("POST", OLLAMA_BASE_URL))
            raise APITimeoutError(request=httpx.Request("POST", OLLAMA_BASE_URL))

    events_ol: list = []
    s_ol_t = Settings(provider="ollama", model="qwen2.5:3b")
    c_ol_t = DeepSeekClient(
        "ollama",
        s_ol_t,
        Budget(s_ol_t),
        events_ol.append,
        client_factory=TimeoutRetryClient,
        rng=lambda: 0.0,
    )
    with pytest.raises(ProviderError) as exc_to:
        c_ol_t.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert "Ollama request timed out." in exc_to.value.message
    assert any("Retrying Ollama request" in e.message for e in events_ol)

    class ConnCustomClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            raise APIConnectionError(request=httpx.Request("POST", "https://example.com/v1"))

    s_cu = Settings(provider="custom", base_url="https://example.com/v1", model="m1")
    c_cu = DeepSeekClient(
        "sk-custom-123",
        s_cu,
        Budget(s_cu),
        lambda _e: None,
        client_factory=ConnCustomClient,
        rng=lambda: 0.0,
    )
    # Speed up retry backoff in test
    c_cu._sleep_backoff = lambda *_a: None  # type: ignore[method-assign]
    with pytest.raises(ProviderError) as exc_cu:
        c_cu.complete([{"role": "user", "content": "hi"}], [], 512, threading.Event())
    assert "Custom server network connection failed." in exc_cu.value.message

    # 4. Read timeout is 600s for Ollama/Custom and 60s for DeepSeek
    ds_sdk = _build_openai_client("sk-1", DEEPSEEK_BASE_URL, provider="deepseek")
    ol_sdk = _build_openai_client("ollama", OLLAMA_BASE_URL, provider="ollama")
    cu_sdk = _build_openai_client("sk-2", "https://example.com/v1", provider="custom")
    try:
        assert ds_sdk.timeout.read == 60.0
        assert ol_sdk.timeout.read == 600.0
        assert cu_sdk.timeout.read == 600.0
    finally:
        ds_sdk.close()
        ol_sdk.close()
        cu_sdk.close()


def test_cli_simulated_server_via_base_url_records_report_headers_and_redacts_keys(
    tmp_path: Path,
    tiny_fixture_paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc_p, view_p = tiny_fixture_paths
    plan_payload = copy.deepcopy(_valid_plan_for_tiny())
    plan_payload["stack"] = "other"
    plan_payload["verification_recipes"] = []

    def _scripted_turns() -> list[list[dict]]:
        return [
            [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {
                        "name": "submit_plan",
                        "arguments": json.dumps({"expected_revision": 0, "plan": plan_payload}),
                    },
                }
            ],
            [
                {
                    "id": "t2",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "PLAN", "summary": "Plan ready", "blockers": []}
                        ),
                    },
                }
            ],
            [
                {
                    "id": f"w{idx}",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({"path": p, "content": c, "expected_sha256": None}),
                    },
                }
                for idx, (p, c) in enumerate(
                    [
                        ("README.md", "# Demo\nRun: app.py\nTest: pytest\n"),
                        ("Dockerfile", "FROM python:3.11-slim\n"),
                        ("requirements.txt", "pytest==9.2.0\n"),
                        ("app.py", "def add(a, b):\n    return a + b\n"),
                        (
                            "tests/test_app.py",
                            "from app import add\ndef test_add():\n    assert add(1, 2) == 3\n",
                        ),
                        ("docs/traceability.csv", "ID,Files\nFR-1,app.py\nASR-1,app.py\n"),
                        ("docs/architecture-decisions.md", "# Decisions\nUse SQLite.\n"),
                    ],
                    start=1,
                )
            ],
            [
                {
                    "id": "u1",
                    "type": "function",
                    "function": {
                        "name": "update_todo",
                        "arguments": json.dumps(
                            {
                                "todo_id": "TODO-1",
                                "status": "done",
                                "evidence": ["app.py"],
                                "expected_revision": 1,
                            }
                        ),
                    },
                },
                {
                    "id": "u2",
                    "type": "function",
                    "function": {
                        "name": "update_todo",
                        "arguments": json.dumps(
                            {
                                "todo_id": "TODO-2",
                                "status": "done",
                                "evidence": ["tests/test_app.py"],
                                "expected_revision": 2,
                            }
                        ),
                    },
                },
            ],
            [
                {
                    "id": "g_fin",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "GENERATE", "summary": "Generated", "blockers": []}
                        ),
                    },
                }
            ],
            [
                {
                    "id": "v_fin",
                    "type": "function",
                    "function": {
                        "name": "finish_phase",
                        "arguments": json.dumps(
                            {"phase": "VERIFY", "summary": "Checked", "blockers": ["Stack other"]}
                        ),
                    },
                }
            ],
        ]

    queue = _scripted_turns()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(n)
            tc = queue.pop(0)
            payload = json.dumps(
                {
                    "id": "cmpl-sim",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": None, "tool_calls": tc},
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 25},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 1. Keyless Ollama run via --provider ollama --base-url
        monkeypatch.delenv("AGENT_API_KEY", raising=False)
        out_ollama = tmp_path / "out_ollama"
        rc = cli_main(
            [
                "run",
                "--doc",
                str(doc_p),
                "--views",
                str(view_p),
                "--out",
                str(out_ollama),
                "--accept-remote-processing",
                "--provider",
                "ollama",
                "--base-url",
                f"http://127.0.0.1:{port}/v1",
                "--model",
                "qwen2.5-coder",
            ]
        )
        assert rc == 3  # PARTIAL due to stack='other'
        out_data = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert out_data["official_submission_run"] is False
        assert out_data["status_display"] == "PARTIAL (testing mode: ollama / qwen2.5-coder)"
        assert out_data["cost"] == "cost: $0 (local)"
        run_root = Path(out_data["root"])
        rep_txt = (run_root / "RUN_REPORT.md").read_text(encoding="utf-8")
        assert "- **Provider:** `ollama`" in rep_txt
        assert f"http://127.0.0.1:{port}/v1" in rep_txt
        assert "- **Model:** `qwen2.5-coder`" in rep_txt
        assert "- official_submission_run: false" in rep_txt
        assert "PARTIAL (testing mode: ollama / qwen2.5-coder)" in rep_txt
        assert "- Cost: $0 (local)" in rep_txt
        assert "Cost: cost:" not in rep_txt
        assert "total=630" in rep_txt  # 6 turns * (80 + 25) tokens recorded

        # 2. Custom provider with secret API key -> unknown cost + zero secret leakage
        queue.extend(_scripted_turns())
        custom_secret = "sk-custom-provider-secret-9876543210"
        monkeypatch.setenv("AGENT_API_KEY", custom_secret)
        out_custom = tmp_path / "out_custom"
        rc2 = cli_main(
            [
                "run",
                "--doc",
                str(doc_p),
                "--views",
                str(view_p),
                "--out",
                str(out_custom),
                "--accept-remote-processing",
                "--provider",
                "custom",
                "--base-url",
                f"http://127.0.0.1:{port}/v1",
                "--model",
                "llama-3.1-70b",
            ]
        )
        assert rc2 == 3
        captured2 = capsys.readouterr()
        assert custom_secret not in captured2.out
        assert custom_secret not in captured2.err
        out_data2 = json.loads(captured2.out.strip().splitlines()[-1])
        assert out_data2["cost"] == "cost: unknown (non-DeepSeek provider)"
        run_root2 = Path(out_data2["root"])
        rep_txt2 = (run_root2 / "RUN_REPORT.md").read_text(encoding="utf-8")
        events_txt2 = (run_root2 / ".agent" / "events.jsonl").read_text(encoding="utf-8")
        assert custom_secret not in rep_txt2
        assert custom_secret not in events_txt2
        assert "- Cost: unknown (non-DeepSeek provider" in rep_txt2
        assert "USD cap not enforced" in rep_txt2
        assert "Cost: cost:" not in rep_txt2
        assert "- official_submission_run: false" in rep_txt2
    finally:
        srv.shutdown()
        srv.server_close()


def _make_text_choice_response(content: str) -> SimpleNamespace:
    msg = SimpleNamespace(content=content, tool_calls=None)
    choice = SimpleNamespace(finish_reason="stop", message=msg)
    return SimpleNamespace(
        choices=[choice],
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, prompt_tokens_details=None),
    )


def test_ollama_extracts_text_embedded_tool_calls() -> None:
    allowed = {"read_architecture", "finish_phase"}
    payloads = [
        '{"name": "read_architecture", "arguments": {"section": "requirements"}}',
        (
            "<tool_call>\n"
            '{"name": "read_architecture", "arguments": {"section": "views"}}\n'
            "</tool_call>"
        ),
        '```json\n{"name": "read_architecture", "arguments": {"offset": 0, "limit": 5}}\n```',
    ]
    seen_ids: set[str] = set()
    for text in payloads:
        turn = _parse_response(
            _make_text_choice_response(text),
            provider="ollama",
            allowed_tools=allowed,
        )
        assert len(turn.calls) == 1
        assert turn.calls[0].name == "read_architecture"
        assert turn.content is None
        assert turn.calls[0].id
        assert turn.calls[0].id not in seen_ids
        seen_ids.add(turn.calls[0].id)


def test_text_tool_call_fallback_ignores_unknown_tools_and_skips_deepseek() -> None:
    allowed = {"read_architecture"}
    unknown_resp = _make_text_choice_response(
        '{"name": "rm_rf_everything", "arguments": {"path": "/"}}'
    )
    turn_unknown = _parse_response(unknown_resp, provider="ollama", allowed_tools=allowed)
    assert turn_unknown.calls == []
    assert "rm_rf_everything" in (turn_unknown.content or "")

    valid_json_resp = _make_text_choice_response(
        '{"name": "read_architecture", "arguments": {"section": "requirements"}}'
    )
    turn_deepseek = _parse_response(valid_json_resp, provider="deepseek", allowed_tools=allowed)
    assert turn_deepseek.calls == []
    assert turn_deepseek.content is not None


def test_local_provider_argument_coercion_and_deepseek_strictness(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    from agent_app.models import Phase, ToolCall
    from agent_app.plan import PlanStore
    from agent_app.preprocess import preprocess
    from agent_app.registry import ToolRegistry
    from agent_app.workspace import Workspace

    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)

    def _sloppy_submit_args() -> dict:
        plan = copy.deepcopy(_valid_plan_for_tiny())
        plan["stack"] = "Python"
        plan["extra_plan_note"] = "ignored"
        del plan["files"][0]["requirement_ids"]
        plan["files"][0]["lang"] = "markdown"
        plan["requirements"][0]["status"] = "implemented"
        plan["requirements"][1] = {
            "id": "ASR-1",
            "status": "deferred",
            "rationale": "Deferred for MVP with >=10 chars explanation.",
        }
        del plan["decisions"][0]["alternative"]
        del plan["todos"][0]["depends_on"]
        plan["todos"][0]["status"] = "DONE"
        plan["todos"][0]["evidence"] = ["bogus.py"]
        return {"expected_revision": "0", "plan": json.dumps(plan)}

    # 1. Works for ollama & custom, recording 'coerced' notes
    for prov in ("ollama", "custom"):
        ws = Workspace.create(tmp_path / f"ws_{prov}")
        reg = ToolRegistry(
            workspace=ws,
            architecture=arch,
            sources={"documentation": doc_text, "views": view_text},
            plan=PlanStore(ws, arch),
            runner=None,
            budget=None,
            cancel=threading.Event(),
            record_command=lambda _r: None,
            provider=prov,
        )
        res = reg.dispatch(
            ToolCall("c1", "submit_plan", json.dumps(_sloppy_submit_args())),
            Phase.PLAN,
        )
        assert res.ok, res.data
        assert res.code == "OK"
        coerced = res.data.get("coerced", [])
        assert any("plan: parsed from string" in n for n in coerced)
        assert any("stack" in n for n in coerced)
        assert any("todos[0]" in n for n in coerced)

    # 2. Exact same input fails with INVALID_ARGS on deepseek
    ws_ds = Workspace.create(tmp_path / "ws_deepseek")
    reg_ds = ToolRegistry(
        workspace=ws_ds,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_ds, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="deepseek",
    )
    res_ds = reg_ds.dispatch(
        ToolCall("c2", "submit_plan", json.dumps(_sloppy_submit_args())),
        Phase.PLAN,
    )
    assert not res_ds.ok
    assert res_ds.code == "INVALID_ARGS"

    # 3. Security & host invariants stay enforced on ollama after coercion
    ws_sec = Workspace.create(tmp_path / "ws_sec")
    reg_sec = ToolRegistry(
        workspace=ws_sec,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_sec, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="ollama",
    )
    bad_path_plan = copy.deepcopy(_valid_plan_for_tiny())
    bad_path_plan["files"][0]["path"] = "../escape.md"
    res_path = reg_sec.dispatch(
        ToolCall("c3", "submit_plan", json.dumps({"plan": bad_path_plan})),
        Phase.PLAN,
    )
    assert res_path.code == "PLAN_INVALID"
    assert "../escape.md" in res_path.data["message"]

    missing_req_plan = copy.deepcopy(_valid_plan_for_tiny())
    missing_req_plan["requirements"] = [missing_req_plan["requirements"][0]]
    res_req = reg_sec.dispatch(
        ToolCall("c4", "submit_plan", json.dumps({"plan": missing_req_plan})),
        Phase.PLAN,
    )
    assert res_req.code == "PLAN_INVALID"


def test_text_tool_call_formats_bare_plan_and_prose_guard() -> None:
    allowed = {"read_architecture", "submit_plan", "write_file"}
    plan_body = _valid_plan_for_tiny()

    cases = [
        (
            "llama_parameters",
            json.dumps({"name": "read_architecture", "parameters": {"section": "requirements"}}),
            "read_architecture",
        ),
        (
            "openai_function_wrapper",
            json.dumps(
                {
                    "type": "function",
                    "function": {
                        "name": "read_architecture",
                        "arguments": json.dumps({"section": "views"}),
                    },
                }
            ),
            "read_architecture",
        ),
        (
            "tool_calls_wrapper",
            json.dumps(
                {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "read_architecture",
                                "parameters": {"section": "components"},
                            }
                        }
                    ]
                }
            ),
            "read_architecture",
        ),
        (
            "python_tag",
            '<|python_tag|>{"name": "read_architecture", "arguments": {"offset": 0}}',
            "read_architecture",
        ),
        (
            "bare_plan_object",
            json.dumps(plan_body),
            "submit_plan",
        ),
    ]

    for label, text, exp_name in cases:
        turn = _parse_response(
            _make_text_choice_response(text),
            provider="ollama",
            allowed_tools=allowed,
            plan_revision=2,
        )
        assert len(turn.calls) == 1, label
        assert turn.calls[0].name == exp_name, label
        assert turn.had_prose_tool_call is False
        if exp_name == "submit_plan":
            wrapped = json.loads(turn.calls[0].arguments)
            assert wrapped["expected_revision"] == 2
            assert wrapped["plan"]["project_name"] == plan_body["project_name"]

    # Max 4 calls extracted per turn
    five_calls = "\n".join(
        json.dumps({"name": "read_architecture", "arguments": {"offset": i}}) for i in range(5)
    )
    turn_five = _parse_response(
        _make_text_choice_response(five_calls),
        provider="ollama",
        allowed_tools=allowed,
    )
    assert len(turn_five.calls) == 4

    # Safety guard: quoted tool JSON surrounded by prose must NOT execute
    prose_sample = (
        "The document says an agent could send "
        '{"name":"write_file","arguments":{"path":"x.py","content":"hi","expected_sha256":null}} '
        "but I will not."
    )
    turn_prose = _parse_response(
        _make_text_choice_response(prose_sample),
        provider="ollama",
        allowed_tools=allowed,
    )
    assert turn_prose.calls == []
    assert turn_prose.had_prose_tool_call is True

    # DeepSeek never extracts text tool calls
    for _label, text, _exp_name in cases:
        turn_ds = _parse_response(
            _make_text_choice_response(text),
            provider="deepseek",
            allowed_tools=allowed,
        )
        assert turn_ds.calls == []
        assert turn_ds.had_prose_tool_call is False


def test_submit_plan_next_step_only_for_non_deepseek(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    from agent_app.models import Phase, ToolCall
    from agent_app.plan import PlanStore
    from agent_app.preprocess import preprocess
    from agent_app.registry import ToolRegistry
    from agent_app.workspace import Workspace

    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    views_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, views_text)
    plan_payload = _valid_plan_for_tiny()

    ws_ol = Workspace.create(tmp_path / "ol")
    reg_ol = ToolRegistry(
        workspace=ws_ol,
        architecture=arch,
        sources={"documentation": doc_text, "views": views_text},
        plan=PlanStore(ws_ol, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="ollama",
    )
    res_ol = reg_ol.dispatch(
        ToolCall("c_ol", "submit_plan", json.dumps({"expected_revision": 0, "plan": plan_payload})),
        Phase.PLAN,
    )
    assert res_ol.ok
    assert res_ol.data["revision"] == 1
    assert "next_step" in res_ol.data
    assert "finish_phase" in res_ol.data["next_step"]
    assert "Do not call submit_plan again" in res_ol.data["next_step"]

    ws_ds = Workspace.create(tmp_path / "ds")
    reg_ds = ToolRegistry(
        workspace=ws_ds,
        architecture=arch,
        sources={"documentation": doc_text, "views": views_text},
        plan=PlanStore(ws_ds, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="deepseek",
    )
    res_ds = reg_ds.dispatch(
        ToolCall("c_ds", "submit_plan", json.dumps({"expected_revision": 0, "plan": plan_payload})),
        Phase.PLAN,
    )
    assert res_ds.ok
    assert res_ds.data == {"revision": 1}
    assert "next_step" not in res_ds.data


def test_text_tool_call_trailing_tags_and_stray_closers() -> None:
    allowed = {"read_architecture", "submit_plan", "write_file"}
    base_call = json.dumps({"name": "read_architecture", "arguments": {"section": "views"}})
    plan_call = (
        '{"name":"submit_plan","arguments":'
        + json.dumps({"expected_revision": 0, "plan": _valid_plan_for_tiny()})
        + "}"
    )

    accepted_cases = [
        ("trailing_tool_response_tag", base_call + "\n</tool_response>", "read_architecture"),
        ("trailing_im_end_tag", base_call + "<|im_end|>", "read_architecture"),
        ("trailing_tool_result_tag", base_call + "\n</tool_result>", "read_architecture"),
        ("one_stray_brace", base_call + "}", "read_architecture"),
        ("three_stray_closers", base_call + "})]", "read_architecture"),
        ("run2_extra_brace_plan", plan_call + "}", "submit_plan"),
    ]
    for label, text, exp_name in accepted_cases:
        turn = _parse_response(
            _make_text_choice_response(text),
            provider="ollama",
            allowed_tools=allowed,
        )
        assert len(turn.calls) == 1, label
        assert turn.calls[0].name == exp_name, label
        assert turn.had_prose_tool_call is False

        # DeepSeek still extracts nothing
        turn_ds = _parse_response(
            _make_text_choice_response(text),
            provider="deepseek",
            allowed_tools=allowed,
        )
        assert turn_ds.calls == [], label
        assert turn_ds.had_prose_tool_call is False

    # Four stray closing chars -> refused as prose
    turn_four = _parse_response(
        _make_text_choice_response(base_call + "}}}}"),
        provider="ollama",
        allowed_tools=allowed,
    )
    assert turn_four.calls == []
    assert turn_four.had_prose_tool_call is True
    assert turn_four.prose_trailing_snippet == "}}}}"

    # Real words after JSON -> refused as prose with snippet
    turn_words = _parse_response(
        _make_text_choice_response(base_call + " That is my plan."),
        provider="ollama",
        allowed_tools=allowed,
    )
    assert turn_words.calls == []
    assert turn_words.had_prose_tool_call is True
    assert turn_words.prose_trailing_snippet == "That is my plan."


def test_write_file_string_null_sha_coerced_for_ollama_rejected_for_deepseek(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    from agent_app.models import Phase, ToolCall
    from agent_app.plan import PlanStore
    from agent_app.preprocess import preprocess
    from agent_app.registry import ToolRegistry
    from agent_app.workspace import Workspace

    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)

    ws_ol = Workspace.create(tmp_path / "ol_null")
    reg_ol = ToolRegistry(
        workspace=ws_ol,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_ol, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="ollama",
    )
    res_ol = reg_ol.dispatch(
        ToolCall(
            "wn1",
            "write_file",
            json.dumps({"path": "app.py", "content": "x = 1\n", "expected_sha256": "null"}),
        ),
        Phase.GENERATE,
    )
    assert res_ol.ok, res_ol.data
    assert any("expected_sha256" in n for n in res_ol.data.get("coerced", []))

    ws_ds = Workspace.create(tmp_path / "ds_null")
    reg_ds = ToolRegistry(
        workspace=ws_ds,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_ds, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="deepseek",
    )
    res_ds = reg_ds.dispatch(
        ToolCall(
            "wn2",
            "write_file",
            json.dumps({"path": "app.py", "content": "x = 1\n", "expected_sha256": "null"}),
        ),
        Phase.GENERATE,
    )
    assert not res_ds.ok
    assert res_ds.code == "INVALID_ARGS"


def test_read_architecture_defaults_coerced_for_ollama_rejected_for_deepseek(
    tmp_path: Path, tiny_fixture_paths: tuple[Path, Path]
) -> None:
    from agent_app.models import Phase, ToolCall
    from agent_app.plan import PlanStore
    from agent_app.preprocess import preprocess
    from agent_app.registry import ToolRegistry
    from agent_app.workspace import Workspace

    doc_p, view_p = tiny_fixture_paths
    doc_text = doc_p.read_text(encoding="utf-8")
    view_text = view_p.read_text(encoding="utf-8")
    arch = preprocess(doc_text, view_text)

    ws_ol = Workspace.create(tmp_path / "ol_ra")
    reg_ol = ToolRegistry(
        workspace=ws_ol,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_ol, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="ollama",
    )
    res_ol = reg_ol.dispatch(
        ToolCall("ra1", "read_architecture", json.dumps({"section": "requirements"})),
        Phase.PLAN,
    )
    assert res_ol.ok, res_ol.data
    assert res_ol.data["offset"] == 0
    assert any("offset: defaulted to 0" in n for n in res_ol.data.get("coerced", []))
    assert any("limit: defaulted to 5" in n for n in res_ol.data.get("coerced", []))

    ws_ds = Workspace.create(tmp_path / "ds_ra")
    reg_ds = ToolRegistry(
        workspace=ws_ds,
        architecture=arch,
        sources={"documentation": doc_text, "views": view_text},
        plan=PlanStore(ws_ds, arch),
        runner=None,
        budget=None,
        cancel=threading.Event(),
        record_command=lambda _r: None,
        provider="deepseek",
    )
    res_ds = reg_ds.dispatch(
        ToolCall("ra2", "read_architecture", json.dumps({"section": "requirements"})),
        Phase.PLAN,
    )
    assert not res_ds.ok
    assert res_ds.code == "INVALID_ARGS"

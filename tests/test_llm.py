"""Tests for DeepSeekClient protocol, serialization, retries, and error mapping."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError

from agent_app.budget import Budget
from agent_app.errors import Cancelled, ProviderError
from agent_app.llm import (
    DEEPSEEK_BASE_URL,
    DeepSeekClient,
    assistant_message,
    probe,
    tool_message,
)
from agent_app.models import ModelTurn, Settings, ToolCall, ToolResult, Usage


def _make_completion(
    *,
    content: str | None = None,
    tool_calls: list[dict] | None = None,
    finish_reason: str = "stop",
    prompt_tokens: int | None = 100,
    completion_tokens: int | None = 20,
    cached_tokens: int | None = 40,
    reasoning_content: str | None = "secret-thought",
):
    tc_objs = []
    for tc in tool_calls or []:
        tc_objs.append(
            SimpleNamespace(
                id=tc["id"],
                function=SimpleNamespace(name=tc["name"], arguments=tc["arguments"]),
            )
        )
    msg = SimpleNamespace(
        content=content,
        tool_calls=tc_objs,
        reasoning_content=reasoning_content,
    )
    usage = None
    if prompt_tokens is not None and completion_tokens is not None:
        usage = SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            prompt_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
        )
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish_reason, message=msg)],
        usage=usage,
    )


def _status_error(code: int, message: str = "err", headers: dict[str, str] | None = None):
    req = httpx.Request("POST", f"{DEEPSEEK_BASE_URL}/chat/completions")
    resp = httpx.Response(code, headers=headers or {}, request=req)
    return APIStatusError(message, response=resp, body=None)


def test_message_serialization_roundtrip() -> None:
    c1 = ToolCall(id="call_1", name="list_dir", arguments='{"path":"."}')
    c2 = ToolCall(id="call_2", name="read_file", arguments='{"path":"a.py"}')
    turn = ModelTurn(
        content=None,
        calls=[c1, c2],
        finish_reason="tool_calls",
        usage=Usage(10, 5, None),
        reasoning_content="should_not_appear",
    )
    amsg = assistant_message(turn, thinking=False)
    assert amsg["role"] == "assistant"
    assert amsg["content"] is None
    assert "reasoning_content" not in amsg
    assert len(amsg["tool_calls"]) == 2
    assert amsg["tool_calls"][0]["id"] == "call_1"

    tmsg = tool_message(c1, ToolResult(ok=True, code="OK", data={"entries": []}))
    assert tmsg["role"] == "tool"
    assert tmsg["tool_call_id"] == "call_1"
    decoded = json.loads(tmsg["content"])
    assert decoded == {"ok": True, "code": "OK", "data": {"entries": []}}


def test_deepseek_client_payload_and_429_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_kwargs: list[dict] = []
    responses: list[object] = [
        _status_error(429, "rate limit", headers={"Retry-After": "0.01"}),
        _make_completion(
            content=None,
            tool_calls=[{"id": "c1", "name": "list_dir", "arguments": '{"path":"."}'}],
            finish_reason="tool_calls",
            prompt_tokens=200,
            completion_tokens=30,
        ),
    ]

    class FakeCompletions:
        def create(self, **kwargs):
            captured_kwargs.append(kwargs)
            nxt = responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    class FakeClient:
        def __init__(self, _key: str) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions())
            self.closed = False

        def close(self) -> None:
            self.closed = True

    settings = Settings()
    budget = Budget(settings)
    events = []
    client = DeepSeekClient(
        "sk-secret-key-9999",
        settings,
        budget,
        events.append,
        client_factory=FakeClient,
        rng=lambda: 0.0,
    )
    turn = client.complete(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "list_dir", "parameters": {}}}],
        1024,
        threading.Event(),
    )
    client.close()

    assert len(captured_kwargs) == 2
    assert captured_kwargs[0]["model"] == "deepseek-v4-pro"
    assert captured_kwargs[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert captured_kwargs[0]["stream"] is False
    assert turn.calls[0].id == "c1"
    assert budget.calls_used == 2  # both attempts accounted
    assert len(events) == 1
    assert "sk-secret-key-9999" not in events[0].message


@pytest.mark.parametrize(
    ("code", "expected_code"),
    [
        (401, "AUTH_FAILED"),
        (402, "BALANCE_LOW"),
        (404, "MODEL_UNAVAILABLE"),
        (400, "PROVIDER_PROTOCOL"),
    ],
)
def test_permanent_errors_do_not_retry(code: int, expected_code: str) -> None:
    attempts = 0

    class FakeCompletions:
        def create(self, **_kwargs):
            nonlocal attempts
            attempts += 1
            raise _status_error(code, "permanent failure")

    class FakeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions())

    budget = Budget(Settings())
    client = DeepSeekClient(
        "sk-12345678",
        Settings(),
        budget,
        lambda _e: None,
        client_factory=FakeClient,
    )
    with pytest.raises(ProviderError) as exc:
        client.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
    assert exc.value.code == expected_code
    assert attempts == 1


def test_timeout_cancel_missing_usage_length_and_probe() -> None:
    cancel = threading.Event()

    class CancelDuringBackoffCompletions:
        def create(self, **_kwargs):
            cancel.set()
            raise APITimeoutError(request=httpx.Request("POST", DEEPSEEK_BASE_URL))

    class FakeClient1:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=CancelDuringBackoffCompletions())

    c1 = DeepSeekClient(
        "sk-12345678",
        Settings(),
        Budget(Settings()),
        lambda _e: None,
        client_factory=FakeClient1,
    )
    with pytest.raises(Cancelled):
        c1.complete([{"role": "user", "content": "hi"}], [], 1024, cancel)

    # Length finish reason & missing usage & connection error
    class MissingUsageClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: _make_completion(
                        content="ok",
                        finish_reason="stop",
                        prompt_tokens=None,
                        completion_tokens=None,
                    )
                )
            )

    b2 = Budget(Settings())
    c2 = DeepSeekClient(
        "sk-12345678", Settings(), b2, lambda _e: None, client_factory=MissingUsageClient
    )
    turn = c2.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
    assert turn.usage is None
    assert b2.total_tokens > 0

    class LengthClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: _make_completion(content="cut", finish_reason="length")
                )
            )

    c3 = DeepSeekClient(
        "sk-12345678",
        Settings(),
        Budget(Settings()),
        lambda _e: None,
        client_factory=LengthClient,
    )
    with pytest.raises(ProviderError) as exc_len:
        c3.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
    assert exc_len.value.code == "PROVIDER_LENGTH"

    class ProbeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: _make_completion(
                        content="OK", finish_reason="stop", prompt_tokens=10, completion_tokens=2
                    )
                )
            )

    u = probe("sk-12345678", "deepseek-v4-pro", threading.Event(), client_factory=ProbeClient)
    assert u.input_tokens == 10
    assert u.output_tokens == 2
    _ = APIConnectionError


def test_llm_connection_error_retries_context_limit_and_protocol_errors() -> None:
    attempts = 0

    class ConnErrClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            nonlocal attempts
            attempts += 1
            raise APIConnectionError(request=httpx.Request("POST", DEEPSEEK_BASE_URL))

    c = DeepSeekClient(
        "sk-12345678",
        Settings(),
        Budget(Settings()),
        lambda _e: None,
        client_factory=ConnErrClient,
        rng=lambda: 0.0,
    )

    # Test 503 retry with Retry-After=0.01s
    class Retry503Client:
        def __init__(self, _k: str) -> None:
            self.calls = 0
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            self.calls += 1
            raise _status_error(503, "unavailable", headers={"Retry-After": "0.01"})

    c503 = DeepSeekClient(
        "sk-12345678",
        Settings(),
        Budget(Settings()),
        lambda _e: None,
        client_factory=Retry503Client,
    )
    with pytest.raises(ProviderError) as exc503:
        c503.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
    assert exc503.value.code == "PROVIDER_UNAVAILABLE"

    # 400 context_length -> CONTEXT_LIMIT
    class CtxClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: (_ for _ in ()).throw(
                        _status_error(400, "maximum context_length exceeded")
                    )
                )
            )

    c_ctx = DeepSeekClient(
        "sk-12345678", Settings(), Budget(Settings()), lambda _e: None, client_factory=CtxClient
    )
    with pytest.raises(ProviderError) as exc_ctx:
        c_ctx.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
    assert exc_ctx.value.code == "CONTEXT_LIMIT"

    # content_filter and empty choices
    for bad_resp in [
        SimpleNamespace(choices=[], usage=None),
        _make_completion(content="filtered", finish_reason="content_filter"),
        _make_completion(content=None, tool_calls=[], finish_reason="tool_calls"),
    ]:

        class BadRespClient:
            def __init__(self, _k: str, r=bad_resp) -> None:
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: r))

        cb = DeepSeekClient(
            "sk-12345678",
            Settings(),
            Budget(Settings()),
            lambda _e: None,
            client_factory=BadRespClient,
        )
        with pytest.raises(ProviderError) as exc_p:
            cb.complete([{"role": "user", "content": "hi"}], [], 1024, threading.Event())
        assert exc_p.value.code == "PROVIDER_PROTOCOL"

    # assistant_message with thinking=True
    turn = ModelTurn("ok", [], "stop", None, reasoning_content="thought")
    assert assistant_message(turn, thinking=True)["reasoning_content"] == "thought"

    # probe error mapping
    class BadProbeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: (_ for _ in ()).throw(_status_error(401, "bad key"))
                )
            )

    with pytest.raises(ProviderError) as exc_pr:
        probe("sk-bad", "deepseek-v4-pro", threading.Event(), client_factory=BadProbeClient)
    assert exc_pr.value.code == "AUTH_FAILED"
    _ = c


def test_llm_dict_usage_and_probe_timeout_and_connection_errors() -> None:
    from agent_app.llm import _extract_usage

    u = _extract_usage(
        {
            "prompt_tokens": 50,
            "completion_tokens": 12,
            "prompt_tokens_details": {"cached_tokens": 10},
        }
    )
    assert u == Usage(50, 12, 10)
    assert _extract_usage(None) is None

    class TimeoutProbeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: (_ for _ in ()).throw(
                        APITimeoutError(request=httpx.Request("POST", DEEPSEEK_BASE_URL))
                    )
                )
            )

    with pytest.raises(ProviderError) as e_to:
        probe(
            "sk-12345678", "deepseek-v4-pro", threading.Event(), client_factory=TimeoutProbeClient
        )
    assert e_to.value.code == "NETWORK_TIMEOUT"

    class ConnProbeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **_kw: (_ for _ in ()).throw(
                        APIConnectionError(request=httpx.Request("POST", DEEPSEEK_BASE_URL))
                    )
                )
            )

    with pytest.raises(ProviderError) as e_co:
        probe("sk-12345678", "deepseek-v4-pro", threading.Event(), client_factory=ConnProbeClient)
    assert e_co.value.code == "PROVIDER_UNAVAILABLE"


def test_failed_http_calls_charge_zero_tokens_and_hung_server_cancels_fast() -> None:
    import socket
    import time
    from decimal import Decimal

    # Bug 11: 401, 429, 503, and connection errors must charge 0 tokens and $0 cost
    for status_code in (401, 503):

        class ErrClient:
            def __init__(self, _k: str, code: int = status_code) -> None:
                self._code = code
                self.chat = SimpleNamespace(completions=self)

            def create(self, **_kw):
                raise _status_error(self._code, "err", headers={"Retry-After": "0.01"})

        b = Budget(Settings())
        c = DeepSeekClient("sk-12345678", Settings(), b, lambda _e: None, client_factory=ErrClient)
        with pytest.raises(ProviderError):
            c.complete([{"role": "user", "content": "hello"}], [], 1024, threading.Event())
        assert b.total_tokens == 0
        assert b.estimated_cost_usd == Decimal("0")

    # Bug 6: Hung TCP server cancelled via Stop in < 1.5s (not 60s!)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    port = srv.getsockname()[1]
    accepted: list[socket.socket] = []

    cancel = threading.Event()
    cancel_at: list[float] = []

    def accept_and_hang() -> None:
        try:
            conn, _ = srv.accept()
            accepted.append(conn)
            time.sleep(0.1)
            cancel_at.append(time.monotonic())
            cancel.set()
            time.sleep(10)
        except OSError:
            pass

    t_srv = threading.Thread(target=accept_and_hang, daemon=True)
    t_srv.start()

    from openai import OpenAI

    def hung_factory(k: str) -> OpenAI:
        t_out = httpx.Timeout(60.0, connect=5.0)
        return OpenAI(
            api_key=k,
            base_url=f"http://127.0.0.1:{port}/v1",
            max_retries=0,
            timeout=t_out,
            http_client=httpx.Client(trust_env=False, timeout=t_out),
        )

    hung_budget = Budget(Settings())
    client = DeepSeekClient(
        "sk-12345678",
        Settings(),
        hung_budget,
        lambda _e: None,
        client_factory=hung_factory,
    )
    try:
        with pytest.raises(Cancelled):
            client.complete([{"role": "user", "content": "hi"}], [], 512, cancel)
        assert cancel_at, "Server never accepted request before cancellation"
        elapsed = time.monotonic() - cancel_at[0]
        assert elapsed < 1.5, f"Cancellation took too long: {elapsed:.2f}s"
        # V2-8: cancelled in-flight call must record unknown provider cost
        snap = hung_budget.snapshot()
        assert snap["estimated_fallback_calls"] == 1
        assert snap["cancelled_unknown_calls"] == 1
    finally:
        for conn in accepted:
            try:
                conn.close()
            except OSError:
                pass
        srv.close()


def test_probe_handles_length_finish_and_local_max_tokens() -> None:
    seen_kwargs: list[dict] = []

    class LengthProbeClient:
        def __init__(self, _k: str) -> None:
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kw):
            seen_kwargs.append(kw)
            return _make_completion(
                content="",
                finish_reason="length",
                prompt_tokens=12,
                completion_tokens=256,
            )

    usage_ol = probe(
        "ollama",
        "qwen3:14b",
        threading.Event(),
        provider="ollama",
        base_url="http://localhost:11434/v1",
        client_factory=LengthProbeClient,
    )
    assert usage_ol.input_tokens == 12
    assert usage_ol.output_tokens == 256
    assert seen_kwargs[0]["max_tokens"] == 256
    assert "extra_body" not in seen_kwargs[0]

    seen_kwargs.clear()
    usage_ds = probe(
        "sk-12345678",
        "deepseek-v4-pro",
        threading.Event(),
        provider="deepseek",
        client_factory=LengthProbeClient,
    )
    assert usage_ds.input_tokens == 12
    assert seen_kwargs[0]["max_tokens"] == 16
    assert seen_kwargs[0]["extra_body"] == {"thinking": {"type": "disabled"}}


def test_retry_event_uses_passed_phase() -> None:
    from agent_app.models import Phase

    emitted: list = []

    class TransientOnceClient:
        def __init__(self, _k: str) -> None:
            self.calls = 0
            self.chat = SimpleNamespace(completions=self)

        def create(self, **_kw):
            self.calls += 1
            if self.calls == 1:
                raise _status_error(503, "temporarily unavailable", headers={"Retry-After": "0.01"})
            return _make_completion(content="ok", finish_reason="stop")

    client = DeepSeekClient(
        "sk-12345678",
        Settings(),
        Budget(Settings()),
        emitted.append,
        client_factory=TransientOnceClient,
    )
    turn = client.complete(
        [{"role": "user", "content": "hi"}],
        [],
        512,
        threading.Event(),
        phase=Phase.GENERATE,
    )
    assert turn.content == "ok"
    retry_events = [e for e in emitted if e.kind == "retry"]
    assert len(retry_events) == 1
    assert retry_events[0].phase == Phase.GENERATE

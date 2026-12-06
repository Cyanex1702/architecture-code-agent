"""Tests for settings persistence, DPAPI key storage, and redaction."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from queue import Queue

import pytest

from agent_app.config import (
    delete_key,
    load_key,
    load_settings,
    pop_config_warnings,
    resolve_key,
    save_key,
    save_settings,
    validate_settings,
)
from agent_app.errors import InputError, PolicyError
from agent_app.events import EventSink, Redactor
from agent_app.models import Phase, RunEvent, Settings, utc_now_iso


def test_settings_defaults_and_roundtrip(tmp_path: Path) -> None:
    cfg = load_settings(base_dir=tmp_path)
    assert cfg.model == "deepseek-v4-pro"
    assert cfg.max_calls == 60
    assert cfg.max_cost_usd == Decimal("3.00")

    custom = Settings(
        model="deepseek-v4-pro",
        max_calls=25,
        max_tools=90,
        max_seconds=600,
        max_tokens=200_000,
        max_cost_usd=Decimal("1.50"),
        context_tokens=32_000,
        output_tokens=4_096,
    )
    save_settings(custom, base_dir=tmp_path)
    reloaded = load_settings(base_dir=tmp_path)
    assert reloaded == custom


def test_corrupt_settings_falls_back_to_defaults(tmp_path: Path) -> None:
    pop_config_warnings()
    (tmp_path / "config.json").write_text("{not-json", encoding="utf-8")
    assert load_settings(base_dir=tmp_path) == Settings()
    w1 = pop_config_warnings()
    assert any("config.json invalid" in w for w in w1)
    assert pop_config_warnings() == []

    (tmp_path / "config.json").write_text('{"max_calls": -5}', encoding="utf-8")
    assert load_settings(base_dir=tmp_path) == Settings()
    w2 = pop_config_warnings()
    assert any("config.json invalid" in w for w in w2)


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"model": ""},
        {"max_calls": 0},
        {"max_tools": -1},
        {"max_seconds": 5},
        {"max_cost_usd": Decimal("NaN")},
        {"max_cost_usd": Decimal("Infinity")},
        {"max_cost_usd": Decimal("0")},
        {"context_tokens": 8192, "output_tokens": 8192},
    ],
)
def test_validate_settings_rejects_invalid_numbers(bad_kwargs: dict) -> None:
    s = Settings(**bad_kwargs)
    with pytest.raises(InputError) as exc:
        validate_settings(s)
    assert exc.value.code == "SETTINGS_INVALID"


def test_dpapi_fake_roundtrip_and_no_plaintext(tmp_path: Path) -> None:
    secret = "sk-test-secret-1234567890"

    def fake_protect(data: bytes) -> bytes:
        return b"ENC:" + data[::-1]

    def fake_unprotect(blob: bytes) -> bytes:
        assert blob.startswith(b"ENC:")
        return blob[4:][::-1]

    save_key(secret, base_dir=tmp_path, protect_fn=fake_protect)
    blob = (tmp_path / "key.dpapi").read_bytes()
    assert secret.encode("utf-8") not in blob
    assert load_key(base_dir=tmp_path, unprotect_fn=fake_unprotect) == secret

    # Corrupt blob fails safe to None and records warning
    pop_config_warnings()
    (tmp_path / "key.dpapi").write_bytes(b"corrupt")
    assert load_key(base_dir=tmp_path, unprotect_fn=fake_unprotect) is None
    key_warns = pop_config_warnings()
    assert any("saved API key could not be decrypted" in w for w in key_warns)

    # Forget deletes file
    save_key(secret, base_dir=tmp_path, protect_fn=fake_protect)
    delete_key(base_dir=tmp_path)
    assert not (tmp_path / "key.dpapi").exists()
    assert load_key(base_dir=tmp_path, unprotect_fn=fake_unprotect) is None


def test_save_key_refuses_plaintext_fallback(tmp_path: Path) -> None:
    with pytest.raises(PolicyError):
        save_key("sk-abc1234567", base_dir=tmp_path, protect_fn=lambda b: b)

    def broken_protect(_b: bytes) -> bytes:
        raise PolicyError("CREDENTIAL_STORE_UNAVAILABLE", "DPAPI unavailable")

    with pytest.raises(PolicyError):
        save_key("sk-abc1234567", base_dir=tmp_path, protect_fn=broken_protect)
    assert not (tmp_path / "key.dpapi").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI only")
def test_windows_real_dpapi_roundtrip(tmp_path: Path) -> None:
    secret = "sk-dpapi-roundtrip-987654321"
    save_key(secret, base_dir=tmp_path)
    raw = (tmp_path / "key.dpapi").read_bytes()
    assert secret.encode("utf-8") not in raw
    assert load_key(base_dir=tmp_path) == secret
    delete_key(base_dir=tmp_path)
    assert load_key(base_dir=tmp_path) is None


def test_key_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_protect(data: bytes) -> bytes:
        return b"ENC:" + data

    def fake_unprotect(blob: bytes) -> bytes:
        return blob[4:]

    save_key("sk-stored-key-1111", base_dir=tmp_path, protect_fn=fake_protect)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-key-2222")

    assert (
        resolve_key("sk-explicit-3333", base_dir=tmp_path, unprotect_fn=fake_unprotect)
        == "sk-explicit-3333"
    )
    assert resolve_key(None, base_dir=tmp_path, unprotect_fn=fake_unprotect) == "sk-env-key-2222"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert resolve_key(None, base_dir=tmp_path, unprotect_fn=fake_unprotect) == "sk-stored-key-1111"
    delete_key(base_dir=tmp_path)
    with pytest.raises(InputError) as exc:
        resolve_key(None, base_dir=tmp_path, unprotect_fn=fake_unprotect)
    assert exc.value.code == "AUTH_MISSING"


def test_redactor_and_event_sink_preserve_terminal_and_scrub_secrets(tmp_path: Path) -> None:
    secret = "my-super-secret-value-99"
    redactor = Redactor([secret])
    q: Queue[RunEvent] = Queue(maxsize=2)
    log_path = tmp_path / "events.jsonl"
    sink = EventSink(q, log_path, redactor)

    sink.emit(
        RunEvent(
            kind="info",
            phase=Phase.PLAN,
            message=f"Connecting with {secret} and Bearer abcdefghijkl",
            data={"api_key": secret, "nested": [{"msg": f"key={secret}"}]},
            at=utc_now_iso(),
        )
    )
    sink.emit(RunEvent(kind="info", phase=Phase.PLAN, message="msg2", data={}, at=utc_now_iso()))
    # Queue is full (size 2); terminal event must still enter queue
    sink.emit(
        RunEvent(
            kind="terminal",
            phase=Phase.REPORT,
            message="done",
            data={"status": "SUCCESS"},
            at=utc_now_iso(),
        )
    )
    sink.close()

    queued_kinds = []
    while not q.empty():
        queued_kinds.append(q.get_nowait().kind)
    assert "terminal" in queued_kinds

    log_text = log_path.read_text(encoding="utf-8")
    assert secret not in log_text
    assert "abcdefghijkl" not in log_text
    first = json.loads(log_text.splitlines()[0])
    assert first["data"]["api_key"] == "[REDACTED]"
    assert "[REDACTED]" in first["message"]


def test_loop_cap_scale_defaults_and_bounds(tmp_path: Path) -> None:
    from agent_app.engine import effective_loop_caps
    from agent_app.models import Phase

    ds = Settings()
    assert ds.loop_cap_scale == 1.0
    assert effective_loop_caps(ds) == {Phase.PLAN: 8, Phase.GENERATE: 32, Phase.VERIFY: 20}

    ol = Settings(provider="ollama", model="qwen2.5-coder:14b")
    assert ol.loop_cap_scale == 3.0
    assert effective_loop_caps(ol) == {Phase.PLAN: 24, Phase.GENERATE: 96, Phase.VERIFY: 60}

    save_settings(ol, base_dir=tmp_path)
    loaded = load_settings(base_dir=tmp_path)
    assert loaded.loop_cap_scale == 3.0

    for bad_scale in (0.5, 10.1, float("nan"), True):
        with pytest.raises(InputError) as exc:
            validate_settings(Settings(loop_cap_scale=bad_scale))  # type: ignore[arg-type]
        assert exc.value.code == "SETTINGS_INVALID"

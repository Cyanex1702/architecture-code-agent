"""Official DeepSeek API adapter, message serialization, and bounded retries."""

from __future__ import annotations

import json
import random
import threading
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Any, Protocol

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

from .budget import Budget
from .context import assistant_message_from_turn, tool_message_from_result
from .errors import Cancelled, ProviderError, check_cancel
from .models import (
    DEEPSEEK_BASE_URL,
    Cancel,
    Emit,
    Json,
    Messages,
    ModelTurn,
    Phase,
    RunEvent,
    Settings,
    ToolCall,
    ToolResult,
    Usage,
    utc_now_iso,
)

MAX_RETRY_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 30.0
_TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_ACCEPTED_FINISH_REASONS = frozenset({"stop", "tool_calls"})


class ModelClient(Protocol):
    """Protocol implemented by DeepSeekClient and offline test fakes."""

    def complete(
        self,
        messages: Messages,
        tools: list[Json],
        max_tokens: int,
        cancel: Cancel,
        *,
        plan_revision: int = 0,
        phase: Phase = Phase.PLAN,
    ) -> ModelTurn: ...


def assistant_message(turn: ModelTurn, *, thinking: bool = False) -> Json:
    """Serialize a ModelTurn into an assistant chat message."""
    return assistant_message_from_turn(turn, thinking=thinking)


def tool_message(call: ToolCall, result: ToolResult) -> Json:
    """Serialize a ToolCall + ToolResult into a tool chat message."""
    return tool_message_from_result(call, result)


def _provider_display_name(provider: str) -> str:
    return {
        "deepseek": "DeepSeek",
        "ollama": "Ollama",
        "openrouter": "OpenRouter",
        "custom": "Custom server",
    }.get(provider, provider)


def _build_openai_client(
    key: str,
    base_url: str = DEEPSEEK_BASE_URL,
    *,
    provider: str = "deepseek",
) -> OpenAI:
    read_timeout = 600.0 if provider in {"ollama", "custom"} else 60.0
    timeout = httpx.Timeout(read_timeout, connect=10.0, write=15.0, pool=10.0)
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return OpenAI(
            api_key=key,
            base_url=base_url,
            max_retries=0,
            timeout=timeout,
            http_client=httpx.Client(trust_env=False, timeout=timeout),
        )
    return OpenAI(
        api_key=key,
        base_url=base_url,
        max_retries=0,
        timeout=timeout,
    )


def _extract_usage(raw_usage: Any) -> Usage | None:
    if raw_usage is None:
        return None
    if isinstance(raw_usage, dict):
        inp = raw_usage.get("prompt_tokens")
        out = raw_usage.get("completion_tokens")
        details = raw_usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
    else:
        inp = getattr(raw_usage, "prompt_tokens", None)
        out = getattr(raw_usage, "completion_tokens", None)
        details = getattr(raw_usage, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", None) if details is not None else None
    if inp is None or out is None:
        return None
    return Usage(
        input_tokens=int(inp),
        output_tokens=int(out),
        cached_input_tokens=int(cached) if cached is not None else None,
    )


MAX_TEXT_EXTRACTED_CALLS = 4
_TAG_OR_FENCE_TOKENS = (
    "<tool_call>",
    "</tool_call>",
    "<tool_response>",
    "</tool_response>",
    "<tool_result>",
    "</tool_result>",
    "<|python_tag|>",
    "<|im_end|>",
    "<|im_start|>",
    "<|eot_id|>",
    "<|endoftext|>",
    "```json",
    "```python",
    "```",
)
_MAX_STRAY_TRAILING_CLOSERS = 3


def _strip_tags_and_fences(text: str) -> str:
    cleaned = text
    for tok in _TAG_OR_FENCE_TOKENS:
        cleaned = cleaned.replace(tok, " ")
    return cleaned.replace(";", " ").replace(",", " ").strip()


def _is_tag_or_fence_only(text: str) -> bool:
    return not _strip_tags_and_fences(text)


def _check_trailing_junk(text: str) -> tuple[bool, str | None]:
    """Allow tags/fences, whitespace, and up to 3 stray closing brackets after a call."""
    cleaned = _strip_tags_and_fences(text)
    compact = "".join(cleaned.split())
    if not compact:
        return True, None
    if len(compact) <= _MAX_STRAY_TRAILING_CLOSERS and all(ch in "}])" for ch in compact):
        return True, None
    snippet = " ".join(cleaned.split())[:40]
    return False, snippet


def _coerce_dict_args_str(raw_args: Any) -> str | None:
    if isinstance(raw_args, dict):
        return json.dumps(raw_args, ensure_ascii=False)
    if isinstance(raw_args, str):
        try:
            parsed_args = json.loads(raw_args)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed_args, dict):
            return None
        return raw_args
    return None


def _single_dict_to_call(
    item: Any,
    allowed_tools: set[str],
    plan_revision: int,
) -> ToolCall | None:
    if not isinstance(item, dict):
        return None
    fn = item.get("function")
    target = fn if isinstance(fn, dict) else item
    name = target.get("name")
    if isinstance(name, str) and ("arguments" in target or "parameters" in target):
        if name not in allowed_tools:
            return None
        raw_args = target["arguments"] if "arguments" in target else target["parameters"]
        args_str = _coerce_dict_args_str(raw_args)
        if args_str is None:
            return None
        return ToolCall(
            id=f"text-call-{uuid.uuid4().hex[:12]}",
            name=name,
            arguments=args_str,
        )

    if (
        "submit_plan" in allowed_tools
        and "name" not in item
        and {"project_name", "files", "todos"}.issubset(item.keys())
    ):
        wrapped = json.dumps(
            {"expected_revision": plan_revision, "plan": item},
            ensure_ascii=False,
        )
        return ToolCall(
            id=f"text-call-{uuid.uuid4().hex[:12]}",
            name="submit_plan",
            arguments=wrapped,
        )
    return None


def _extract_calls_from_obj(
    obj: Any,
    allowed_tools: set[str],
    plan_revision: int,
) -> list[ToolCall]:
    out: list[ToolCall] = []
    if isinstance(obj, dict) and isinstance(obj.get("tool_calls"), list):
        candidates: list[Any] = obj["tool_calls"]
    elif isinstance(obj, list):
        candidates = obj
    else:
        candidates = [obj]

    for item in candidates:
        call = _single_dict_to_call(item, allowed_tools, plan_revision)
        if call is not None:
            out.append(call)
    return out


def _extract_text_tool_calls(
    content: str,
    allowed_tools: set[str],
    *,
    plan_revision: int = 0,
) -> tuple[list[ToolCall], bool, str | None]:
    """Extract JSON tool-call objects from assistant text, refusing prose-wrapped calls."""
    decoder = json.JSONDecoder()
    spans: list[tuple[int, int, list[ToolCall]]] = []
    pos = 0
    length = len(content)
    while pos < length:
        brace = content.find("{", pos)
        bracket = content.find("[", pos)
        if brace == -1 and bracket == -1:
            break
        if brace == -1:
            idx = bracket
        elif bracket == -1:
            idx = brace
        else:
            idx = min(brace, bracket)

        try:
            obj, end = decoder.raw_decode(content, idx)
        except json.JSONDecodeError:
            pos = idx + 1
            continue

        pos = end
        extracted = _extract_calls_from_obj(obj, allowed_tools, plan_revision)
        if extracted:
            spans.append((idx, end, extracted))

    if not spans:
        return [], False, None

    last_end = spans[-1][1]
    ok_trail, trailing_snippet = _check_trailing_junk(content[last_end:])
    if not ok_trail:
        return [], True, trailing_snippet

    # If multiple JSON blocks have prose between them, keep only trailing contiguous block(s)
    collected: list[ToolCall] = []
    prev_end: int | None = None
    for start, end, chunk_calls in spans:
        if prev_end is not None and not _is_tag_or_fence_only(content[prev_end:start]):
            collected = list(chunk_calls)
        else:
            collected.extend(chunk_calls)
        prev_end = end

    return collected[:MAX_TEXT_EXTRACTED_CALLS], False, None


def _parse_response(
    response: Any,
    *,
    provider: str = "deepseek",
    allowed_tools: set[str] | None = None,
    plan_revision: int = 0,
) -> ModelTurn:
    choices = getattr(response, "choices", None)
    if not choices:
        raise ProviderError("PROVIDER_PROTOCOL", "Model response contained no choices.")
    choice = choices[0]
    finish_reason = getattr(choice, "finish_reason", None) or ""
    if finish_reason == "length":
        raise ProviderError(
            "PROVIDER_LENGTH",
            "Model output was truncated (finish_reason=length).",
            retryable=False,
        )
    if finish_reason not in _ACCEPTED_FINISH_REASONS:
        raise ProviderError(
            "PROVIDER_PROTOCOL",
            f"Unsupported model finish_reason: {finish_reason!r}",
            retryable=False,
        )

    message = getattr(choice, "message", None)
    if message is None:
        raise ProviderError("PROVIDER_PROTOCOL", "Model choice contained no message.")

    content = getattr(message, "content", None)
    raw_calls = getattr(message, "tool_calls", None) or []
    calls: list[ToolCall] = []
    for tc in raw_calls:
        tc_id = getattr(tc, "id", None)
        fn = getattr(tc, "function", None)
        fn_name = getattr(fn, "name", None) if fn is not None else None
        fn_args = getattr(fn, "arguments", None) if fn is not None else None
        if not tc_id or not fn_name or not isinstance(fn_args, str):
            raise ProviderError(
                "PROVIDER_PROTOCOL",
                "Model returned malformed tool call entry.",
                retryable=False,
            )
        calls.append(ToolCall(id=str(tc_id), name=str(fn_name), arguments=fn_args))

    if finish_reason == "tool_calls" and not calls:
        raise ProviderError(
            "PROVIDER_PROTOCOL",
            "finish_reason='tool_calls' returned with empty tool_calls list.",
            retryable=False,
        )

    had_prose = False
    trailing_snippet: str | None = None
    if (
        provider != "deepseek"
        and not calls
        and allowed_tools
        and isinstance(content, str)
        and content.strip()
    ):
        extracted, had_prose, trailing_snippet = _extract_text_tool_calls(
            content,
            allowed_tools,
            plan_revision=plan_revision,
        )
        if extracted:
            calls = extracted
            content = None

    usage = _extract_usage(getattr(response, "usage", None))
    # Never expose or log reasoning_content in non-thinking mode
    return ModelTurn(
        content=content,
        calls=calls,
        finish_reason=finish_reason,
        usage=usage,
        reasoning_content=None,
        had_prose_tool_call=had_prose,
        prose_trailing_snippet=trailing_snippet,
    )


def _parse_retry_after(exc: APIStatusError) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        val = float(raw)
        if val >= 0:
            return min(val, MAX_RETRY_AFTER_SECONDS)
    except ValueError:
        return None
    return None


_UNSUPPORTED_TOOLS_PHRASES = (
    "does not support tools",
    "does not support tool",
    "doesn't support tools",
    "doesn't support tool",
    "tool use is not supported",
    "tools are not supported",
    "support tool use",
    "function calling is not supported",
    "does not support function",
)


def _map_status_error(
    exc: APIStatusError,
    *,
    provider: str = "deepseek",
    model: str = "",
) -> ProviderError:
    status = getattr(exc, "status_code", 0)
    body = getattr(exc, "body", None)
    msg = f"{exc} {body}" if body is not None else str(exc)
    low = msg.lower()
    prov_label = _provider_display_name(provider)
    if status in (401, 403):
        return ProviderError("AUTH_FAILED", f"{prov_label} API authentication failed ({status}).")
    if status == 402:
        return ProviderError("BALANCE_LOW", f"{prov_label} account balance is insufficient (402).")
    if status == 404:
        model_label = model or "unknown"
        return ProviderError(
            "MODEL_UNAVAILABLE",
            f"Model '{model_label}' was not found on provider '{provider}' (404).",
        )
    if status == 400 and any(
        kw in low for kw in ("context_length", "maximum context", "too many tokens")
    ):
        return ProviderError("CONTEXT_LIMIT", "Provider rejected request for context length (400).")
    if (
        provider != "deepseek"
        and status == 400
        and any(phrase in low for phrase in _UNSUPPORTED_TOOLS_PHRASES)
    ):
        return ProviderError(
            "MODEL_UNAVAILABLE",
            "This model does not support tool calling. "
            "Pick a model that does (for example a Qwen 2.5 Coder or Llama 3.1 model).",
        )
    if status in (400, 422):
        return ProviderError("PROVIDER_PROTOCOL", f"Provider rejected request ({status}).")
    if status == 429:
        return ProviderError(
            "RATE_LIMIT", f"{prov_label} rate limit exceeded (429).", retryable=True
        )
    return ProviderError(
        "PROVIDER_UNAVAILABLE",
        f"{prov_label} transient server error ({status}).",
        retryable=status in _TRANSIENT_STATUS_CODES,
    )


def _invoke_interruptible(
    fn: Callable[[], Any],
    cancel: Cancel,
    on_cancel_close: Callable[[], None],
) -> Any:
    """Run blocking SDK call on a helper thread so cancel.set() aborts immediately."""
    check_cancel(cancel)
    result_box: list[Any] = []
    error_box: list[BaseException] = []
    done = threading.Event()

    def _runner() -> None:
        try:
            result_box.append(fn())
        except BaseException as exc:  # noqa: BLE001
            error_box.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=_runner, daemon=True)
    worker.start()
    while not done.wait(0.05):
        if cancel.is_set():
            on_cancel_close()
            raise Cancelled("CANCELLED", "Run cancelled by user.")
    if cancel.is_set() and error_box:
        on_cancel_close()
        raise Cancelled("CANCELLED", "Run cancelled by user.")
    if error_box:
        raise error_box[0]
    return result_box[0]


class DeepSeekClient:
    """Official DeepSeek OpenAI-compatible client with budget reservations and bounded retries."""

    def __init__(
        self,
        key: str,
        settings: Settings,
        budget: Budget,
        emit: Emit,
        *,
        client_factory: Callable[[str], Any] | None = None,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._settings = settings
        self._budget = budget
        self._emit = emit
        self._rng = rng
        self._client = (
            client_factory(key)
            if client_factory is not None
            else _build_openai_client(key, settings.base_url, provider=settings.provider)
        )

    def close(self) -> None:
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    def complete(
        self,
        messages: Messages,
        tools: list[Json],
        max_tokens: int,
        cancel: Cancel,
        *,
        plan_revision: int = 0,
        phase: Phase = Phase.PLAN,
    ) -> ModelTurn:
        check_cancel(cancel)
        input_est = self._budget.estimate_tokens(messages, tools)

        last_err: ProviderError | None = None
        for attempt in range(1, MAX_RETRY_ATTEMPTS + 1):
            check_cancel(cancel)
            reservation = self._budget.reserve(input_est, max_tokens)
            kwargs: dict[str, Any] = {
                "model": self._settings.model,
                "messages": messages,
                "max_tokens": reservation.output_tokens,
                "stream": False,
            }
            if self._settings.provider == "deepseek":
                kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"

            try:
                response = _invoke_interruptible(
                    lambda kw=kwargs: self._client.chat.completions.create(**kw),
                    cancel,
                    self.close,
                )
            except Cancelled:
                self._budget.settle(
                    reservation, None, charge_estimate=False, cancelled_unknown=True
                )
                raise
            except APITimeoutError as exc:
                self._budget.settle(reservation, None, charge_estimate=True)
                prov_label = _provider_display_name(self._settings.provider)
                last_err = ProviderError(
                    "NETWORK_TIMEOUT",
                    f"{prov_label} request timed out.",
                    retryable=True,
                )
                if attempt >= MAX_RETRY_ATTEMPTS:
                    raise last_err from exc
                self._sleep_backoff(attempt, None, cancel, phase)
                continue
            except APIConnectionError as exc:
                self._budget.settle(reservation, None, charge_estimate=False)
                if self._settings.provider == "ollama":
                    raise ProviderError(
                        "PROVIDER_UNAVAILABLE",
                        f"Could not reach Ollama at {self._settings.base_url}. "
                        "Start Ollama and pull the model first.",
                        retryable=False,
                    ) from exc
                prov_label = _provider_display_name(self._settings.provider)
                last_err = ProviderError(
                    "PROVIDER_UNAVAILABLE",
                    f"{prov_label} network connection failed.",
                    retryable=True,
                )
                if attempt >= MAX_RETRY_ATTEMPTS:
                    raise last_err from exc
                self._sleep_backoff(attempt, None, cancel, phase)
                continue
            except APIStatusError as exc:
                self._budget.settle(reservation, None, charge_estimate=False)
                mapped = _map_status_error(
                    exc, provider=self._settings.provider, model=self._settings.model
                )
                if not mapped.retryable or attempt >= MAX_RETRY_ATTEMPTS:
                    raise mapped from exc
                last_err = mapped
                retry_after = _parse_retry_after(exc)
                self._sleep_backoff(attempt, retry_after, cancel, phase)
                continue
            except Exception as exc:
                self._budget.settle(reservation, None, charge_estimate=False)
                raise ProviderError(
                    "PROVIDER_PROTOCOL",
                    f"Unexpected provider client error: {type(exc).__name__}",
                ) from exc

            allowed_tools = {
                str(t["function"]["name"])
                for t in tools
                if isinstance(t, dict)
                and isinstance(t.get("function"), dict)
                and t["function"].get("name")
            }
            turn = _parse_response(
                response,
                provider=self._settings.provider,
                allowed_tools=allowed_tools or None,
                plan_revision=plan_revision,
            )
            self._budget.settle(reservation, turn.usage, charge_estimate=True)
            return turn

        assert last_err is not None
        raise last_err

    def _sleep_backoff(
        self,
        attempt: int,
        retry_after: float | None,
        cancel: Cancel,
        phase: Phase = Phase.PLAN,
    ) -> None:
        base = 1.0 if attempt == 1 else 2.0
        delay = retry_after if retry_after is not None else min(30.0, base + (self._rng() * 0.25))
        prov_label = _provider_display_name(self._settings.provider)
        self._emit(
            RunEvent(
                kind="retry",
                phase=phase,
                message=(
                    f"Retrying {prov_label} request after {delay:.2f}s (attempt {attempt + 1})."
                ),
                data={"attempt": attempt + 1, "delay_s": round(delay, 2)},
                at=utc_now_iso(),
            )
        )
        if cancel.wait(delay):
            raise Cancelled("CANCELLED", "Cancelled during API retry backoff.")


def probe(
    key: str,
    model: str,
    cancel: Cancel,
    *,
    provider: str = "deepseek",
    base_url: str = DEEPSEEK_BASE_URL,
    client_factory: Callable[[str], Any] | None = None,
) -> Usage:
    """Perform a small explicit opt-in probe against the configured provider API."""
    check_cancel(cancel)
    client = (
        client_factory(key)
        if client_factory is not None
        else _build_openai_client(key, base_url, provider=provider)
    )

    def _close_probe() -> None:
        close_fn = getattr(client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    probe_kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 16 if provider == "deepseek" else 256,
        "stream": False,
    }
    if provider == "deepseek":
        probe_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

    try:
        try:
            response = _invoke_interruptible(
                lambda: client.chat.completions.create(**probe_kwargs),
                cancel,
                _close_probe,
            )
        except Cancelled:
            raise
        except APIStatusError as exc:
            raise _map_status_error(exc, provider=provider, model=model) from exc
        except APITimeoutError as exc:
            raise ProviderError("NETWORK_TIMEOUT", "Probe timed out.") from exc
        except APIConnectionError as exc:
            if provider == "ollama":
                raise ProviderError(
                    "PROVIDER_UNAVAILABLE",
                    f"Could not reach Ollama at {base_url}. Start Ollama and pull the model first.",
                    retryable=False,
                ) from exc
            raise ProviderError("PROVIDER_UNAVAILABLE", "Probe connection failed.") from exc

        try:
            turn = _parse_response(response)
            return turn.usage or Usage(input_tokens=0, output_tokens=0, cached_input_tokens=None)
        except ProviderError as exc:
            if exc.code == "PROVIDER_LENGTH" and getattr(response, "choices", None):
                usage = _extract_usage(getattr(response, "usage", None))
                return usage or Usage(input_tokens=0, output_tokens=0, cached_input_tokens=None)
            raise
    finally:
        _close_probe()

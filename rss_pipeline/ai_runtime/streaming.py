"""SSE framing and the two LiteLLM text streaming protocols."""

import asyncio
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from uuid import uuid4

from anyio import CancelScope

TextSink = Callable[[str], Awaitable[None]]
logger = logging.getLogger(__name__)


def sse(event: str, data: dict) -> str:
    # JSON escapes embedded newlines, including strings resembling SSE frames.
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


def _provider_span(call, span_id, event, started, **fields):
    payload = {
        "event": event,
        "span_id": span_id,
        "operation": call.kind,
        "provider_id": call.config.provider.id,
        "model_id": call.config.model,
        "elapsed_ms": max(0, round((time.perf_counter() - started) * 1000)),
    }
    if call.scope is not None:
        payload["request_id"] = call.scope.request_id
        payload["call_index"] = call.call_index
    payload.update(fields)
    # Only fixed metadata and numeric timings are logged. Provider text, prompts,
    # credentials and request/response payloads are deliberately excluded.
    logger.info("reader_ai_provider_span %s", json.dumps(payload, separators=(",", ":")))


async def stream_text(
    sdk, protocol, arguments, article, instructions, call, on_delta: TextSink, *,
    operation: str = "summary", emit_provider_span: bool = False,
):
    responses = protocol == "openai-responses"
    started = time.perf_counter()
    span_id = uuid4().hex if emit_provider_span else None
    delta_count = 0
    status = "failed"
    stream = None
    if emit_provider_span:
        _provider_span(call, span_id, "provider_call_start", started)
    parts, terminal = [], False
    try:
        if responses:
            stream = await sdk.aresponses(
                **arguments, input=article, instructions=instructions, stream=True,
            )
        else:
            stream = await sdk.acompletion(
                **arguments, messages=[{"role": "system", "content": instructions},
                                       {"role": "user", "content": article}],
                stream=True, stream_options={"include_usage": True},
            )
        async for chunk in stream:
            call.capture(chunk)
            if value(chunk, "error"):
                raise ValueError("model stream error")
            text = None
            was_terminal = terminal
            if responses:
                kind = value(chunk, "type")
                response = value(chunk, "response")
                if response is not None:
                    call.capture(response)
                if kind in {"error", "response.failed", "response.incomplete"}:
                    raise ValueError(f"model returned an incomplete {operation}")
                if kind == "response.completed":
                    if value(response, "status", "completed") != "completed" or (
                        value(response, "error") or value(response, "incomplete_details")
                    ):
                        raise ValueError(f"model returned an incomplete {operation}")
                    terminal = True
                elif kind == "response.output_text.delta":
                    text = value(chunk, "delta")
                elif kind == "response.refusal.delta":
                    raise ValueError(f"model refused {operation}")
            else:
                choices = value(chunk, "choices", [])
                if choices:
                    choice = choices[0]
                    delta = value(choice, "delta")
                    if value(delta, "tool_calls") or value(delta, "refusal"):
                        raise ValueError("unexpected model output")
                    text = value(delta, "content")
                    finish = value(choice, "finish_reason")
                    if finish is not None:
                        if finish != "stop":
                            raise ValueError(f"model returned an incomplete {operation}")
                        # Some providers include the last text in the stop chunk.
                        terminal = True
            if text is not None:
                if not isinstance(text, str):
                    raise ValueError("invalid model text delta")
                if text:
                    if was_terminal:
                        raise ValueError("text after terminal model event")
                    delta_count += 1
                    if emit_provider_span and delta_count == 1:
                        _provider_span(call, span_id, "first_delta", started)
                    parts.append(text)
                    call.add_output(text)
                    await on_delta(text)
        text = "".join(parts)
        if not terminal or not text.strip():
            raise ValueError("empty or unterminated model stream")
        status = "completed"
        return text
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception:
        status = "failed"
        raise
    finally:
        original_error = sys.exception()
        close = getattr(stream, "aclose", None)
        if close is not None:
            # Release the upstream HTTP stream even inside Starlette's cancelled
            # response scope. Cleanup is bounded independently of provider I/O.
            with CancelScope(shield=True):
                try:
                    await asyncio.wait_for(close(), 5)
                except Exception:
                    if original_error is None:
                        status = "failed"
                        raise
        if emit_provider_span:
            _provider_span(
                call, span_id, "delta_count", started, delta_count=delta_count,
            )
            _provider_span(
                call, span_id, "done", started,
                delta_count=delta_count, status=status,
            )

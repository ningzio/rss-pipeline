"""SSE framing and the two LiteLLM text streaming protocols."""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Mapping

from anyio import CancelScope

TextSink = Callable[[str], Awaitable[None]]


def sse(event: str, data: dict) -> str:
    # JSON escapes embedded newlines, including strings resembling SSE frames.
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


async def stream_text(sdk, protocol, arguments, article, instructions, call, on_delta: TextSink):
    responses = protocol == "openai-responses"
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
    parts, terminal = [], False
    try:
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
                    raise ValueError("model returned an incomplete summary")
                if kind == "response.completed":
                    if value(response, "status", "completed") != "completed" or (
                        value(response, "error") or value(response, "incomplete_details")
                    ):
                        raise ValueError("model returned an incomplete summary")
                    terminal = True
                elif kind == "response.output_text.delta":
                    text = value(chunk, "delta")
                elif kind == "response.refusal.delta":
                    raise ValueError("model refused summary")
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
                            raise ValueError("model returned an incomplete summary")
                        # Some providers include the last text in the stop chunk.
                        terminal = True
            if text is not None:
                if not isinstance(text, str):
                    raise ValueError("invalid model text delta")
                if text:
                    if was_terminal:
                        raise ValueError("text after terminal model event")
                    parts.append(text)
                    call.add_output(text)
                    await on_delta(text)
        text = "".join(parts)
        if not terminal or not text.strip():
            raise ValueError("empty or unterminated model stream")
        return text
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
                        raise

"""Authenticated request boundary and cached SSE replies for reader AI."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Self
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError, model_validator

from ..auth import NO_STORE, fail, principal, require_same_origin
from ..config import Identifier, StrictModel
from ..test_access import TEST_USER_ID
from .artifacts import CachedArtifact
from .generation import produce
from .models import ReaderAIKind
from .policy import AIRequestContext
from .service import prepare_generation
from .usage import usage_scope

MAX_BODY = 8192


def optional_ai_user(request: Request):
    """Accept anonymous same-origin calls, retaining subject binding if logged in."""
    require_same_origin(request)
    user = None
    # Admin bearer/emergency credentials are not Reader identities. Ignore them
    # on this public endpoint instead of turning them into an authentication gate.
    if request.headers.get("authorization") is None:
        try:
            user = principal(request, optional=True)
        except HTTPException as exc:
            if exc.status_code not in {401, 403}:
                raise
    user = user if user and user["kind"] == "user" else None
    supplied_subject = request.headers.get("x-reader-subject")
    if user is not None:
        if supplied_subject is None:
            # Identity hydration may still be in flight in the browser. Treat a
            # cookie without its explicit reader binding as an anonymous call.
            user = None
        elif supplied_subject != user["user_id"]:
            fail("identity_context_changed", 409, "账号已改变，请重新载入")
    elif supplied_subject is not None:
        fail("identity_context_changed", 409, "账号已改变，请重新载入")
    return user


router = APIRouter(prefix="/reader/api/ai")


class GenerateRequest(StrictModel):
    # The client supplies article identity and output kind, never model settings.
    feed_id: Identifier
    guid: str = Field(min_length=1, max_length=2048)
    kind: ReaderAIKind
    language: str = Field(default="zh", min_length=1, max_length=64, pattern=r"^\S(?:.*\S)?$")

    @model_validator(mode="after")
    def translation_language(self) -> Self:
        if self.kind == "translation" and "language" not in self.model_fields_set:
            raise ValueError("translation requires an explicit target language")
        return self


async def authorize_generation(
    request: Request, user: dict | None = Depends(optional_ai_user),
) -> AsyncIterator[AIRequestContext]:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            fail("invalid_request", 422, "AI 请求格式有误")
        body.extend(chunk)
    try:
        parameters = GenerateRequest.model_validate_json(body, strict=True)
    except ValidationError as exc:
        code = (
            "unsupported_language"
            if all(error["loc"] == ("language",) for error in exc.errors()) else "invalid_request"
        )
        fail(code, 422, "AI 请求格式有误")
    context = AIRequestContext(
        user_id=user["user_id"] if user else None,
        feed_id=parameters.feed_id, guid=parameters.guid,
        kind=parameters.kind, language=parameters.language,
    )
    await request.app.state.reader_ai_policy.check(context)
    store = request.app.state.ai_usage_store
    if store is None:
        fail("ai_provider_unavailable", 503, "AI 计量服务暂不可用")
    # Producer tasks inherit the initiator. Anonymous calls use the system actor;
    # cache hits and flight subscribers create no extra usage rows.
    with usage_scope(
        store, actor_kind="user" if context.user_id else "system",
        user_id=context.user_id, feed_id=context.feed_id,
        guid=context.guid, kind=context.kind,
    ):
        yield context


@router.post("/generate")
async def generate(
    request: Request, context: AIRequestContext = Depends(authorize_generation),
    user: dict | None = Depends(optional_ai_user),
):
    prepared = await prepare_generation(request, context)
    if isinstance(prepared, CachedArtifact):
        # A finite cache reply needs no producer/flight. Serialize before sending
        # headers so every validation/storage error remains an ordinary HTTP error.
        events = (
            ("meta", {"request_id": uuid4().hex, "kind": prepared.kind,
                      "cache": "preprocess" if prepared.origin == "preprocess" else "runtime"}),
            ("delta", {"text": prepared.body}),
            ("done", {"artifact_id": prepared.artifact_id, "kind": prepared.kind,
                      "language": prepared.language, "origin": prepared.origin,
                      "usage": {"estimated": False}}),
        )
        content = "".join(
            f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            for name, data in events
        )
        return Response(content, media_type="text/event-stream",
                        headers={**NO_STORE, "X-Accel-Buffering": "no"})
    context = prepared.context
    registry = request.app.state.ai_flights
    key = (context.feed_id, context.guid, context.kind, context.language)
    guard = None
    if user is not None and context.user_id == TEST_USER_ID:
        access = request.app.state.reader_test_access
        await asyncio.to_thread(access.check_generation, user)
        guard = access.call_guard(user)

    async def producer(flight):
        await produce(
            prepared, request.app.state.ai_usage_store, flight,
            limiter=request.app.state.reader_ai_limiter,
            client_ip=request.client.host if request.client else "",
            call_guard=guard,
        )

    return StreamingResponse(
        registry.stream(key, producer), media_type="text/event-stream",
        headers={**NO_STORE, "X-Accel-Buffering": "no"},
    )

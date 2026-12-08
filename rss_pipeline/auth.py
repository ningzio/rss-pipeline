"""Single-owner settings sessions; public reading never depends on this module."""

import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

NO_STORE = {"Cache-Control": "no-store"}
COOKIE_NAME = "rss_pipeline_session"
SESSION_SECONDS = 30 * 24 * 60 * 60
FAILURE_WINDOW = 60
FAILURE_LIMIT = 5
GLOBAL_FAILURE_LIMIT = 100
FAILURE_DELAY = 0.2
MAX_CLIENTS = 1024
MAX_LOGIN_BYTES = 8192
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
router = APIRouter(prefix="/reader/api/auth")


def _admin_token() -> str:
    token = os.getenv("RSS_PIPELINE_ADMIN_TOKEN")
    if not token:
        raise HTTPException(503, "管理功能尚未启用", headers=NO_STORE)
    return token


def _unauthorized() -> HTTPException:
    return HTTPException(
        401, "登录已过期或管理令牌无效", headers={**NO_STORE, "WWW-Authenticate": "Bearer"}
    )


def _signature(payload: str, token: str) -> str:
    return hmac.new(
        token.encode(), b"rss-pipeline-settings-session-v1\0" + payload.encode(), hashlib.sha256
    ).hexdigest()


def _new_session(token: str, now: int) -> str:
    payload = f"{now}.{now + SESSION_SECONDS}.{secrets.token_urlsafe(24)}"
    return f"{payload}.{_signature(payload, token)}"


def _session_expiry(value: str, token: str, now: float) -> int | None:
    if not re.fullmatch(r"[0-9]{1,12}\.[0-9]{1,12}\.[A-Za-z0-9_-]{32}\.[a-f0-9]{64}", value):
        return None
    issued_text, expires_text, _, signature = value.split(".")
    issued, expires = int(issued_text), int(expires_text)
    payload = value.rsplit(".", 1)[0]
    if (
        issued > now
        or expires <= now
        or expires - issued != SESSION_SECONDS
        or not hmac.compare_digest(signature, _signature(payload, token))
    ):
        return None
    return expires


def _origin(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return None
        return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def require_same_origin(request: Request) -> None:
    """Fail closed for browser writes, including login CSRF and logout CSRF."""
    expected = _origin(str(request.base_url))
    actual = _origin(request.headers.get("origin", ""))
    if (
        actual is None
        or actual != expected
        or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
    ):
        raise HTTPException(403, "请从本站设置页面提交", headers=NO_STORE)


def session_expiry(request: Request) -> int | None:
    token = _admin_token()
    authorization = request.headers.get("authorization")
    if authorization is not None:
        # Explicit credentials take precedence; a bad bearer cannot fall back to a cookie.
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            credential.encode(), token.encode()
        ):
            raise _unauthorized()
        return None
    expires = _session_expiry(request.cookies.get(COOKIE_NAME, ""), token, time.time())
    if expires is None:
        raise _unauthorized()
    if request.method not in SAFE_METHODS:
        require_same_origin(request)
    return expires


def require_admin(request: Request) -> None:
    session_expiry(request)


@dataclass
class LoginLimits:
    clients: OrderedDict[str, deque[float]] = field(default_factory=OrderedDict)
    global_failures: deque[float] = field(default_factory=deque)

    @staticmethod
    def _prune(failures: deque[float], now: float) -> None:
        while failures and failures[0] <= now - FAILURE_WINDOW:
            failures.popleft()

    def check(self, client: str, now: float) -> deque[float]:
        self._prune(self.global_failures, now)
        failures = self.clients.setdefault(client, deque())
        self.clients.move_to_end(client)
        self._prune(failures, now)
        while len(self.clients) > MAX_CLIENTS:
            self.clients.popitem(last=False)
        blocked = []
        if len(failures) >= FAILURE_LIMIT:
            blocked.append(failures[0])
        if len(self.global_failures) >= GLOBAL_FAILURE_LIMIT:
            blocked.append(self.global_failures[0])
        if blocked:
            retry_after = max(1, math.ceil(max(blocked) + FAILURE_WINDOW - now))
            raise HTTPException(
                429,
                "尝试次数过多，请稍后重试",
                headers={**NO_STORE, "Retry-After": str(retry_after)},
            )
        return failures


def _limits(request: Request) -> LoginLimits:
    if not hasattr(request.app.state, "settings_login_limits"):
        request.app.state.settings_login_limits = LoginLimits()
    return request.app.state.settings_login_limits


async def _login_value(request: Request) -> str | None:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_LOGIN_BYTES:
            return None
        body.extend(chunk)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return None
    value = data.get("token") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


@router.get("/session")
async def read_session(request: Request) -> JSONResponse:
    return JSONResponse(
        {"authenticated": True, "expires_at": session_expiry(request)}, headers=NO_STORE
    )


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    token = _admin_token()
    require_same_origin(request)
    client = request.client.host if request.client else "unknown"
    limits = _limits(request)
    now = time.monotonic()
    failures = limits.check(client, now)
    # Reserve before reading the body: parallel attempts must share the same budget.
    failures.append(now)
    limits.global_failures.append(now)
    value = await _login_value(request)
    try:
        valid = value is not None and secrets.compare_digest(value.encode(), token.encode())
    except UnicodeError:
        valid = False
    if not valid:
        await asyncio.sleep(FAILURE_DELAY * min(len(failures), FAILURE_LIMIT))
        raise HTTPException(401, "令牌不正确，请重新输入", headers=NO_STORE)
    limits.clients.pop(client, None)
    now = int(time.time())
    response = JSONResponse(
        {"authenticated": True, "expires_at": now + SESSION_SECONDS}, headers=NO_STORE
    )
    response.set_cookie(
        COOKIE_NAME,
        _new_session(token, now),
        max_age=SESSION_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    require_admin(request)
    require_same_origin(request)
    response = JSONResponse({"authenticated": False}, headers=NO_STORE)
    response.delete_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
    return response

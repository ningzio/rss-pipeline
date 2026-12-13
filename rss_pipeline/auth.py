"""User principals and compatible emergency administration; public reading stays public."""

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
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .config import AuthConfig
from .config_secrets import resolve_secret
from .oauth import FLOW_SECONDS, PROVIDERS
from .users import RECENT_SECONDS, AccountError, token_hash

# The approved first release enables Google only, even with older provider config.
LOGIN_PROVIDERS = ("google",)
NO_STORE = {"Cache-Control": "no-store", "Vary": "Cookie, Authorization"}
EMERGENCY_COOKIE = "rss_pipeline_emergency"
FLOW_COOKIE = "rss_pipeline_oauth"
FLOW_PATH = "/reader/api/auth/oauth"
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
        return (
            parsed.scheme,
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
        )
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


def fail(code: str, status=401, detail="请重新登录后重试"):
    # Detail remains a string for existing admin consumers; code is added by the app handler.
    error = HTTPException(status, detail, headers=NO_STORE)
    error.code = code
    raise error


def auth_config(request):
    return getattr(request.app.state, "auth_config", AuthConfig())


def _user_store(request):
    store = getattr(request.app.state, "user_store", None)
    if store is None:
        fail("auth_unavailable", 503, "账户服务暂不可用")
    return store


def account_error(exc):
    code = exc.code
    status = (
        404
        if code == "not_found"
        else 403
        if code == "account_disabled"
        else (401 if code == "session_expired" else 412 if code == "version_conflict" else 409)
    )
    messages = {
        "last_identity": "请先绑定另一种登录方式",
        "identity_in_use": "该登录方式已被绑定",
        "reauth_required": "请先重新验证身份，再确认此操作",
        "identity_context_changed": "账号或会话已改变，请重新开始",
        "account_disabled": "此账号已停用",
        "cannot_disable_self": "不能停用当前管理员",
        "last_admin": "不能停用最后一个管理员",
        "version_conflict": "用户状态已改变，请重新读取",
    }
    fail(code, status, messages.get(code, "无法完成操作，请重新登录后重试"))


def principal(request: Request, *, optional=False):
    authorization = request.headers.get("authorization")
    if authorization is not None:
        token = _admin_token()
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            credential.encode(), token.encode()
        ):
            raise _unauthorized()
        return {
            "kind": "admin_emergency",
            "user_id": None,
            "expires_at": None,
            "authenticated_at": None,
            "bearer": True,
        }
    value = request.cookies.get(COOKIE_NAME, "")
    if value.startswith("s2."):
        try:
            result = _user_store(request).session(value)
        except AccountError as exc:
            if optional and exc.code == "session_expired":
                return None
            account_error(exc)
        if result["auth_provider"] == "test_access" or result["user_id"] == (
            "usr_reader_ai_acceptance"
        ):
            access = getattr(request.app.state, "reader_test_access", None)
            if access is None or not access.valid_session(result):
                if optional:
                    return None
                fail("authentication_required")
        return {**result, "kind": "user"}
    token = os.getenv("RSS_PIPELINE_ADMIN_TOKEN")
    if token:
        emergency = request.cookies.get(EMERGENCY_COOKIE, "")
        legacy = value if value and not value.startswith("s2.") else ""
        signed = emergency.removeprefix("e2.") if emergency else legacy
        expires = _session_expiry(signed, token, time.time())
        if expires is not None:
            return {
                "kind": "admin_emergency",
                "user_id": None,
                "expires_at": expires,
                "authenticated_at": int(signed.split(".")[0]),
                "bearer": False,
            }
    if optional:
        return None
    if not token and not hasattr(request.app.state, "user_store"):
        _admin_token()  # Preserve the old disabled-management response in isolated integrations.
    fail("authentication_required")


def session_expiry(request: Request) -> int | None:
    user = principal(request)
    if user["kind"] == "user" and user["role"] != "admin":
        if user["auth_provider"] == "test_access":
            request.app.state.reader_test_access.audit("admin_denied")
        fail("admin_required", 403, "此账号没有管理权限，可继续公开阅读")
    if request.method not in SAFE_METHODS and not user.get("bearer"):
        require_same_origin(request)
    return user["expires_at"]


def require_admin(request: Request):
    session_expiry(request)
    return principal(request)


def require_user(request: Request):
    user = principal(request)
    if user["kind"] != "user":
        fail("reader_identity_required", 401, "请使用阅读账户登录")
    if request.method not in SAFE_METHODS:
        require_same_origin(request)
    return user


def require_reader_subject(request: Request):
    user = require_user(request)
    if request.headers.get("x-reader-subject") != user["user_id"]:
        fail("identity_context_changed", 409, "账号已改变，请重新载入")
    return user


def require_recent(user):
    if user.get("bearer"):
        return
    if not user.get("authenticated_at") or user["authenticated_at"] < time.time() - RECENT_SECONDS:
        fail("reauth_required", 409, "请重新验证身份后再确认此操作")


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
    user = principal(request, optional=True)
    if user is None:
        payload = {"authenticated": False, "kind": "anonymous"}
    elif user["kind"] == "admin_emergency":
        payload = {
            "authenticated": True,
            "kind": "admin_emergency",
            "user": None,
            "admin_authenticated": True,
            "expires_at": user["expires_at"],
        }
    else:
        payload = {
            "authenticated": True,
            "kind": "user",
            "admin_authenticated": user["role"] == "admin",
            "expires_at": user["expires_at"],
            "user": {
                "id": user["user_id"],
                "display_name": user["display_name"],
                "email": user["email"],
                "picture": user["picture_url"],
                "role": user["role"],
            },
        }
    return JSONResponse(payload, headers=NO_STORE)


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    token = _admin_token()
    if not auth_config(request).admin_token_web_login:
        fail("token_login_disabled", 503, "网页令牌登录已关闭")
    require_same_origin(request)
    current = principal(request, optional=True)
    if current and current["kind"] == "user":
        fail("logout_required", 409, "请先退出阅读账户，再进入应急管理")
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
        EMERGENCY_COOKIE,
        "e2." + _new_session(token, now),
        max_age=SESSION_SECONDS,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="lax")
    return response


def clear_login(response):
    for name in (COOKIE_NAME, EMERGENCY_COOKIE):
        response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")
    return response


def issue_login(response, value, *, max_age=SESSION_SECONDS):
    response.set_cookie(
        COOKIE_NAME,
        value,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(EMERGENCY_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return response


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    user = principal(request)
    require_same_origin(request)
    if user["kind"] == "user":
        _user_store(request).revoke(user["user_id"], user["id"])
        if user["auth_provider"] == "test_access":
            request.app.state.reader_test_access.audit("logout")
    return clear_login(JSONResponse({"authenticated": False}, headers=NO_STORE))


@router.post("/logout-all")
async def logout_all(request: Request):
    user = require_user(request)
    require_recent(user)
    _user_store(request).revoke(user["user_id"])
    if user["auth_provider"] == "test_access":
        request.app.state.reader_test_access.audit("logout_all")
    return clear_login(JSONResponse({"authenticated": False}, headers=NO_STORE))


@router.get("/identities")
async def identities(request: Request):
    user = require_user(request)
    return JSONResponse(
        {"identities": _user_store(request).identities(user["user_id"])}, headers=NO_STORE
    )


@router.delete("/identities/{provider}")
async def unlink(provider: str, request: Request):
    user = require_user(request)
    require_recent(user)
    try:
        _user_store(request).unlink(user["user_id"], provider, user["token_hash"])
    except AccountError as exc:
        account_error(exc)
    response = JSONResponse(
        {"unlinked": True, "signed_out": user["auth_provider"] == provider}, headers=NO_STORE
    )
    return clear_login(response) if user["auth_provider"] == provider else response


@router.get("/sessions")
async def sessions(request: Request):
    user = require_user(request)
    rows = _user_store(request).sessions(user["user_id"])
    for row in rows:
        row["current"] = row["id"] == user["id"]
    return JSONResponse({"sessions": rows}, headers=NO_STORE)


@router.delete("/sessions/{session_id}")
async def revoke_session(session_id: str, request: Request):
    user = require_user(request)
    if session_id != user["id"]:
        require_recent(user)
    try:
        _user_store(request).revoke(user["user_id"], session_id)
    except AccountError as exc:
        account_error(exc)
    response = JSONResponse(
        {"revoked": True, "signed_out": session_id == user["id"]}, headers=NO_STORE
    )
    return clear_login(response) if session_id == user["id"] else response


def provider_credentials(request, provider):
    if provider not in LOGIN_PROVIDERS:
        fail("provider_unavailable", 503, "此登录方式尚未启用")
    configured = auth_config(request).providers.get(provider)
    stored = getattr(request.app.state, "active_stored_secrets", {})
    if configured is None or not configured.enabled:
        fail("provider_unavailable", 503, "此登录方式尚未启用")
    client_id = resolve_secret(configured.client_id_env, stored)
    secret = resolve_secret(configured.client_secret_env, stored)
    if not client_id or not secret:
        fail("provider_unavailable", 503, "此登录方式暂不可用，请选择其他方式")
    return client_id, secret


@router.get("/providers")
async def providers(request: Request):
    configured = auth_config(request)
    rows = []
    for key in LOGIN_PROVIDERS:
        spec = PROVIDERS[key]
        entry = configured.providers.get(key)
        if entry is None or not entry.enabled:
            continue
        try:
            provider_credentials(request, key)
            available = True
        except HTTPException:
            available = False
        rows.append({"id": key, "name": spec["name"], "available": available})
    return JSONResponse(
        {"providers": rows, "admin_token_web_login": configured.admin_token_web_login},
        headers=NO_STORE,
    )


def safe_return(value):
    # Only public reader positions and fixed account/admin shells; no credentials in queries.
    if not isinstance(value, str) or len(value) > 512:
        return "/reader"
    decoded = unquote(value)
    if decoded.startswith("/reader/settings?"):
        # Settings IDs are ASCII, so encoded delimiters and extra URL data have no role here.
        query = decoded.removeprefix("/reader/settings?")
        if not re.fullmatch(r"[A-Za-z0-9_=&-]+", query):
            return "/reader"
        pairs = [pair.split("=") for pair in query.split("&")]
        if any(len(pair) != 2 for pair in pairs):
            return "/reader"
        params = dict(pairs)
        if len(params) != len(pairs) or not params.keys() <= {
            "tab", "workflow", "provider", "panel", "section",
        }:
            return "/reader"
        tab = params.get("tab")
        allowed = {
            "account": {"tab", "section", "panel"},
            "access": {"tab"}, "subscriptions": {"tab"},
            "workflows": {"tab", "workflow", "panel"},
            "ai": {"tab", "provider", "panel"},
        }
        if tab not in allowed or not params.keys() <= allowed[tab]:
            return "/reader"
        if "workflow" in params and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", params["workflow"]
        ):
            return "/reader"
        if "provider" in params and not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", params["provider"]):
            return "/reader"
        if "section" in params and params["section"] not in {"sessions", "reading-info"}:
            return "/reader"
        if "panel" in params:
            panel = params["panel"]
            valid = (
                panel == "advanced" and tab in {"workflows", "ai"}
                and not ({"workflow", "provider"} & params.keys())
                or panel == "runs" and tab == "workflows" and "workflow" in params
                or panel == "records" and tab == "account" and params.get("section") == "reading-info"
            )
            if not valid:
                return "/reader"
        return decoded
    if any(ord(ch) < 32 for ch in decoded) or "\\" in decoded or "?" in decoded or "#" in decoded:
        return "/reader"
    if decoded in {
        "/reader",
        "/reader/account",
        "/reader/account/sessions",
        "/reader/settings",
        "/reader/settings/access",
    } or re.fullmatch(
        r"/reader/feeds/[A-Za-z0-9][A-Za-z0-9_-]{0,63}/entries/[0-9a-f]{12,64}", decoded
    ):
        return decoded
    return "/reader"


async def bounded_json(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_LOGIN_BYTES:
            fail("request_too_large", 413, "请求过大")
        body.extend(chunk)
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, UnicodeError, RecursionError):
        fail("invalid_request", 422, "请求格式有误")


def _flow_cookie(response, binding):
    response.set_cookie(
        FLOW_COOKIE,
        binding,
        max_age=FLOW_SECONDS,
        path=FLOW_PATH,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


def _clear_flow(response):
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True, samesite="lax")
    return response


def _emergency_fingerprint(request):
    value = request.cookies.get(EMERGENCY_COOKIE) or request.cookies.get(COOKIE_NAME, "")
    return token_hash(value)


@router.post("/oauth/{provider}/start")
async def oauth_start(provider: str, request: Request):
    require_same_origin(request)
    client_id, _ = provider_credentials(request, provider)
    limits = _limits(request)
    now = time.monotonic()
    attempts = limits.check(request.client.host if request.client else "unknown", now)
    attempts.append(now)
    limits.global_failures.append(now)
    data = await bounded_json(request)
    intent = data.get("intent", "login")
    if intent not in {"login", "link", "reauth", "bootstrap"}:
        fail("invalid_intent", 422, "登录操作有误")
    context = {}
    if intent in {"link", "reauth"}:
        user = require_user(request)
        if user["auth_provider"] == "test_access":
            fail("test_identity_restricted", 403, "测试账户不能绑定或验证正式身份")
        if intent == "link":
            require_recent(user)
        context = dict(expected_user=user["user_id"], expected_session=user["token_hash"])
    elif intent == "bootstrap":
        user = require_admin(request)
        if user["kind"] != "admin_emergency" or user.get("bearer"):
            fail("emergency_session_required", 403, "请从令牌应急管理开始")
        require_recent(user)
        context = dict(emergency=_emergency_fingerprint(request))
    service = request.app.state.oauth
    try:
        _, flow, url = service.begin(
            provider,
            client_id,
            str(request.url_for("oauth_callback", provider=provider)),
            intent,
            safe_return(data.get("return_to", "/reader")),
            **context,
        )
    except ValueError:
        fail("flow_capacity", 429, "登录请求繁忙，请稍后重试")
    return _flow_cookie(JSONResponse({"authorization_url": url}, headers=NO_STORE), flow.binding)


@router.get("/oauth/{provider}/callback", name="oauth_callback")
async def oauth_callback(provider: str, request: Request):
    service = request.app.state.oauth
    try:
        flow = service.consume(
            request.query_params.get("state", ""), request.cookies.get(FLOW_COOKIE, ""), provider
        )
    except ValueError:
        return _clear_flow(
            RedirectResponse(
                "/reader/login?result=state_invalid", status_code=303, headers=NO_STORE
            )
        )
    target = flow.return_to
    result = "login_failed"
    value = None
    try:
        if request.query_params.get("error"):
            result = (
                "cancelled" if request.query_params["error"] == "access_denied" else "login_failed"
            )
        else:
            code = request.query_params.get("code", "")
            if not code or len(code) > 4096:
                raise ValueError("missing_code")
            client_id, secret = provider_credentials(request, provider)
            identity = await service.exchange(flow, code, client_id, secret)
            store = _user_store(request)
            if flow.intent in {"link", "reauth"}:
                user = require_user(request)
                if (
                    user["user_id"] != flow.expected_user
                    or user["token_hash"] != flow.expected_session
                ):
                    fail("identity_context_changed", 409)
                if flow.intent == "link":
                    store.link(identity, user["token_hash"], user["user_id"])
                    result = "linked"
                else:
                    store.reauthenticate(identity, user["token_hash"], user["user_id"])
                    result = "reauthenticated"
            elif flow.intent == "bootstrap":
                user = require_admin(request)
                if (
                    user["kind"] != "admin_emergency"
                    or _emergency_fingerprint(request) != flow.emergency
                ):
                    fail("identity_context_changed", 409)
                require_recent(user)
                # Completion grants nothing: the same emergency browser must explicitly confirm.
                flow.identity = identity
                confirmation = secrets.token_urlsafe(32)
                service.flows[confirmation] = flow
                return _clear_flow(
                    RedirectResponse(
                        "/reader/account?bootstrap=" + confirmation,
                        status_code=303,
                        headers=NO_STORE,
                    )
                )
            else:
                bootstrap = [
                    v.strip()
                    for v in os.getenv("AUTH_BOOTSTRAP_ADMINS", "").split(",")
                    if v.strip()
                ]
                value, _ = store.login(
                    identity,
                    auth_config(request).allowlist,
                    bootstrap,
                    request.headers.get("user-agent", ""),
                    previous_token=request.cookies.get(COOKIE_NAME, ""),
                )
                result = "success"
    except AccountError as exc:
        result = exc.code
    except HTTPException as exc:
        result = getattr(exc, "code", "login_failed")
    except Exception:
        # No upstream response, profile or credential enters a browser URL or log.
        result = "login_failed"
    if result in {"success", "linked", "reauthenticated"}:
        separator = "&" if "?" in target else "?"
        response = RedirectResponse(
            target + separator + "auth_result=" + result, status_code=303, headers=NO_STORE
        )
        if value:
            issue_login(response, value)
    else:
        response = RedirectResponse(
            "/reader/login?" + urlencode({"result": result, "return_to": target}),
            status_code=303,
            headers=NO_STORE,
        )
    return _clear_flow(response)


@router.post("/bootstrap/confirm")
async def bootstrap_confirm(request: Request):
    user = require_admin(request)
    require_same_origin(request)
    require_recent(user)
    if user["kind"] != "admin_emergency" or user.get("bearer"):
        fail("emergency_session_required", 403)
    data = await bounded_json(request)
    service = request.app.state.oauth
    service.prune()
    flow = service.flows.get(data.get("confirmation", ""))
    if flow is None or flow.identity is None or flow.emergency != _emergency_fingerprint(request):
        fail("state_invalid", 400, "管理员绑定已失效，请重新开始")
    service.flows.pop(data["confirmation"])
    try:
        value, _ = _user_store(request).login(
            flow.identity, [], [], request.headers.get("user-agent", ""), bootstrap=True
        )
    except AccountError as exc:
        account_error(exc)
    return issue_login(JSONResponse({"authenticated": True}, headers=NO_STORE), value)

"""Administrator-only access policy subresource, sharing the config ETag and hot apply."""

import asyncio

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .admin import apply_saved_config, current_snapshot
from .auth import (
    NO_STORE,
    _user_store,
    account_error,
    bounded_json,
    fail,
    require_admin,
    require_recent,
)
from .config import AuthConfig
from .config_file import ConfigDocument, InvalidConfig, StaleConfig, dump_yaml
from .users import AccountError

router = APIRouter(prefix="/reader/api/settings", dependencies=[Depends(require_admin)])


@router.get("/access")
async def read_access(request: Request):
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        return JSONResponse(
            {"allowlist": snapshot.settings.auth.allowlist},
            headers={**NO_STORE, "ETag": snapshot.document.etag},
        )


@router.put("/access")
async def save_access(request: Request):
    require_recent(require_admin(request))
    version = request.headers.get("if-match")
    if not version:
        fail("precondition_required", 428, "请先读取准入配置")
    data = await bounded_json(request)
    if set(data) != {"allowlist"}:
        fail("invalid_request", 422, "只能修改首次登录白名单")
    try:
        policy = AuthConfig(allowlist=data["allowlist"])
    except (ValidationError, TypeError):
        fail("invalid_allowlist", 422, "准入项格式有误或重复，请使用精确的邮箱或稳定标识")
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        if snapshot.document.etag != version.removeprefix("W/"):
            fail("version_conflict", 412, "配置已被修改；请保留草稿，重新读取后核对")
        raw = snapshot.data
        raw.setdefault("auth", snapshot.settings.auth.model_dump(mode="json"))["allowlist"] = (
            policy.allowlist
        )
        try:
            document = ConfigDocument(dump_yaml(raw))
            saved = await asyncio.to_thread(
                request.app.state.config_store.save, document, snapshot.document.etag
            )
        except StaleConfig:
            fail("version_conflict", 412, "配置已被修改，请重新读取")
        except InvalidConfig:
            fail("invalid_config", 422, "配置格式有误")
        if isinstance(saved, ConfigDocument):
            document = saved
        result = await apply_saved_config(request)
        return JSONResponse(
            {"allowlist": policy.allowlist, **result}, headers={**NO_STORE, "ETag": document.etag}
        )


@router.get("/users")
async def list_users(request: Request):
    return JSONResponse({"users": _user_store(request).users()}, headers=NO_STORE)


@router.patch("/users/{user_id}")
async def disable_user(user_id: str, request: Request):
    actor = require_admin(request)
    require_recent(actor)
    if await bounded_json(request) != {"status": "disabled"}:
        fail("invalid_request", 422, "仅支持停用用户")
    version = request.headers.get("if-match")
    if not version:
        fail("precondition_required", 428, "请先读取用户状态")
    try:
        number = int(version.removeprefix("W/").strip('"'))
    except ValueError:
        fail("invalid_version", 422, "用户版本格式有误")
    try:
        _user_store(request).disable(user_id, actor["user_id"], number)
    except AccountError as exc:
        account_error(exc)
    return JSONResponse({"disabled": True}, headers=NO_STORE)

import asyncio
import os
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from .config import Config
from .config_file import ConfigDocument, InvalidConfig, StaleConfig, parse_config

ASSETS = Path(__file__).with_name("admin_assets")
NO_STORE = {"Cache-Control": "no-store"}
MAX_CONFIG_BYTES = 1024 * 1024
router = APIRouter(prefix="/admin")


def require_admin(request: Request) -> None:
    token = os.getenv("RSS_PIPELINE_ADMIN_TOKEN")
    if not token:
        raise HTTPException(503, "管理功能尚未启用", headers=NO_STORE)
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        credential.encode(), token.encode()
    ):
        raise HTTPException(401, "管理令牌无效", headers={**NO_STORE, "WWW-Authenticate": "Bearer"})


async def read_draft(request: Request) -> ConfigDocument:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_CONFIG_BYTES:
            raise HTTPException(413, "配置文件超过 1 MiB", headers=NO_STORE)
        body.extend(chunk)
    try:
        return ConfigDocument(body.decode("utf-8"))
    except UnicodeDecodeError:
        raise HTTPException(422, ["配置需要使用 UTF-8 编码"], headers=NO_STORE) from None


def workflow_info(settings: Config | None) -> list[dict]:
    if settings is None:
        return []
    return [
        {
            "id": workflow.id,
            "title": workflow.title or workflow.id,
            "sources": len(workflow.sources),
            "actions": len(workflow.actions),
            "interval": workflow.interval,
        }
        for workflow in settings.workflows
    ]


def config_response(
    document: ConfigDocument, active_etag: str | None, settings: Config | None, issues: list[str]
) -> JSONResponse:
    return JSONResponse(
        {
            "text": document.text,
            "workflows": workflow_info(settings),
            "issues": issues,
            "restart_required": document.etag != active_etag,
        },
        headers={**NO_STORE, "ETag": document.etag},
    )


@router.get("", include_in_schema=False)
async def admin_page() -> FileResponse:
    return FileResponse(
        ASSETS.with_name("admin_page.html"),
        headers={
            **NO_STORE,
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/config", dependencies=[Depends(require_admin)])
async def read_config(request: Request) -> JSONResponse:
    try:
        document = await asyncio.to_thread(request.app.state.config_file.read)
    except (OSError, UnicodeError):
        raise HTTPException(503, "无法读取配置文件", headers=NO_STORE) from None

    try:
        settings = await asyncio.to_thread(parse_config, document.text)
    except InvalidConfig as exc:
        return config_response(document, request.app.state.active_config_etag, None, exc.issues)
    return config_response(document, request.app.state.active_config_etag, settings, [])


@router.post("/api/config/validate", dependencies=[Depends(require_admin)])
async def validate_config(request: Request) -> JSONResponse:
    draft = await read_draft(request)
    try:
        settings = await asyncio.to_thread(parse_config, draft.text)
    except InvalidConfig as exc:
        raise HTTPException(422, exc.issues, headers=NO_STORE) from None
    return JSONResponse({"workflows": workflow_info(settings)}, headers=NO_STORE)


@router.put("/api/config", dependencies=[Depends(require_admin)])
async def save_config(request: Request) -> JSONResponse:
    revision = request.headers.get("if-match")
    if not revision:
        raise HTTPException(428, "请先读取配置，再保存修改", headers=NO_STORE)
    draft = await read_draft(request)
    try:
        settings = await asyncio.to_thread(request.app.state.config_file.save, draft, revision)
    except InvalidConfig as exc:
        raise HTTPException(422, exc.issues, headers=NO_STORE) from None
    except StaleConfig:
        raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE) from None
    except (OSError, UnicodeError):
        raise HTTPException(503, "无法写入配置文件，请检查配置目录权限", headers=NO_STORE) from None
    return config_response(draft, request.app.state.active_config_etag, settings, [])

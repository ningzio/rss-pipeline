import asyncio
import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import Field, ValidationError, field_validator

from .actions import registry
from .ai import AIClients, ResolvedAI
from .ai_catalog import NON_CHAT_MODEL_PATTERN, catalog_data, supports_chat
from .ai_models import ModelCatalogError, fetch_models
from .ai_runtime.usage import usage_scope
from .auth import require_admin, require_recent
from .config import AIProvider, AIReference, Config, FullTextMode, SourceConfig, SourceView
from .config_file import (
    ConfigDocument,
    InvalidConfig,
    StaleConfig,
    dump_yaml,
    read_yaml,
    validate_config,
)
from .config_secrets import redact_config, resolve_secret, restore_config
from .subscriptions import guard_deleted_aggregations, sync_aggregate_subscriptions

ASSETS = Path(__file__).with_name("admin_assets")
NO_STORE = {"Cache-Control": "no-store"}
MAX_CONFIG_BYTES = 1024 * 1024
PROMPT_OPTIMIZE_TIMEOUT = 20
logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin")


admin_api = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


async def request_text(request: Request) -> str:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_CONFIG_BYTES:
            raise HTTPException(413, "请求超过 1 MiB", headers=NO_STORE)
        body.extend(chunk)
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, ["配置需要使用 UTF-8 编码"], headers=NO_STORE) from None


def request_json(text: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise InvalidConfig(["JSON 格式有误"]) from None


@dataclass
class Snapshot:
    document: ConfigDocument
    data: dict
    settings: Config | None
    issues: list[str]
    stored_keys: dict[str, str]
    known_keys: set[str]


def read_snapshot(request: Request) -> Snapshot:
    state = request.app.state
    return snapshot_from(request, state.config_file.read(), state.secret_store.read())


def snapshot_from(
    request: Request, document: ConfigDocument, stored_keys: dict[str, str]
) -> Snapshot:
    data: dict = {}
    issues = []
    settings = None
    try:
        raw = read_yaml(document.text)
        if isinstance(raw, dict):
            data = raw
        settings = validate_config(raw)
    except InvalidConfig as exc:
        issues = exc.issues
    known_keys = set(stored_keys.values()) | set(request.app.state.active_credentials.values())
    references = settings.secret_names if settings else set()
    references |= {"CPA_API_KEY", "GEMINI_API_KEY", "RSS_PIPELINE_ADMIN_TOKEN"}
    known_keys.update(value for name in references if (value := os.getenv(name)))
    return Snapshot(document, data, settings, issues, stored_keys, known_keys)


def pending_restart(request: Request, snapshot: Snapshot) -> bool:
    state = request.app.state
    return (
        state.apply_failed
        or snapshot.document.etag != state.active_config_etag
        or snapshot.stored_keys != state.active_stored_secrets
    )


def config_response(
    request: Request, snapshot: Snapshot, *, as_yaml: bool, application_result: dict | None = None
) -> JSONResponse:
    try:
        data = redact_config(snapshot.data, snapshot.known_keys)
    except ValueError:
        data = {}
    if as_yaml:
        payload = {"text": dump_yaml(data) if data else ""}
    else:
        payload = {
            "ai": data.get("ai", {"providers": []}),
            "workflows": data.get("workflows", []),
            "subscriptions": data.get("subscriptions", []),
        }
        if "auth" in data:
            payload["auth"] = data["auth"]
    payload.update(
        restart_required=pending_restart(request, snapshot),
        issues=redact_config(snapshot.issues, snapshot.known_keys),
    )
    if application_result is not None:
        payload.update(application_result)
    return JSONResponse(
        jsonable_encoder(payload), headers={**NO_STORE, "ETag": snapshot.document.etag}
    )


async def current_snapshot(request: Request) -> Snapshot:
    try:
        return await asyncio.to_thread(read_snapshot, request)
    except (OSError, UnicodeError, ValueError, sqlite3.Error):
        raise HTTPException(503, "无法读取配置或密钥状态", headers=NO_STORE) from None


async def apply_saved_config(request: Request) -> dict:
    try:
        await request.app.state.apply_config()
    except Exception as exc:
        # Exception messages can include source URLs or credentials.
        logger.error("saved configuration could not be applied (%s)", type(exc).__name__)
        request.app.state.apply_failed = True
        return {"applied": False, "apply_error": f"热应用失败（{type(exc).__name__}）"}
    request.app.state.apply_failed = False
    return {"applied": True}


def prepare_draft(
    text: str, previous: Snapshot, *, as_yaml: bool, saved_workflow_id: str | None = None
) -> ConfigDocument:
    draft = read_yaml(text) if as_yaml else request_json(text)
    if "auth" in previous.data and isinstance(draft, dict) and "auth" not in draft:
        raise InvalidConfig(["auth_config_missing · 请重新读取配置后保存"])
    try:
        restored = restore_config(draft, previous.data, previous.known_keys)
    except ValueError as exc:
        raise InvalidConfig([str(exc)]) from None
    validate_config(restored)
    # New drafts use the current default; only legacy files loaded at startup
    # should migrate an omitted full_text switch to the old "off" default.
    for workflow in restored.get("workflows", []):
        for source in workflow.get("sources", []):
            source.setdefault("full_text", FullTextMode.AUTO.value)
    restored = sync_aggregate_subscriptions(previous.data, restored, saved_workflow_id)
    validate_config(restored)
    return ConfigDocument(dump_yaml(restored))


@router.get("", include_in_schema=False)
async def admin_page(request: Request) -> RedirectResponse:
    from pydantic import TypeAdapter

    from .config import Identifier

    target = "/reader/settings/aggregations"
    selected = request.query_params.get("workflow") or request.query_params.get("id")
    if selected:
        try:
            TypeAdapter(Identifier).validate_python(selected)
        except ValidationError:
            pass
        else:
            target += f"/{selected}"
    return RedirectResponse(target, status_code=302, headers=NO_STORE)


@cache
def schema_data() -> dict:
    return {
        "actions": {
            name: {"schema": action.schema.model_json_schema(), "requires": action.requires}
            for name, action in registry().items()
            if action.scope == "item"
        },
        "ai_providers": catalog_data(),
        "non_chat_model_pattern": NON_CHAT_MODEL_PATTERN,
        "source": SourceConfig.model_json_schema(),
        "source_views": [{"id": view.value, "name": view.label} for view in SourceView],
    }


@admin_api.get("/schema")
async def schema() -> JSONResponse:
    return JSONResponse(schema_data(), headers=NO_STORE)


@admin_api.get("/config")
@admin_api.get("/config/yaml")
async def read_config(request: Request) -> JSONResponse:
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        return await asyncio.to_thread(
            config_response, request, snapshot, as_yaml=request.url.path.endswith("/yaml")
        )


@admin_api.post("/config/validate")
@admin_api.post("/config/yaml/validate")
async def validate_config_draft(request: Request) -> JSONResponse:
    snapshot = await current_snapshot(request)
    draft = await request_text(request)
    try:
        await asyncio.to_thread(
            prepare_draft, draft, snapshot, as_yaml=request.url.path.endswith("/yaml/validate")
        )
    except InvalidConfig as exc:
        raise HTTPException(
            422, redact_config(exc.issues, snapshot.known_keys), headers=NO_STORE
        ) from None
    return JSONResponse({"issues": []}, headers=NO_STORE)


@admin_api.put("/config")
@admin_api.put("/config/yaml")
async def save_config(request: Request) -> JSONResponse:
    revision = request.headers.get("if-match")
    if not revision:
        raise HTTPException(428, "请先读取配置，再保存修改", headers=NO_STORE)
    revision = revision.removeprefix("W/")
    draft = await request_text(request)
    as_yaml = request.url.path.endswith("/yaml")
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        if snapshot.document.etag != revision:
            raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE)
        try:
            document = await asyncio.to_thread(
                prepare_draft, draft, snapshot, as_yaml=as_yaml,
                saved_workflow_id=request.headers.get("x-saved-aggregation"),
            )
            if read_yaml(document.text).get("auth") != snapshot.data.get("auth"):
                require_recent(require_admin(request))
            guard_deleted_aggregations(
                snapshot.data, read_yaml(document.text),
                set(filter(None, request.headers.get("x-confirm-subscriptions", "").split(","))),
            )
            saved = await asyncio.to_thread(request.app.state.config_store.save, document, revision)
            if isinstance(saved, ConfigDocument):
                document = saved
        except InvalidConfig as exc:
            raise HTTPException(
                422, redact_config(exc.issues, snapshot.known_keys), headers=NO_STORE
            ) from None
        except StaleConfig:
            raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE) from None
        except (OSError, UnicodeError, sqlite3.Error):
            raise HTTPException(503, "无法写入配置，请检查存储状态和权限", headers=NO_STORE) from None
        result = await apply_saved_config(request)
        saved = await asyncio.to_thread(snapshot_from, request, document, snapshot.stored_keys)
        return await asyncio.to_thread(
            config_response, request, saved, as_yaml=as_yaml, application_result=result
        )


@admin_api.get("/secrets")
async def list_secrets(request: Request) -> JSONResponse:
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        names = sorted(snapshot.settings.secret_names) if snapshot.settings else []
        return JSONResponse(
            {
                "secrets": [
                    {"name": name, "set": bool(resolve_secret(name, snapshot.stored_keys))}
                    for name in names
                ],
                "providers": [
                    {"id": provider.id, "secret_name": provider.secret_name,
                     "set": any(resolve_secret(name, snapshot.stored_keys)
                                for name in provider.secret_names)}
                    for provider in snapshot.settings.ai.providers
                ] if snapshot.settings else [],
                "restart_required": pending_restart(request, snapshot),
            },
            headers=NO_STORE,
        )


@admin_api.post("/ai/models")
async def available_models(request: Request) -> JSONResponse:
    snapshot = await current_snapshot(request)
    try:
        data = request_json(await request_text(request))
        if not isinstance(data, dict):
            raise InvalidConfig(["请提供提供商 ID 或连接设置"])
        if data.get("provider_id"):
            provider = next(
                (p for p in snapshot.settings.ai.providers if p.id == data["provider_id"]), None
            ) if snapshot.settings else None
            if provider is None:
                raise HTTPException(404, "提供商不存在", headers=NO_STORE)
        else:
            draft = data.get("provider", data)
            if not isinstance(draft, dict):
                raise InvalidConfig(["提供商草稿格式无效"])
            fields = {key: value for key, value in draft.items() if key != "api_key"}
            fields.setdefault("id", fields.get("builtin_id") or "draft")
            fields.setdefault("name", fields["id"])
            provider = AIProvider.model_validate(fields)
        key = data.get("api_key")
        if key is not None and (
            not isinstance(key, str) or not key.isprintable() or not key.strip()
        ):
            raise InvalidConfig(["请输入有效的单行 API 密钥"])
        key = key or next(
            (value for name in provider.secret_names
             if (value := resolve_secret(name, snapshot.stored_keys))), None
        )
        if not key:
            raise InvalidConfig(["请填写 API 密钥，或先配置提供商密钥或环境变量"])
        async with asyncio.timeout(15):
            models = await fetch_models(request.app.state.model_http, provider, key)
    except InvalidConfig as exc:
        raise HTTPException(422, exc.issues, headers=NO_STORE) from None
    except ValidationError:
        # Never echo input values, including one-off API keys or endpoint credentials.
        raise HTTPException(422, "提供商连接设置无效或密钥未配置，请检查后重试", headers=NO_STORE) from None
    except TimeoutError:
        raise HTTPException(504, "获取模型超时（15 秒），请重试或手动添加", headers=NO_STORE) from None
    except ModelCatalogError as exc:
        raise HTTPException(502, str(exc), headers=NO_STORE) from None
    return JSONResponse(models, headers=NO_STORE)


class OptimizePromptRequest(AIReference):
    text: str = Field(min_length=1, max_length=10_000)

    @field_validator("text")
    @classmethod
    def nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


@admin_api.post("/ai/optimize-prompt")
async def optimize_prompt(request: Request) -> JSONResponse:
    try:
        draft = OptimizePromptRequest.model_validate(request_json(await request_text(request)))
    except (InvalidConfig, ValidationError):
        # Do not echo request bodies or provider errors, which can contain secrets.
        raise HTTPException(
            422, "请提供有效的提供商、模型和规则正文（1–10000 字，不能全为空白）", headers=NO_STORE
        ) from None
    snapshot = await current_snapshot(request)
    if snapshot.settings is None:
        raise HTTPException(503, "当前配置不可用", headers=NO_STORE)
    provider = next(
        (p for p in snapshot.settings.ai.providers if p.id == draft.provider), None
    )
    if provider is None or draft.model not in {model.id for model in provider.models}:
        raise HTTPException(422, "提供商或模型未注册，请先保存 AI 配置", headers=NO_STORE)
    if not supports_chat(draft.model):
        raise HTTPException(422, "请选择支持对话生成的模型，不能使用专用决策等模型", headers=NO_STORE)
    credentials = {
        name: value for name in provider.secret_names
        if (value := resolve_secret(name, snapshot.stored_keys))
    }
    if not credentials:
        raise HTTPException(422, "提供商密钥未配置，请先保存密钥", headers=NO_STORE)
    store = request.app.state.ai_usage_store
    if store is None:
        raise HTTPException(503, "AI 计量服务暂不可用", headers=NO_STORE)
    user = require_admin(request)
    try:
        async with asyncio.timeout(PROMPT_OPTIMIZE_TIMEOUT) as timeout:
            with usage_scope(
                store, actor_kind="user" if user["user_id"] else "system",
                user_id=user["user_id"], kind="prompt_assist", deadline=timeout.when(),
            ):
                text = await AIClients(credentials, usage_store=store).optimize_prompt(
                    ResolvedAI(provider, draft.model), draft.text,
                )
    except Exception as exc:
        # SDK timeout subclasses vary by provider; never expose their raw messages.
        if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
            raise HTTPException(504, "AI 优化超时（20 秒），请重试或更换模型", headers=NO_STORE) from None
        raise HTTPException(
            502, "AI 优化失败，模型未返回有效结果；请重试或更换模型", headers=NO_STORE
        ) from None
    return JSONResponse({"text": text}, headers=NO_STORE)


async def workflow_store(workflow_id: str, request: Request):
    async with request.app.state.state_lock:
        if workflow_id not in request.app.state.workflows:
            raise HTTPException(404, "工作流不存在", headers=NO_STORE)
        poller = request.app.state.pollers.get(workflow_id)
    if poller is None:
        raise HTTPException(503, "工作流状态不可用", headers=NO_STORE)
    return poller.store


@admin_api.get("/workflows/{workflow_id}/sources")
async def workflow_source_status(workflow_id: str, request: Request) -> JSONResponse:
    from .full_text_detection import current_status

    store = await workflow_store(workflow_id, request)
    async with request.app.state.state_lock:
        workflow = request.app.state.workflows.get(workflow_id)
    if workflow is None:
        raise HTTPException(404, "工作流不存在", headers=NO_STORE)
    sources = []
    try:
        for source in workflow.sources:
            saved = await asyncio.to_thread(store.full_text_status, source.key)
            sources.append({
                "source_key": source.key, "url": str(source.url), "id": source.id,
                "full_text": source.full_text.value,
                "full_text_status": current_status(source, saved),
            })
    except sqlite3.Error:
        raise HTTPException(503, "无法读取来源状态", headers=NO_STORE) from None
    return JSONResponse({"sources": sources}, headers=NO_STORE)


@admin_api.get("/workflows/{workflow_id}/runs")
async def workflow_runs(
    workflow_id: str,
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> JSONResponse:
    store = await workflow_store(workflow_id, request)
    try:
        data = await asyncio.to_thread(store.runs, limit, offset)
    except sqlite3.Error:
        raise HTTPException(503, "无法读取运行记录", headers=NO_STORE) from None
    return JSONResponse(data, headers=NO_STORE)


@admin_api.get("/workflows/{workflow_id}/runs/{run_id}")
async def workflow_run_detail(workflow_id: str, run_id: str, request: Request) -> JSONResponse:
    store = await workflow_store(workflow_id, request)
    try:
        data = await asyncio.to_thread(store.run_detail, run_id)
    except sqlite3.Error:
        raise HTTPException(503, "无法读取运行记录", headers=NO_STORE) from None
    if data is None:
        raise HTTPException(404, "运行记录不存在或已清理", headers=NO_STORE)
    return JSONResponse(data, headers=NO_STORE)


@admin_api.get("/workflows/{workflow_id}/feed-url")
async def workflow_feed_url(workflow_id: str, request: Request) -> JSONResponse:
    snapshot = await current_snapshot(request)
    if snapshot.settings is None:
        raise HTTPException(503, "当前配置不可用", headers=NO_STORE)
    workflow = next(
        (item for item in snapshot.settings.workflows if item.id == workflow_id), None
    )
    if workflow is None:
        raise HTTPException(404, headers=NO_STORE)

    url = str(request.url_for("feed", workflow_id=workflow_id))
    if workflow.token_env:
        secret = resolve_secret(workflow.token_env, snapshot.stored_keys)
        if not secret:
            raise HTTPException(503, "订阅令牌不可用", headers=NO_STORE)
        url = f"{url}?{urlencode({'token': secret})}"
    return JSONResponse({"url": url}, headers=NO_STORE)


@admin_api.put("/secrets/{name}")
async def write_secret(name: str, request: Request) -> JSONResponse:
    draft = await request_text(request)
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        try:
            data = request_json(draft)
            value = data.get("value") if isinstance(data, dict) else None
            if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
                raise InvalidConfig(["请填写有效的密钥值"])
            deferred = data.get("defer_apply") is True
            provider_draft = data.get("provider")
            if deferred:
                # The provider editor stages keys before saving/applying its full config.
                # Keep the active clients on their previous keys until that save succeeds.
                provider = AIProvider.model_validate(provider_draft)
                if name != provider.secret_name:
                    raise InvalidConfig(["提供商密钥名称不匹配"])
                revision = request.headers.get("if-match", "").removeprefix("W/")
                if revision != snapshot.document.etag:
                    raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE)
            elif snapshot.settings is None or name not in snapshot.settings.secret_names:
                raise HTTPException(404, "先保存引用此变量名的配置", headers=NO_STORE)
            await asyncio.to_thread(request.app.state.secret_store.write, name, value)
        except (InvalidConfig, ValueError, ValidationError):
            raise HTTPException(422, ["请填写有效的密钥值"], headers=NO_STORE) from None
        except OSError:
            raise HTTPException(503, "无法写入密钥存储", headers=NO_STORE) from None
        result = (
            {"applied": False, "deferred": True}
            if deferred else await apply_saved_config(request)
        )
        updated = await asyncio.to_thread(
            snapshot_from, request, snapshot.document, {**snapshot.stored_keys, name: value}
        )
        return JSONResponse(
            {
                "name": name,
                "set": True,
                "restart_required": pending_restart(request, updated),
                **result,
            },
            headers=NO_STORE,
        )


router.include_router(admin_api)

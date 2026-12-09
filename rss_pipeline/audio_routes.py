"""Public playback; explicit authenticated writes; revocable read-only podcast RSS."""

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from .audio import ACTIVE_STATES, DAY, narration_omissions
from .audio_media import MEDIA_HEADERS, LeasedFileResponse
from .auth import require_admin
from .config import Identifier, StrictModel
from .entry_visibility import active_source_keys, entry_is_visible
from .items import xml_text
from .store import Store

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ET.register_namespace("itunes", ITUNES_NS)
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
router = APIRouter()


def require_audio_write(request: Request) -> None:
    """T-88 approval override: T-68 gates writes until T-96 ships.

    This is deliberately one replaceable permission check, not a fabricated
    reader identity or a principal derived from an administrative token.
    """
    require_admin(request)


protected = APIRouter(prefix="/reader/api/audio", dependencies=[Depends(require_audio_write)])


class GenerateRequest(StrictModel):
    workflow_id: Identifier
    guid: str = Field(min_length=1, max_length=4096)
    confirm_omissions: bool = False


class LibraryRequest(StrictModel):
    present: bool = True
    pinned: bool = False


class ProgressRequest(StrictModel):
    position: float = Field(ge=0, le=86400, allow_inf_nan=False)
    completed: bool = False
    version: int = Field(ge=0)


class QueueRequest(StrictModel):
    items: list[str] = Field(max_length=100)
    auto_next: bool = True
    version: int = Field(ge=0)


def service(request: Request):
    audio = request.app.state.audio
    if audio is None:
        raise HTTPException(503, "音频服务暂时不可用", headers=NO_STORE)
    return audio


def _can_publish(request, asset):
    state = request.app.state
    workflow = state.workflows.get(asset["workflow_id"])
    if not (workflow and not workflow.token_env and any(
        sub.workflow_id == workflow.id for sub in state.subscriptions
    )):
        return False
    source_key = service(request).store.source_keys(asset["id"]).get(
        (workflow.id, asset["guid"]),
    )
    from types import SimpleNamespace

    entry = SimpleNamespace(source_key=source_key, item=SimpleNamespace(link=asset["link"]))
    return entry_is_visible(
        workflow, entry, active_source_keys(workflow, state.subscriptions),
        Store(service(request).store.database, workflow.id).historical_source_keys(),
    )


def readable_asset(request: Request, asset_id: str) -> dict:
    asset = service(request).store.asset(asset_id)
    if asset is None:
        raise HTTPException(404, headers=NO_STORE)
    workflow = request.app.state.workflows.get(asset["workflow_id"])
    if not workflow:
        raise HTTPException(404, headers=NO_STORE)
    if not _can_publish(request, asset):
        try:
            require_admin(request)
        except HTTPException:
            raise HTTPException(404, headers=NO_STORE) from None
    return asset


def _safe_error(exc: ValueError):
    details = {
        "tts_not_configured": "请先在 AI 配置中保存 TTS 模型和密钥。",
        "empty_body": "这条内容没有可朗读的正文。",
        "article_too_long": "正文超过单篇朗读上限（30000 字符），请先缩短内容。",
        "queue_full": "生成队列已满，请稍后重试。",
        "storage_full": "音频存储已满，请清理或扩容后重试。",
        "encoder_unavailable": "音频编码器尚未安装，请联系管理员。",
    }
    key = str(exc)
    raise HTTPException(429 if key == "queue_full" else 507 if key == "storage_full" else 422,
                        details.get(key, "暂时无法创建朗读，请重试。"), headers=NO_STORE) from None


@router.get("/reader/api/audio")
async def catalog(request: Request):
    try:
        require_admin(request)
        authenticated = True
    except HTTPException:
        authenticated = False
    return JSONResponse({"assets": await service(request).catalog(),
                         "authenticated": authenticated}, headers=NO_STORE)


@protected.post("/jobs")
async def generate(value: GenerateRequest, request: Request):
    state = request.app.state
    async with state.state_lock:
        poller = state.pollers.get(value.workflow_id)
    item = await asyncio.to_thread(poller.store.published_item, value.guid) if poller else None
    if item is None:
        raise HTTPException(404, headers=NO_STORE)
    if item.audio:
        await service(request).catalog()
        raise HTTPException(409, "此条已有原声音频，请直接播放。", headers=NO_STORE)
    if narration_omissions(item) and not value.confirm_omissions:
        raise HTTPException(409, detail={"code": "confirm_omissions",
                                        "message": "未朗读代码和复杂表格。确认只朗读其余正文？"},
                            headers=NO_STORE)
    try:
        asset = await service(request).request(value.workflow_id, item)
    except ValueError as exc:
        _safe_error(exc)
    return JSONResponse(asset, status_code=202 if asset["state"] in ACTIVE_STATES else 200,
                        headers=NO_STORE)


@protected.post("/assets/{asset_id}/retry")
async def retry(asset_id: str, request: Request):
    asset = readable_asset(request, asset_id)
    try:
        if asset["kind"] == "tts":
            await service(request).retry(asset_id)
        else:
            if (not service(request).store.in_library(asset_id)
                    or not service(request).store.library()["feed_enabled"]):
                raise HTTPException(409, "请先加入听单并启用私有订阅。", headers=NO_STORE)
            service(request).schedule(asset_id, lambda: service(request).snapshot(asset_id))
    except ValueError as exc:
        _safe_error(exc)
    return JSONResponse(service(request).public_asset(service(request).store.asset(asset_id)),
                        headers=NO_STORE)


@protected.post("/assets/{asset_id}/cancel")
async def cancel(asset_id: str, request: Request):
    readable_asset(request, asset_id)
    await service(request).cancel(asset_id)
    return JSONResponse({"cancelled": True}, headers=NO_STORE)


@router.api_route("/reader/api/audio/assets/{asset_id}/media", methods=["GET", "HEAD"])
async def media(asset_id: str, request: Request):
    audio = service(request)
    asset = await asyncio.to_thread(readable_asset, request, asset_id)
    await asyncio.to_thread(audio.store.update_asset, asset_id, last_access=time.time())
    if path := audio.acquire_file(asset):
        return LeasedFileResponse(path, lambda: audio.release_file(asset_id),
                                  media_type=asset["mime"], headers=MEDIA_HEADERS)
    if asset["kind"] == "native":
        return await audio.media.proxy(asset["upstream"], request, max_bytes=audio.native_max_bytes)
    raise HTTPException(404, "音频尚未就绪或已过期", headers=NO_STORE)


@router.api_route("/reader/api/audio/assets/{asset_id}/artwork", methods=["GET", "HEAD"])
async def artwork(asset_id: str, request: Request):
    asset = readable_asset(request, asset_id)
    url = json.loads(asset["metadata"]).get("image_url")
    if not url:
        raise HTTPException(404, headers=NO_STORE)
    return await service(request).media.proxy(url, request, image=True)


@router.get("/reader/api/audio/assets/{asset_id}/article")
async def audio_article(asset_id: str, request: Request):
    from .app import _merge_content

    asset = readable_asset(request, asset_id)
    poller = request.app.state.pollers.get(asset["workflow_id"])
    item = await asyncio.to_thread(poller.store.published_item, asset["guid"]) if poller else None
    if item is None:
        raise HTTPException(404, headers=NO_STORE)
    return JSONResponse({
        "html": _merge_content(item) if item.artifacts else item.body,
        "video": item.video.model_dump(mode="json") if item.video else None,
    }, headers=NO_STORE)


@protected.get("/library")
async def library(request: Request):
    data = await asyncio.to_thread(service(request).store.library)
    data["storage_warning"] = await asyncio.to_thread(service(request).storage_bytes) >= service(request).soft_bytes
    return JSONResponse(data, headers=NO_STORE)


@protected.put("/library/{asset_id}")
async def set_library(asset_id: str, value: LibraryRequest, request: Request):
    asset = readable_asset(request, asset_id)
    await asyncio.to_thread(service(request).store.set_library, asset_id, value.present, value.pinned)
    if not value.present and asset["kind"] == "native":
        await service(request).cancel(asset_id)
    await asyncio.to_thread(service(request).store.sync_episodes)
    service(request).prepare_snapshots()
    data = await asyncio.to_thread(service(request).store.library)
    return JSONResponse({"saved": True, "queue": data["queue"], "queue_version": data["queue_version"]},
                        headers=NO_STORE)


@protected.put("/progress/{asset_id}")
async def save_progress(asset_id: str, value: ProgressRequest, request: Request):
    asset = readable_asset(request, asset_id)
    position = min(value.position, asset["duration"]) if asset["duration"] else value.position
    ok = await asyncio.to_thread(service(request).store.save_progress, asset_id, position,
                                 value.completed, value.version)
    if not ok:
        raise HTTPException(409, "播放记录已在另一会话更新", headers=NO_STORE)
    return JSONResponse({"version": value.version + 1}, headers=NO_STORE)


@protected.put("/queue")
async def save_queue(value: QueueRequest, request: Request):
    items = list(dict.fromkeys(value.items))
    for asset_id in items:
        readable_asset(request, asset_id)
    ok = await asyncio.to_thread(service(request).store.save_queue, items, value.auto_next, value.version)
    if not ok:
        raise HTTPException(409, "队列已在另一会话更新", headers=NO_STORE)
    return JSONResponse({"version": value.version + 1}, headers=NO_STORE)


@protected.post("/subscription")
async def create_subscription(request: Request):
    token = await asyncio.to_thread(service(request).store.rotate_token)
    await asyncio.to_thread(service(request).store.sync_episodes)
    service(request).prepare_snapshots()
    return JSONResponse({"url": str(request.url_for("podcast_feed", token=token)),
                         "enabled": True}, headers=NO_STORE)


@protected.delete("/subscription")
async def revoke_subscription(request: Request):
    await asyncio.to_thread(service(request).store.revoke_token)
    for asset_id in list(service(request).tasks):
        asset = service(request).store.asset(asset_id)
        if asset and asset["kind"] == "native":
            await service(request).cancel(asset_id)
    await asyncio.to_thread(service(request).store.sync_episodes)
    return JSONResponse({"enabled": False}, headers=NO_STORE)


def _token_access(request, token):
    if not service(request).store.valid_token(token):
        raise HTTPException(404, headers=NO_STORE)


def feed_assets(request):
    audio = service(request)
    audio.store.sync_episodes()
    result = []
    for entry in audio.store.library()["entries"][:100]:
        asset = audio.store.asset(entry["asset_id"])
        if (asset and _can_publish(request, asset) and audio.file(asset)
                and (entry["pinned"] or entry["added_at"] >= time.time() - 90 * DAY)):
            result.append((asset, audio.store.episode(asset["id"])))
    return result


@router.api_route("/podcast/p/{token}/feed.xml", methods=["GET", "HEAD"], name="podcast_feed")
async def podcast_feed(token: str, request: Request):
    _token_access(request, token)
    assets = await asyncio.to_thread(feed_assets, request)
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "我的听单 · 漫读"
    ET.SubElement(channel, "description").text = "原声播客与 AI 朗读。仅包含已加入听单的就绪音频。"
    ET.SubElement(channel, "link").text = str(request.base_url) + "reader"
    ET.SubElement(channel, "language").text = "zh-cn"
    ET.SubElement(channel, "ttl").text = "15"
    ET.SubElement(channel, f"{{{ITUNES_NS}}}block").text = "yes"
    metadata_values = [json.loads(asset["metadata"]) for asset, _ in assets]
    if any(metadata.get("explicit") is True for metadata in metadata_values):
        ET.SubElement(channel, f"{{{ITUNES_NS}}}explicit").text = "true"
    elif metadata_values and all(metadata.get("explicit") is False for metadata in metadata_values):
        ET.SubElement(channel, f"{{{ITUNES_NS}}}explicit").text = "false"
    for asset, entry in assets:
        element = ET.SubElement(channel, "item")
        ET.SubElement(element, "title").text = xml_text(asset["title"])
        ET.SubElement(element, "guid", isPermaLink="false").text = "urn:rss-audio:" + asset["id"]
        ET.SubElement(element, "pubDate").text = format_datetime(
            datetime.fromtimestamp(entry["released_at"], UTC), usegmt=True,
        )
        ET.SubElement(element, "description").text = xml_text(
            ("AI 朗读" if asset["kind"] == "tts" else "原声") + " · " + asset["source"]
            + (" · 原文发布于 " + asset["published"] if asset["published"] else ""),
        )
        if asset["link"]:
            ET.SubElement(element, "link").text = xml_text(asset["link"])
        ET.SubElement(element, "enclosure", {
            "url": str(request.url_for("podcast_media", token=token, asset_id=asset["id"],
                                       extension=audio_extension(asset["mime"]))),
            "length": str(service(request).file(asset).stat().st_size), "type": asset["mime"],
        })
        ET.SubElement(element, f"{{{ITUNES_NS}}}duration").text = str(round(asset["duration"]))
        metadata = json.loads(asset["metadata"])
        for field, tag in (("author", "author"), ("season", "season"), ("episode", "episode"),
                           ("episode_type", "episodeType"), ("explicit", "explicit")):
            if metadata.get(field) is not None:
                value = str(metadata[field])
                ET.SubElement(element, f"{{{ITUNES_NS}}}{tag}").text = xml_text(
                    value.lower() if field == "explicit" else value,
                )
    body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    etag = '"' + hashlib.sha256(body).hexdigest() + '"'
    headers = {**NO_STORE, "Cache-Control": "private, no-cache", "ETag": etag}
    if assets:
        headers["Last-Modified"] = format_datetime(datetime.fromtimestamp(
            max(entry["released_at"] for _, entry in assets), UTC,
        ), usegmt=True)
    if any(value.strip().removeprefix("W/") in {etag, "*"}
           for value in request.headers.get("if-none-match", "").split(",")):
        return Response(status_code=304, headers=headers)
    headers["Content-Length"] = str(len(body))
    return Response(content=body if request.method == "GET" else b"",
                    media_type="application/rss+xml", headers=headers)


def audio_extension(mime: str) -> str:
    return {"audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/wav": "wav",
            "audio/flac": "flac", "audio/aac": "aac", "audio/webm": "webm"}.get(mime, "audio")


@router.api_route("/podcast/p/{token}/episodes/{asset_id}.{extension}", methods=["GET", "HEAD"],
                  name="podcast_media")
async def podcast_media(token: str, asset_id: str, extension: str, request: Request):
    _token_access(request, token)
    audio = service(request)
    await asyncio.to_thread(audio.store.sync_episodes)
    episode = audio.store.episode(asset_id)
    asset = audio.store.asset(asset_id)
    if not (episode and asset and extension == audio_extension(asset["mime"])
            and _can_publish(request, asset) and audio.file(asset)
            and (episode["retired_at"] is None or episode["retired_at"] >= time.time() - 7 * DAY)):
        raise HTTPException(404, headers=NO_STORE)
    await asyncio.to_thread(service(request).store.update_asset, asset_id, last_access=time.time())
    path = audio.acquire_file(asset)
    if path is None:
        raise HTTPException(404, headers=NO_STORE)
    return LeasedFileResponse(path, lambda: audio.release_file(asset_id),
                              media_type=asset["mime"], headers=MEDIA_HEADERS)


router.include_router(protected)

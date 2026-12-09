"""Reader subscriptions use the existing workflow, store and scheduler pipeline."""

import asyncio
import sqlite3
from copy import deepcopy
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from .actions.full_text import _extract_html
from .auth import principal, require_admin
from .config import Config, SourceConfig, SourceView, StrictModel, public_source_id
from .config_file import ConfigDocument, InvalidConfig, StaleConfig, dump_yaml
from .config_secrets import redact_config
from .entry_visibility import active_source_keys
from .items import parse_source_feed, plain_text
from .migration import migrate_reader_subscriptions
from .network import MAX_FEED_BYTES

NO_STORE = {"Cache-Control": "no-store"}
router = APIRouter()
protected = APIRouter(prefix="/reader/api/settings", dependencies=[Depends(require_admin)])


def sync_aggregate_subscriptions(previous: dict, draft: dict, saved_workflow_id=None) -> dict:
    """Synchronize changed/explicitly saved aggregates, preserving deleted entries."""
    previous = migrate_reader_subscriptions(previous) or previous
    normalized = deepcopy(draft)
    if "subscriptions" not in normalized:
        normalized["subscriptions"] = deepcopy(previous.get("subscriptions", []))
    old_workflows = {w.get("id"): w for w in previous.get("workflows", [])}
    old_subscriptions = {s.get("workflow_id"): s for s in previous.get("subscriptions", [])}
    subscriptions = normalized["subscriptions"]
    for workflow in normalized.get("workflows", []):
        if workflow.get("kind", "aggregation") == "direct":
            continue
        identifier = workflow.get("id")
        if not identifier:
            continue
        subscription = next((s for s in subscriptions if s.get("workflow_id") == identifier), None)
        changed = old_workflows.get(identifier) != workflow or saved_workflow_id == identifier
        if not changed:
            # Advanced YAML can edit either side of the shared display values.
            if subscription and old_subscriptions.get(identifier) != subscription:
                workflow.update(title=subscription["title"], view=subscription.get("view", "article"))
            continue
        if subscription is None:
            candidate = identifier
            while any(s.get("id") == candidate for s in subscriptions):
                candidate = "sub-" + uuid4().hex[:16]
            subscription = {"id": candidate, "workflow_id": identifier, "enabled": True,
                            "kind": "aggregation"}
            subscriptions.append(subscription)
        subscription.update(title=workflow.get("title") or identifier,
                            view=workflow.get("view", "article"))
    return normalized


def guard_deleted_aggregations(previous: dict, draft: dict, confirmed_ids: set[str]) -> None:
    current_ids = {w.get("id") for w in draft.get("workflows", [])}
    deleted = {w.get("id") for w in previous.get("workflows", [])
               if w.get("kind", "aggregation") == "aggregation"} - current_ids
    affected = {s["id"] for s in previous.get("subscriptions", []) if s["workflow_id"] in deleted}
    if affected != confirmed_ids and affected:
        raise InvalidConfig(["删除聚合会使关联订阅失效，请重新确认受影响的订阅后删除"])


def subscription_status(subscription, workflows, pollers) -> str:
    workflow = workflows.get(subscription.workflow_id)
    if workflow is None:
        return "invalid"
    if not subscription.enabled or not workflow.enabled:
        return "paused"
    poller = pollers.get(workflow.id)
    if poller is None or not poller.store.initialized():
        return "preparing"
    return "ready"


def subscription_data(request: Request, subscriptions, workflows, pollers, *, private=False):
    result = []
    for subscription in subscriptions:
        workflow = workflows.get(subscription.workflow_id)
        poller = pollers.get(subscription.workflow_id)
        images = poller.store.source_images() if poller else {}
        value = subscription.model_dump(mode="json")
        value.update(
            url=str(request.url_for("feed", workflow_id=subscription.workflow_id)),
            status=subscription_status(subscription, workflows, pollers),
            source_ids=[public_source_id(workflow.id, source.key) for source in workflow.sources]
            if workflow else [],
            source_images={
                public_source_id(workflow.id, source.key): images[source.key]
                for source in workflow.sources
                if source.key in images
            } if workflow else {},
        )
        if private:
            value["source_url"] = str(workflow.sources[0].url) if (
                workflow and workflow.kind == "direct") else None
        result.append(value)
    return result


@router.get("/reader/api/subscriptions")
async def public_subscriptions(request: Request):
    async with request.app.state.state_lock:
        state = request.app.state
        subscriptions, workflows, pollers = state.subscriptions, state.workflows, state.pollers
    try:
        values = await asyncio.to_thread(
            subscription_data, request, subscriptions, workflows, pollers,
        )
    except Exception:
        raise HTTPException(503, "暂时无法读取订阅", headers=NO_STORE) from None
    # Only navigation identity, presentation and update state are public.
    for value in values:
        value.pop("enabled", None)
    return JSONResponse({"subscriptions": values}, headers=NO_STORE)


def _view_count_entries(subscriptions, workflows, pollers):
    """Return the published entry identities used by each reader view.

    This deliberately reads the local entry index instead of rendering or
    fetching any feed XML.  The keep-latest and active-source rules mirror the
    public feed endpoint, so a count is for the same window the reader opens.
    """
    views = {view.value: {} for view in SourceView}
    seen = {view: set() for view in views}
    for subscription in subscriptions:
        workflow = workflows.get(subscription.workflow_id)
        poller = pollers.get(subscription.workflow_id)
        if workflow is None or poller is None:
            continue
        view = subscription.view.value
        for entry in poller.store.latest_entries(
            workflow.keep_latest, active_source_keys(workflow, subscriptions),
        ):
            effective = "article" if view == "video" and not entry.item.video else view
            identity = (workflow.id, entry.item.guid)
            if identity in seen[effective]:
                continue
            seen[effective].add(identity)
            views[effective][identity] = {
                "feed_id": workflow.id,
                "guid": entry.item.guid,
            }
    return views


@router.get("/reader/api/view-counts")
async def public_view_counts(request: Request):
    user = principal(request, optional=True)
    async with request.app.state.state_lock:
        subscriptions = request.app.state.subscriptions
        workflows = request.app.state.workflows
        pollers = request.app.state.pollers
        audio = getattr(request.app.state, "audio", None)
    try:
        entries = await asyncio.to_thread(_view_count_entries, subscriptions, workflows, pollers)
        reads = set()
        server_read = bool(user and user.get("kind") == "user")
        if server_read:
            read_store = getattr(request.app.state, "read_state_store", None)
            if read_store is None:
                raise HTTPException(503, "已读计数暂不可用", headers=NO_STORE)
            reads = await asyncio.to_thread(read_store.read_keys, user["user_id"])
        result = {}
        for view, values in entries.items():
            records = list(values.values())
            if server_read:
                unread = sum((record["feed_id"], record["guid"]) not in reads for record in records)
            else:
                unread = None
            result[view] = {
                "total": len(records), "unread": unread, "entries": records,
            }
        if audio is not None:
            assets = await audio.catalog()
            podcast_workflows = {
                sub.workflow_id for sub in subscriptions if sub.view == SourceView.PODCAST
            }
            podcast_assets = [asset for asset in assets
                              if asset["workflow_id"] in podcast_workflows]
            records_by_identity = {
                (record["feed_id"], record["guid"]): record
                for record in result[SourceView.PODCAST.value]["entries"]
            }
            for asset in podcast_assets:
                records_by_identity.setdefault(
                    (asset["workflow_id"], asset["guid"]),
                    {"feed_id": asset["workflow_id"], "guid": asset["guid"]},
                )
            records = list(records_by_identity.values())
            if server_read:
                unread = sum((record["feed_id"], record["guid"]) not in reads for record in records)
            else:
                unread = None
            result[SourceView.PODCAST.value] = {
                "total": len(records), "unread": unread, "entries": records,
                "assets": [{key: asset[key] for key in (
                    "id", "workflow_id", "guid", "kind", "created_at", "state",
                )} for asset in podcast_assets],
            }
        return JSONResponse({"views": result, "server_read": server_read}, headers=NO_STORE)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "视图计数暂不可用", headers=NO_STORE) from None


async def protected_response(request, snapshot, result=None):
    state = request.app.state
    workflows = {w.id: w for w in snapshot.settings.workflows}
    values = await asyncio.to_thread(
        subscription_data, request, snapshot.settings.subscriptions, workflows,
        state.pollers, private=True,
    )
    return JSONResponse(
        {"subscriptions": redact_config(values, snapshot.known_keys), **(result or {})},
        headers={**NO_STORE, "ETag": snapshot.document.etag},
    )


@protected.get("/subscriptions")
async def read_subscriptions(request: Request):
    from .admin import current_snapshot

    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        if snapshot.settings is None:
            raise HTTPException(422, "请先修复配置", headers=NO_STORE)
        return await protected_response(request, snapshot)


class AddSubscription(StrictModel):
    url: str = Field(min_length=1, max_length=4096)
    title: str = Field(min_length=1, max_length=300)
    view: SourceView


class EditSubscription(StrictModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    view: SourceView | None = None
    enabled: bool | None = None


async def subscription_write(request: Request, identifier=None):
    from .admin import (
        apply_saved_config,
        current_snapshot,
        request_json,
        request_text,
        snapshot_from,
    )

    revision = request.headers.get("if-match", "").removeprefix("W/")
    if not revision:
        raise HTTPException(428, "请先读取订阅再保存", headers=NO_STORE)
    try:
        body = request_json(await request_text(request)) if request.method != "DELETE" else {}
    except InvalidConfig:
        raise HTTPException(422, "请求格式有误，请重试", headers=NO_STORE) from None
    async with request.app.state.config_lock:
        snapshot = await current_snapshot(request)
        if snapshot.document.etag != revision:
            raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE)
        if snapshot.settings is None:
            raise HTTPException(422, "请先修复配置", headers=NO_STORE)
        data = deepcopy(snapshot.data)
        data.setdefault("subscriptions", [])
        try:
            if identifier is None:
                values = AddSubscription.model_validate(body)
                source = SourceConfig(url=values.url, view=values.view)
                identifier = "direct-" + uuid4().hex[:16]
                data["workflows"].append({
                    "id": identifier, "title": values.title, "view": values.view.value,
                    "kind": "direct", "enabled": True, "interval": "30m", "actions": [],
                    "sources": [source.model_dump(mode="json", exclude_defaults=True)],
                })
                data["subscriptions"].append({
                    "id": identifier, "workflow_id": identifier, "title": values.title,
                    "view": values.view.value, "enabled": True, "kind": "direct",
                })
            else:
                subscription = next((s for s in data["subscriptions"] if s["id"] == identifier), None)
                if subscription is None:
                    raise HTTPException(404, "订阅不存在", headers=NO_STORE)
                workflow = next((w for w in data["workflows"]
                                 if w["id"] == subscription["workflow_id"]), None)
                if request.method == "DELETE":
                    data["subscriptions"].remove(subscription)
                    if workflow and workflow.get("kind") == "direct":
                        data["workflows"].remove(workflow)
                else:
                    values = EditSubscription.model_validate(body).model_dump(
                        mode="json", exclude_none=True,
                    )
                    subscription.update(values)
                    if workflow:
                        workflow.update({key: value for key, value in values.items()
                                         if key in {"title", "view"}})
                        if workflow.get("kind") == "direct":
                            if "enabled" in values:
                                workflow["enabled"] = values["enabled"]
                            if "view" in values:
                                workflow["sources"][0]["view"] = values["view"]
            Config.model_validate(data)
            document = ConfigDocument(dump_yaml(data))
            saved = await asyncio.to_thread(request.app.state.config_store.save, document, revision)
            if isinstance(saved, ConfigDocument):
                document = saved
        except (ValidationError, InvalidConfig):
            raise HTTPException(422, "订阅字段无效，请检查 RSS 地址、标题和阅读样式", headers=NO_STORE) from None
        except StaleConfig:
            raise HTTPException(412, "配置已被修改，请重新读取后再保存", headers=NO_STORE) from None
        except (OSError, UnicodeError, sqlite3.Error):
            raise HTTPException(503, "无法保存订阅，请重试", headers=NO_STORE) from None
        result = await apply_saved_config(request)
        saved = await asyncio.to_thread(snapshot_from, request, document, snapshot.stored_keys)
        return await protected_response(request, saved, result)


@protected.post("/subscriptions")
async def add_subscription(request: Request):
    return await subscription_write(request)


@protected.patch("/subscriptions/{identifier}")
async def edit_subscription(identifier: str, request: Request):
    return await subscription_write(request, identifier)


@protected.delete("/subscriptions/{identifier}")
async def delete_subscription(identifier: str, request: Request):
    return await subscription_write(request, identifier)


class InspectFeed(StrictModel):
    url: str = Field(min_length=1, max_length=4096)
    sample_full_text: bool = False


async def sample_full_text(items, fetcher) -> dict:
    samples = []
    for item in items[:3]:
        if not item.link:
            continue
        try:
            reply = await fetcher.get(item.link, max_bytes=2 << 20)
            if reply.status != 200:
                continue
            extracted = await asyncio.to_thread(_extract_html, reply.body, reply.url)
            rss_chars = len(plain_text(item.content or item.summary))
            extracted_chars = len(plain_text(extracted or ""))
            # Short original posts/images/releases are not evidence of truncation.
            if extracted_chars < 300:
                continue
            truncated = plain_text(item.content or item.summary).rstrip().endswith(("…", "..."))
            decision = (extracted_chars >= max(rss_chars * 1.6, rss_chars + 250))
            samples.append((rss_chars, extracted_chars, decision or (
                truncated and extracted_chars >= rss_chars + 150)))
        except Exception:
            continue
    if not samples:
        return {"decision": None, "status": "unknown", "samples": 0,
                "rss_chars": 0, "extracted_chars": 0}
    decision = sum(s[2] for s in samples) > len(samples) / 2
    return {"decision": decision, "status": "enabled" if decision else "disabled",
            "samples": len(samples), "rss_chars": round(sum(s[0] for s in samples) / len(samples)),
            "extracted_chars": round(sum(s[1] for s in samples) / len(samples))}


@protected.post("/inspect")
async def inspect_feed(request: Request):
    from .admin import request_json, request_text

    try:
        values = InspectFeed.model_validate(request_json(await request_text(request)))
        source = SourceConfig(url=values.url)
        async with asyncio.timeout(35):
            reply = await request.app.state.public_fetcher.get(
                str(source.url), max_bytes=MAX_FEED_BYTES,
            )
            if reply.status != 200:
                raise ValueError("feed unavailable")
            parsed = await asyncio.to_thread(parse_source_feed, reply.body, source, reply.url)
            evidence = await sample_full_text(parsed.items, request.app.state.public_fetcher) if (
                values.sample_full_text) else None
    except (ValidationError, InvalidConfig):
        raise HTTPException(422, "请输入有效的 RSS 地址", headers=NO_STORE) from None
    except Exception:
        raise HTTPException(502, "无法读取 RSS，请检查地址或稍后重试", headers=NO_STORE) from None
    return JSONResponse({"title": parsed.title or "", "full_text": evidence}, headers=NO_STORE)


router.include_router(protected)

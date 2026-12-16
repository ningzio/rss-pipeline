"""Reader navigation counts, without loading or serializing article bodies."""

import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .audio import native_id
from .auth import fail, principal, require_reader_subject
from .config import SourceView
from .entry_visibility import active_source_keys, entry_is_visible
from .video_embeds import video_file_url

router = APIRouter()
HEADERS = {"Cache-Control": "no-store", "Vary": "Cookie, Authorization"}


def _visible(workflow, row, keys):
    return entry_is_visible(workflow, SimpleNamespace(
        source_key=row["source_key"], item=SimpleNamespace(link=row["link"] or ""),
    ), keys)


def _counts(subscriptions, workflows, pollers, read_store, subject, owner):
    # Keep exactly the public RSS window: membership before LIMIT, legacy link
    # recovery after it. Project only identity/media fields out of stored JSON.
    views = {view.value: {} for view in SourceView}
    subscribed = {sub.workflow_id: sub for sub in subscriptions}
    public = {key: wf for key, wf in workflows.items()
              if key in subscribed and not wf.token_env}
    for workflow_id, workflow in public.items():
        poller = pollers.get(workflow_id)
        if poller is None:
            raise sqlite3.OperationalError("Workflow state unavailable")
        keys = active_source_keys(workflow, subscriptions)
        membership = "e.source_key IS NULL"
        if keys:
            membership += " OR e.source_key IN (" + ",".join("?" for _ in keys) + ")"
        with closing(poller.store.database.connect()) as db:
            rows = db.execute(
                "SELECT e.guid, e.source_key, json_extract(e.item,'$.published') AS published, "
                "json_extract(e.item,'$.link') AS link, "
                "json_extract(e.item,'$.video') AS video, "
                "json_extract(e.item,'$.enclosures') AS enclosures, "
                "json_array_length(e.item,'$.audio') AS audio "
                "FROM entries e WHERE e.workflow_id=? AND e.state='published' AND ("
                + membership + ") ORDER BY e.sort_date DESC,e.id DESC LIMIT ?",
                (workflow_id, *sorted(keys), workflow.keep_latest),
            ).fetchall()
        for row in rows:
            if not _visible(workflow, row, keys):
                continue
            view = subscribed[workflow_id].view.value
            if view == "video" and not (row["video"] or any(
                video_file_url(enclosure["url"])
                for enclosure in json.loads(row["enclosures"] or "[]")
            )):
                view = "article"
            identity = (workflow_id, row["guid"])
            views[view][identity] = {"published": row["published"], **({"podcast_item": True} if view == "podcast" else {})}
            # The audio catalog projects native audio into the podcast view,
            # including audio attached to articles in other subscriptions.
            if row["audio"]:
                views["podcast"][identity] = {
                    "published": row["published"],
                    **({"podcast_item": True} if view == "podcast" else {}),
                    "audio_id": native_id(workflow_id, row["guid"]),
                    "audio_kind": "native",
                }

    if read_store is None:
        raise sqlite3.OperationalError("Reader state unavailable")
    with closing(read_store.database.connect()) as db:
        reads = {(row["feed_id"], row["guid"]) for row in db.execute(
            "SELECT feed_id,guid FROM reader_read_state WHERE user_id=?", (subject,),
        )} if subject else set()
        # Cached audio parents can outlive the RSS window. Match the public
        # catalog's membership, without calling its body-loading registration.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='audio_assets'").fetchone():
            assets = db.execute(
                "SELECT a.id,a.workflow_id,a.guid,a.kind,a.link,e.source_key, "
                "COALESCE(p.completed,0) AS completed, l.asset_id IS NOT NULL AS in_library "
                "FROM audio_assets a "
                "LEFT JOIN entries e ON e.workflow_id=a.workflow_id AND e.guid=a.guid "
                "AND e.state='published' LEFT JOIN audio_library l ON l.asset_id=a.id "
                "LEFT JOIN audio_progress p ON p.asset_id=a.id",
            )
            for row in assets:
                workflow = public.get(row["workflow_id"])
                if workflow and _visible(workflow, row, active_source_keys(workflow, subscriptions)):
                    identity = (workflow.id, row["guid"])
                    previous = views["podcast"].get(identity, {})
                    views["podcast"][identity] = previous | {
                        "audio_id": row["id"], "audio_kind": row["kind"],
                        "audio_completed": bool(row["completed"]),
                        "audio_library": bool(row["in_library"]),
                    }
    result = {}
    for view, identities in views.items():
        entries = [{"feed_id": feed, "guid": guid, "read": (feed, guid) in reads, **metadata}
                   for (feed, guid), metadata in identities.items()]
        unread = (sum(bool(item.get("audio_id")) and not item.get("audio_completed")
                      for item in entries) if view == "podcast"
                  else sum(not item["read"] for item in entries))
        result[view] = {"total": len(entries), "unread": unread,
                        "entries": entries}
    if owner:
        # For administrator audio playback the existing UI exposes TTS only
        # when saved to the library; ordinary readers retain their guest rules.
        podcast = result["podcast"]
        podcast["entries"] = [item for item in podcast["entries"]
                              if item.get("audio_kind") != "tts" or item.get("audio_library")]
        podcast["total"] = len(podcast["entries"])
        podcast["unread"] = sum(bool(item.get("audio_id")) and not item["audio_completed"]
                                for item in podcast["entries"]
                                if item.get("audio_id"))
    return {"subject": subject, "views": result}


@router.get("/reader/api/view-counts")
async def view_counts(request: Request):
    user = principal(request, optional=True)
    subject = None
    if user and user["kind"] == "user":
        subject = require_reader_subject(request)["user_id"]
    elif request.headers.get("x-reader-subject"):
        fail("identity_context_changed", 409, "账号已改变，请重新载入")
    owner = bool(user and (user["kind"] == "admin_emergency" or user.get("role") == "admin"))
    async with request.app.state.state_lock:
        state = request.app.state
        snapshot = (state.subscriptions, state.workflows, state.pollers,
                    state.read_state_store, subject, owner)
    try:
        result = await asyncio.to_thread(_counts, *snapshot)
    except sqlite3.Error:
        raise HTTPException(503, "计数暂不可用，请重试", headers=HEADERS) from None
    return JSONResponse(result, headers=HEADERS)

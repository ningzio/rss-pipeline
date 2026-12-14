import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree as ET

import aiohttp
import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .access import router as access_router
from .admin import ASSETS
from .admin import router as admin_router
from .ai import AIClients
from .ai_runtime.limits import GenerationLimiter
from .ai_runtime.models import ReaderAIModels
from .ai_runtime.policy import ReaderAIPolicy
from .ai_runtime.pricing import ModelsDevAdapter, PriceStore, PriceSync
from .ai_runtime.routes import router as reader_ai_router
from .ai_runtime.singleflight import FlightRegistry
from .ai_runtime.usage import UsageStore
from .audio import AudioService
from .audio_media import PublicMedia
from .audio_routes import ITUNES_NS
from .audio_routes import router as audio_router
from .auth import router as auth_router
from .config import (
    AIProvider,
    Config,
    SourceView,
    SubscriptionConfig,
    WorkflowConfig,
    public_source_id,
)
from .config_db import ConfigDB
from .config_file import ConfigFile
from .config_secrets import SecretStore, resolve_secret
from .entry_visibility import active_source_keys, entry_is_visible, identify_entry_source
from .items import plain_text, xml_text
from .network import Fetcher, LimitedFetcher, PublicFetcher, public_connector
from .oauth import OAuthService
from .poller import Poller
from .read_state import ReadStateStore
from .read_state import router as read_state_router
from .reader_counts import router as reader_counts_router
from .rsshub_html import normalize_rsshub_quotes
from .scheduler import TimingWheel
from .store import Database, FeedEntry, Store
from .subscriptions import router as subscriptions_router
from .test_access import ReaderTestAccess
from .test_access import router as test_access_router
from .users import UserStore

logger = logging.getLogger(__name__)
READER_ASSETS = Path(__file__).with_name("reader_assets")


class _AdminAssets(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


class _ReaderAssets(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
ET.register_namespace("content", CONTENT_NS)
MEDIA_NS = "http://search.yahoo.com/mrss/"
ET.register_namespace("media", MEDIA_NS)
_RELEASE_NOTES_TITLE = re.compile(r"^Release notes from\s+(.+)$")


def _source_display_name(source, entry) -> str:
    if source.label:
        return source.label
    title = (entry.feed_title or "").strip()
    if title:
        match = _RELEASE_NOTES_TITLE.match(title)
        return match.group(1).strip() if match else title
    return source.key


def _entry_source(sources, entry):
    return identify_entry_source(sources, entry)


def _render_feed(
    workflow: WorkflowConfig, url: str, entries: list[FeedEntry],
    subscriptions: Sequence[SubscriptionConfig] = (),
) -> bytes:
    title = workflow.title or workflow.id
    sources = {source.key: source for source in workflow.sources}
    active_keys = active_source_keys(workflow, subscriptions)
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = xml_text(title)
    ET.SubElement(channel, "link").text = xml_text(url)
    ET.SubElement(channel, "description").text = xml_text(title)
    ET.SubElement(channel, "ttl").text = str(workflow.ttl_minutes)
    for entry in entries:
        if not entry_is_visible(workflow, entry, active_keys):
            continue
        item = entry.item
        source = _entry_source(sources, entry)
        source_name = _source_display_name(source, entry) if source else None
        element = ET.SubElement(channel, "item")
        ET.SubElement(element, "guid", isPermaLink="false").text = item.guid
        item_title = (
            f"[{source_name}] {item.title}"
            if workflow.source_title_prefix and source_name else item.title
        )
        ET.SubElement(element, "title").text = xml_text(item_title)
        if source:
            public_source_url = urlsplit(str(source.url))._replace(query="").geturl()
            ET.SubElement(
                element, "source", url=xml_text(public_source_url),
                id=public_source_id(workflow.id, source.key),
                view=source.view if source.view in SourceView else SourceView.ARTICLE,
            ).text = xml_text(
                source_name
            )
        if item.link:
            ET.SubElement(element, "link").text = xml_text(item.link)
        # Sources are allowed to omit dates. Keep the Item payload faithful to
        # the source, while exposing the first fetch time in the output feed so
        # readers can display and order the entry. sort_date only covers old
        # rows from before fetched_at was persisted.
        publication = item.published or entry.fetched_at or entry.sort_date
        if publication:
            ET.SubElement(element, "pubDate").text = format_datetime(publication, usegmt=True)
        emitted_enclosures = set()
        for enclosure in item.enclosures:
            if enclosure.mime_type.lower().startswith("audio/") and not (
                source and source.media_public
            ):
                continue
            attributes = {"url": xml_text(enclosure.url), "type": xml_text(enclosure.mime_type)}
            if enclosure.byte_length is not None:
                attributes["length"] = str(enclosure.byte_length)
            ET.SubElement(element, "enclosure", attributes)
            emitted_enclosures.add(enclosure.url)
        if item.video:
            video = item.video
            if video.kind == "embed":
                ET.SubElement(element, f"{{{MEDIA_NS}}}player", url=video.src)
            else:
                ET.SubElement(
                    element, f"{{{MEDIA_NS}}}content", url=xml_text(video.src), medium="video",
                    type="video/webm" if urlsplit(video.src).path.lower().endswith(".webm")
                    else "video/mp4",
                )
            if video.poster:
                ET.SubElement(element, f"{{{MEDIA_NS}}}thumbnail", url=xml_text(video.poster))
        # AI output lives in artifacts only. Preserve source excerpts and full
        # text, repairing identifiable RSSHub quotations without changing storage.
        # Historical replace bodies remain as stored; never label them original.
        description = plain_text(item.summary or item.content)
        content = normalize_rsshub_quotes(item.content)
        ET.SubElement(element, "description").text = xml_text(description)
        ET.SubElement(element, f"{{{CONTENT_NS}}}encoded").text = xml_text(content)
        if source and source.media_public and item.audio:
            enclosure = item.audio[0]
            attributes = {"url": xml_text(enclosure.url), "type": enclosure.mime_type}
            if enclosure.byte_length is not None:
                attributes["length"] = str(enclosure.byte_length)
            if enclosure.url not in emitted_enclosures:
                ET.SubElement(element, "enclosure", attributes)
            if item.podcast:
                for field, tag in (("duration_seconds", "duration"), ("season", "season"),
                                   ("episode", "episode"), ("episode_type", "episodeType"),
                                   ("explicit", "explicit"), ("author", "author")):
                    value = getattr(item.podcast, field)
                    if value is not None:
                        ET.SubElement(element, f"{{{ITUNES_NS}}}{tag}").text = (
                            str(round(value)) if field == "duration_seconds"
                            else str(value).lower() if field == "explicit" else xml_text(str(value))
                        )
                if item.podcast.image_url:
                    ET.SubElement(element, f"{{{ITUNES_NS}}}image", href=item.podcast.image_url)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _read_feed(
    workflow: WorkflowConfig, store: Store, url: str,
    subscriptions: Sequence[SubscriptionConfig] = (),
) -> tuple[bytes, str]:
    active_keys = active_source_keys(workflow, subscriptions)
    entries = store.latest_entries(workflow.keep_latest, active_keys)
    body = _render_feed(workflow, url, entries, subscriptions)
    return body, '"' + hashlib.sha256(body).hexdigest() + '"'


def create_app(
    config: Config | None = None,
    state_dir: Path | None = None,
    *,
    fetcher: Fetcher | None = None,
    ai: AIClients | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        directory = state_dir or Path(os.getenv("RSS_PIPELINE_STATE_DIR", "data"))
        database: Database | None = None
        backend = os.getenv("RSS_PIPELINE_CONFIG_BACKEND", "db")
        if backend == "file":
            config_store = ConfigFile.from_env()
            if config is None:
                document, settings = await asyncio.to_thread(config_store.load)
            else:
                from .config_file import ConfigDocument, dump_yaml

                document = ConfigDocument(dump_yaml(config.model_dump(mode="json")))
                settings = config
        elif backend == "db":
            database = await asyncio.to_thread(Database, directory / "_pipeline.sqlite3")
            config_store = ConfigDB(database)
            await asyncio.to_thread(config_store.initialize, ConfigFile.from_env(), seed=config)
            document, settings = await asyncio.to_thread(config_store.load)
        else:
            raise ValueError("RSS_PIPELINE_CONFIG_BACKEND must be db or file")
        application.state.config_store = config_store
        # Keep this internal alias for integrations using the former file repository.
        application.state.config_file = config_store
        application.state.active_config_etag = document.etag
        application.state.active_config_revision = document.revision
        application.state.apply_failed = False
        secret_store = SecretStore(directory / "secrets.json")
        stored_secrets = await asyncio.to_thread(secret_store.read)
        credentials = {
            name: value
            for name in settings.secret_names
            if (value := resolve_secret(name, stored_secrets))
        }
        application.state.secret_store = secret_store
        application.state.active_stored_secrets = stored_secrets
        application.state.active_credentials = credentials
        try:
            if database is None:
                database = await asyncio.to_thread(Database, directory / "_pipeline.sqlite3")
            application.state.user_store = await asyncio.to_thread(UserStore, database)
            application.state.reader_test_access = await asyncio.to_thread(ReaderTestAccess, database)
            application.state.read_state_store = await asyncio.to_thread(ReadStateStore, database)
        except (OSError, sqlite3.Error):
            # File-backend recovery must still serve the public shell and per-feed 503s.
            application.state.user_store = None
            application.state.reader_test_access = None
            application.state.read_state_store = None
            logger.error("account state unavailable")
        application.state.auth_config = settings.auth
        providers = {provider.id: provider for provider in settings.ai.providers}
        workflows = {workflow.id: workflow for workflow in settings.workflows}
        pollers: dict[str, Poller] = {}
        database_lock = asyncio.Lock()
        state_lock = asyncio.Lock()
        config_lock = asyncio.Lock()
        application.state.state_lock = state_lock
        application.state.config_lock = config_lock
        application.state.workflows = workflows
        application.state.subscriptions = settings.subscriptions
        application.state.pollers = pollers
        async with (
            aiohttp.ClientSession(
                connector=public_connector(),
                cookie_jar=aiohttp.DummyCookieJar(),
                headers={"User-Agent": "rss-pipeline/0.1"},
            ) as public_http,
            httpx.AsyncClient(timeout=20, follow_redirects=False) as model_http,
        ):
            application.state.model_http = model_http
            application.state.oauth = OAuthService(model_http)
            public_fetcher = LimitedFetcher(fetcher or PublicFetcher(public_http))
            application.state.public_fetcher = public_fetcher
            application.state.ai_usage_store = UsageStore(database) if database is not None else None
            application.state.reader_ai_limiter = (
                GenerationLimiter(database) if database is not None else None
            )
            models = ai or AIClients(credentials, usage_store=application.state.ai_usage_store)
            application.state.reader_ai_models = ReaderAIModels.capture(
                settings.ai, models, credentials,
            )
            application.state.reader_ai_policy = ReaderAIPolicy()
            application.state.ai_flights = FlightRegistry()
            application.state.audio_ai = models
            application.state.audio_providers = providers
            application.state.audio = None
            try:
                if database is None:
                    database = await asyncio.to_thread(Database, directory / "_pipeline.sqlite3")
                application.state.audio = AudioService(application, directory, database,
                                                       PublicMedia(public_http))
                application.state.audio.start()
            except (OSError, sqlite3.Error):
                logger.error("Audio state is unavailable")

            async def build_poller(
                workflow: WorkflowConfig,
                model_clients: AIClients,
                provider_map: dict[str, AIProvider],
                previous: Poller | None = None,
            ) -> Poller:
                nonlocal database
                if previous is not None:
                    store = previous.store
                else:
                    async with database_lock:
                        if database is None:
                            database = await asyncio.to_thread(
                                Database, directory / "_pipeline.sqlite3"
                            )
                    store = Store(database, workflow.id)
                return Poller(workflow, store, public_fetcher, model_clients, provider_map)

            scheduler = TimingWheel()
            application.state.scheduler = scheduler
            refresh_requested = asyncio.Event()

            def register(workflow, poller, model_clients, provider_map):
                async def cycle(scheduled_at):
                    nonlocal poller
                    if isinstance(config_store, ConfigDB):
                        revision = await asyncio.to_thread(config_store.revision)
                        if revision != application.state.active_config_revision:
                            # Applying in this cycle would deadlock while draining
                            # its own timer. Request reconciliation separately.
                            refresh_requested.set()
                            if not application.state.apply_failed:
                                return
                    run_id = str(uuid4())
                    if poller is None:
                        poller = await build_poller(workflow, model_clients, provider_map)
                        async with state_lock:
                            pollers[workflow.id] = poller
                    await poller.run_once(scheduled_at, run_id)

                # Stable per-workflow phase spreads subsequent fetches while a new
                # subscription still gets its first pull immediately.
                spread = min(30, workflow.interval_seconds * 0.1)
                phase = int(hashlib.sha256(workflow.id.encode()).hexdigest()[:8], 16) / 2**32
                return scheduler.add(
                    workflow.id, workflow.interval_seconds, cycle, phase=phase * spread,
                )

            async def start(workflow: WorkflowConfig) -> None:
                if workflow.token_env and not credentials.get(workflow.token_env):
                    logger.warning(
                        "workflow=%s missing feed token environment variable", workflow.id
                    )
                try:
                    pollers[workflow.id] = await build_poller(workflow, models, providers)
                except (OSError, sqlite3.Error) as exc:
                    logger.error(
                        "workflow=%s state unavailable (%s)", workflow.id, type(exc).__name__
                    )

            await asyncio.gather(*(start(wf) for wf in workflows.values()))
            tasks = {
                wf.id: register(wf, pollers.get(wf.id), models, providers)
                for wf in workflows.values() if wf.enabled
            }
            scheduler.start()
            # Compatibility name: values now represent wheel registrations, not sleep tasks.
            application.state.tasks = tasks

            async def apply_config() -> None:
                # The caller holds config_lock across saving, reloading and responding.
                nonlocal workflows, pollers, tasks, credentials, providers, models
                document, updated = await asyncio.to_thread(config_store.load)
                application.state.auth_config = updated.auth
                updated_secrets = await asyncio.to_thread(secret_store.read)
                updated_credentials = {
                    name: value
                    for name in updated.secret_names
                    if (value := resolve_secret(name, updated_secrets))
                }
                updated_providers = {provider.id: provider for provider in updated.ai.providers}
                updated_models = ai or AIClients(
                    updated_credentials, usage_store=application.state.ai_usage_store,
                )
                updated_reader_models = ReaderAIModels.capture(
                    updated.ai, updated_models, updated_credentials,
                )
                updated_workflows = {workflow.id: workflow for workflow in updated.workflows}
                updated_pollers = {}
                for workflow in updated_workflows.values():
                    previous = pollers.get(workflow.id)
                    references = {
                        step.ai_config.provider for step in workflow.actions if step.ai_config
                    }
                    providers_unchanged = all(
                        providers.get(name) == updated_providers.get(name) for name in references
                    )
                    keys_unchanged = all(
                        credentials.get(key) == updated_credentials.get(key)
                        for name in references
                        for key in updated_providers[name].secret_names
                    )
                    if (
                        previous is not None
                        and previous.workflow == workflow
                        and providers_unchanged
                        and keys_unchanged
                    ):
                        updated_pollers[workflow.id] = previous
                    else:
                        updated_pollers[workflow.id] = await build_poller(
                            workflow, updated_models, updated_providers, previous
                        )

                replaced = {
                    name
                    for name in tasks
                    if name not in updated_pollers or not updated_workflows[name].enabled
                    or updated_pollers[name] is not pollers.get(name)
                }
                stopped = [tasks[name] for name in replaced]
                for timer in stopped:
                    scheduler.cancel(timer)
                # No affected timer can trigger while its existing cycle finishes.
                # Unchanged timers and feed readers continue during threaded writes.
                await scheduler.drain(stopped)
                async with state_lock:
                    for poller in updated_pollers.values():
                        poller.ai = updated_models
                        poller.providers = updated_providers
                    workflows = updated_workflows
                    pollers = updated_pollers
                    credentials = updated_credentials
                    providers = updated_providers
                    models = updated_models
                    tasks = {name: timer for name, timer in tasks.items() if name not in replaced}
                    tasks.update(
                        {
                            wf.id: register(wf, updated_pollers[wf.id], models, providers)
                            for wf in updated_workflows.values()
                            if wf.enabled and wf.id not in tasks
                        }
                    )
                    application.state.workflows = workflows
                    application.state.subscriptions = updated.subscriptions
                    application.state.pollers = pollers
                    application.state.tasks = tasks
                    application.state.active_credentials = credentials
                    application.state.active_stored_secrets = updated_secrets
                    application.state.active_config_etag = document.etag
                    application.state.active_config_revision = document.revision
                    application.state.audio_ai = models
                    application.state.audio_providers = providers
                    application.state.reader_ai_models = updated_reader_models

            application.state.apply_config = apply_config

            async def watch_config() -> None:
                # Discover new/enabled workflows even when no timers are registered.
                # Only the DB revision is polled; YAML is never reopened after import.
                while True:
                    try:
                        await asyncio.wait_for(refresh_requested.wait(), timeout=1)
                    except TimeoutError:
                        pass
                    refresh_requested.clear()
                    try:
                        async with config_lock:
                            revision = await asyncio.to_thread(config_store.revision)
                            if revision != application.state.active_config_revision:
                                await apply_config()
                                application.state.apply_failed = False
                    except Exception as exc:
                        application.state.apply_failed = True
                        logger.error("DB configuration could not be applied (%s)", type(exc).__name__)

            watcher = (
                asyncio.create_task(watch_config(), name="config-revision")
                if isinstance(config_store, ConfigDB) else None
            )
            price_sync = PriceSync(PriceStore(database), ModelsDevAdapter(model_http)) \
                if database is not None else None
            application.state.ai_price_sync = price_sync
            price_task = price_sync.start() if price_sync is not None else None
            try:
                yield
            finally:
                await application.state.ai_flights.close()
                if price_task is not None:
                    price_task.cancel()
                    await asyncio.gather(price_task, return_exceptions=True)
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                await scheduler.close()
                if application.state.audio is not None:
                    await application.state.audio.close()

    application = FastAPI(title="漫读", lifespan=lifespan)

    @application.exception_handler(StarletteHTTPException)
    async def api_error(request: Request, exc: StarletteHTTPException):
        payload = {"detail": exc.detail}
        if code := getattr(exc, "code", None):
            payload["code"] = code
        return JSONResponse(payload, status_code=exc.status_code, headers=exc.headers)

    @application.middleware("http")
    async def private_responses(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(("/reader/api/auth", "/reader/api/settings", "/reader/api/read-state", "/reader/api/view-counts", "/reader/api/ai", "/admin/api")):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Vary"] = "Cookie, Authorization"
        return response
    application.include_router(admin_router)
    application.include_router(auth_router)
    application.include_router(test_access_router)
    application.include_router(reader_ai_router)
    application.include_router(read_state_router)
    application.include_router(reader_counts_router)
    application.include_router(access_router)
    application.include_router(subscriptions_router)
    application.include_router(audio_router)
    application.mount("/admin/assets", _AdminAssets(directory=ASSETS), name="admin-assets")
    application.mount("/reader/assets", _ReaderAssets(directory=READER_ASSETS), name="reader-assets")

    @application.get("/reader", include_in_schema=False)
    @application.get("/reader/", include_in_schema=False)
    @application.get("/reader/feeds/{resource_path:path}", include_in_schema=False)
    @application.get("/reader/login", include_in_schema=False)
    @application.get("/reader/account", include_in_schema=False)
    @application.get("/reader/account/sessions", include_in_schema=False)
    async def reader_page() -> FileResponse:
        return FileResponse(
            READER_ASSETS.with_name("reader_page.html"),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'self'; "
                    "connect-src 'self'; img-src 'self' https: http:; media-src https: http:; "
                    "font-src 'self'; frame-src https://player.bilibili.com/player.html "
                    "https://www.youtube.com/embed/; "
                    "manifest-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
                ),
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/reader/settings", include_in_schema=False)
    @application.get("/reader/settings/{settings_path:path}", include_in_schema=False)
    async def settings_page(settings_path: str = "") -> FileResponse:
        return FileResponse(
            READER_ASSETS.with_name("settings_page.html"),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'self'; "
                    "connect-src 'self'; img-src 'self'; font-src 'self'; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
                ),
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/reader/manifest.webmanifest", include_in_schema=False)
    async def reader_manifest() -> FileResponse:
        return FileResponse(
            READER_ASSETS / "manifest.webmanifest",
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @application.get("/reader/sw.js", include_in_schema=False)
    async def reader_service_worker() -> FileResponse:
        return FileResponse(
            READER_ASSETS / "sw.js",
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-store",
                "Service-Worker-Allowed": "/reader",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/reader/api/feeds")
    async def reader_feeds(request: Request) -> JSONResponse:
        async with request.app.state.state_lock:
            snapshots = [
                (workflow, request.app.state.pollers.get(workflow.id))
                for workflow in request.app.state.workflows.values()
            ]

        def directory() -> list[dict]:
            feeds = []
            for workflow, poller in snapshots:
                titles = poller.store.source_titles() if poller else {}
                sources = []
                for source in workflow.sources:
                    title = source.label or titles.get(source.key) or source.id or "未命名来源"
                    match = _RELEASE_NOTES_TITLE.match(title)
                    if not source.label and match:
                        title = match.group(1).strip()
                    sources.append({
                        "id": public_source_id(workflow.id, source.key),
                        "title": title, "view": source.view,
                    })
                feeds.append({
                    "id": workflow.id, "title": workflow.title or workflow.id, "sources": sources,
                })
            return feeds

        try:
            feeds = await asyncio.to_thread(directory)
        except sqlite3.Error:
            raise HTTPException(status_code=503, detail="Source directory is unavailable") from None
        return JSONResponse(feeds, headers={"Cache-Control": "no-store"})

    @application.get("/feeds/{workflow_id}.xml", response_class=Response, name="feed")
    async def feed(workflow_id: str, request: Request, token: str = "") -> Response:
        async with request.app.state.state_lock:
            workflow = request.app.state.workflows.get(workflow_id)
            if workflow is None:
                raise HTTPException(status_code=404)
            if workflow.token_env:
                secret = request.app.state.active_credentials.get(workflow.token_env)
                if not secret or not secrets.compare_digest(token.encode(), secret.encode()):
                    raise HTTPException(status_code=404)
            poller = request.app.state.pollers.get(workflow_id)
            subscriptions = request.app.state.subscriptions
        if poller is None:
            raise HTTPException(status_code=503, detail="Workflow state is unavailable")
        url = str(request.url_for("feed", workflow_id=workflow_id))
        try:
            body, etag = await asyncio.to_thread(
                _read_feed, workflow, poller.store, url, subscriptions,
            )
        except sqlite3.Error:
            logger.error("workflow=%s could not read cached feed", workflow_id)
            raise HTTPException(status_code=503, detail="Workflow state is unavailable") from None
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        validators = request.headers.get("if-none-match", "").split(",")
        if any(value.strip().removeprefix("W/") in {etag, "*"} for value in validators):
            return Response(status_code=304, headers=headers)
        return Response(content=body, media_type="application/rss+xml", headers=headers)

    return application


app = create_app()

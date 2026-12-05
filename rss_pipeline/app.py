import asyncio
import hashlib
import logging
import os
import secrets
import sqlite3
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from email.utils import format_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

import aiohttp
import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles

from .admin import ASSETS
from .admin import router as admin_router
from .ai import AIClients
from .config import AIProvider, Config, WorkflowConfig
from .config_file import ConfigFile
from .config_secrets import SecretStore, resolve_secret
from .items import Item, plain_text, xml_text
from .network import Fetcher, PublicFetcher, public_connector
from .poller import Poller
from .store import Database, Store

logger = logging.getLogger(__name__)


class _AdminAssets(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
ET.register_namespace("content", CONTENT_NS)


def _render_feed(title: str, url: str, items: list[Item], ttl_minutes: int) -> bytes:
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = xml_text(title)
    ET.SubElement(channel, "link").text = xml_text(url)
    ET.SubElement(channel, "description").text = xml_text(title)
    ET.SubElement(channel, "ttl").text = str(ttl_minutes)
    for item in items:
        element = ET.SubElement(channel, "item")
        ET.SubElement(element, "guid", isPermaLink="false").text = item.guid
        ET.SubElement(element, "title").text = xml_text(item.title)
        if item.link:
            ET.SubElement(element, "link").text = xml_text(item.link)
        if item.published:
            ET.SubElement(element, "pubDate").text = format_datetime(item.published, usegmt=True)
        ET.SubElement(element, "description").text = xml_text(
            plain_text(item.summary or item.content)
        )
        ET.SubElement(element, f"{{{CONTENT_NS}}}encoded").text = xml_text(item.content)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _read_feed(workflow: WorkflowConfig, store: Store, url: str) -> tuple[bytes, str]:
    items = store.latest(workflow.keep_latest)
    body = _render_feed(workflow.title or workflow.id, url, items, workflow.ttl_minutes)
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
        config_file = ConfigFile.from_env()
        active_etag = None
        if config is None:
            document, settings = await asyncio.to_thread(config_file.load)
            active_etag = document.etag
        else:
            settings = config
        application.state.config_file = config_file
        application.state.active_config_etag = active_etag
        application.state.apply_failed = False
        directory = state_dir or Path(os.getenv("RSS_PIPELINE_STATE_DIR", "data"))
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
        providers = {provider.id: provider for provider in settings.ai.providers}
        workflows = {workflow.id: workflow for workflow in settings.workflows}
        pollers: dict[str, Poller] = {}
        database: Database | None = None
        database_lock = asyncio.Lock()
        state_lock = asyncio.Lock()
        config_lock = asyncio.Lock()
        application.state.state_lock = state_lock
        application.state.config_lock = config_lock
        application.state.workflows = workflows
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
            public_fetcher = fetcher or PublicFetcher(public_http)
            models = ai or AIClients(credentials)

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

            async def schedule(
                workflow: WorkflowConfig,
                poller: Poller | None,
                model_clients: AIClients,
                provider_map: dict[str, AIProvider],
                ready: asyncio.Event | None = None,
            ) -> None:
                if ready is not None:
                    await ready.wait()
                while True:
                    try:
                        if poller is None:
                            # Serialize recovery of unavailable state with configuration saves.
                            async with config_lock:
                                poller = await build_poller(workflow, model_clients, provider_map)
                                async with state_lock:
                                    pollers[workflow.id] = poller
                        await poller.run_once()
                    except Exception as exc:
                        logger.error(
                            "workflow=%s cycle failed (%s)", workflow.id, type(exc).__name__
                        )
                    await asyncio.sleep(workflow.interval_seconds)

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
                wf.id: asyncio.create_task(
                    schedule(wf, pollers.get(wf.id), models, providers), name=wf.id
                )
                for wf in workflows.values()
            }
            application.state.tasks = tasks

            async def apply_config() -> None:
                # The caller holds config_lock across saving, reloading and responding.
                nonlocal workflows, pollers, tasks, credentials, providers, models
                document, updated = await asyncio.to_thread(config_file.load)
                updated_secrets = await asyncio.to_thread(secret_store.read)
                updated_credentials = {
                    name: value
                    for name in updated.secret_names
                    if (value := resolve_secret(name, updated_secrets))
                }
                updated_providers = {provider.id: provider for provider in updated.ai.providers}
                updated_models = ai or AIClients(updated_credentials)
                updated_workflows = {workflow.id: workflow for workflow in updated.workflows}
                updated_pollers = {}
                for workflow in updated.workflows:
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
                    if name not in updated_pollers
                    or updated_pollers[name] is not pollers.get(name)
                }
                async with AsyncExitStack() as cycles:
                    # Let affected cycles finish their threaded writes before stopping them.
                    # Other workflows and feed readers remain available while we wait.
                    for name in sorted(replaced):
                        if previous := pollers.get(name):
                            await cycles.enter_async_context(previous.lock)
                    ready = asyncio.Event()
                    created = {}
                    try:
                        for workflow in updated.workflows:
                            if workflow.id not in tasks or workflow.id in replaced:
                                created[workflow.id] = asyncio.create_task(
                                    schedule(
                                        workflow,
                                        updated_pollers[workflow.id],
                                        updated_models,
                                        updated_providers,
                                        ready,
                                    ),
                                    name=workflow.id,
                                )
                        async with state_lock:
                            updated_tasks = {
                                name: task for name, task in tasks.items() if name not in replaced
                            } | created
                            stopped = [tasks[name] for name in replaced]
                            for task in stopped:
                                task.cancel()
                            for poller in updated_pollers.values():
                                poller.ai = updated_models
                                poller.providers = updated_providers
                            workflows = updated_workflows
                            pollers = updated_pollers
                            tasks = updated_tasks
                            credentials = updated_credentials
                            providers = updated_providers
                            models = updated_models
                            application.state.workflows = workflows
                            application.state.pollers = pollers
                            application.state.tasks = tasks
                            application.state.active_credentials = credentials
                            application.state.active_stored_secrets = updated_secrets
                            application.state.active_config_etag = document.etag
                            ready.set()
                    except BaseException:
                        for task in created.values():
                            task.cancel()
                        await asyncio.gather(*created.values(), return_exceptions=True)
                        raise
                    await asyncio.gather(*stopped, return_exceptions=True)

            application.state.apply_config = apply_config
            try:
                yield
            finally:
                for task in tasks.values():
                    task.cancel()
                await asyncio.gather(*tasks.values(), return_exceptions=True)

    application = FastAPI(title="RSS Pipeline", lifespan=lifespan)
    application.include_router(admin_router)
    application.mount("/admin/assets", _AdminAssets(directory=ASSETS), name="admin-assets")

    @application.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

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
        if poller is None:
            raise HTTPException(status_code=503, detail="Workflow state is unavailable")
        url = str(request.url_for("feed", workflow_id=workflow_id))
        try:
            body, etag = await asyncio.to_thread(_read_feed, workflow, poller.store, url)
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

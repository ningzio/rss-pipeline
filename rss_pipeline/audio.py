"""On-demand TTS worker and shared native/TTS asset library."""

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from lxml import html

from .ai import ResolvedAI
from .ai_runtime.usage import UsageStore, usage_scope
from .audio_store import AudioStore
from .config import AIReference
from .entry_visibility import active_source_keys, entry_is_visible
from .items import Item, plain_text

NORMALIZER_VERSION = "read-v1"
PCM_RATE = 24000
PCM_BYTES_PER_SECOND = PCM_RATE * 2
MAX_NATIVE_BYTES = 256 << 20
SOFT_STORAGE_BYTES = 10 * 1024**3
HARD_STORAGE_BYTES = 12 * 1024**3
DAY = 86400
ACTIVE_STATES = {"queued", "generating", "encoding"}
logger = logging.getLogger(__name__)


def native_id(workflow_id: str, guid: str, index: int = 0) -> str:
    return hashlib.sha256(f"native\0{workflow_id}\0{guid}\0{index}".encode()).hexdigest()


def narration_text(item: Item) -> str:
    root = html.fragment_fromstring(item.body or "<p></p>", create_parent="div")
    for node in root.xpath(".//script|.//style|.//pre|.//table"):
        node.drop_tree()
    paragraphs = [plain_text(root.text or ""),
                  *(plain_text(html.tostring(node, encoding="unicode")) for node in root)]
    body = "\n\n".join(part for part in paragraphs if part).strip()
    if not body:
        body = plain_text(root.text or "")
    if not body:
        raise ValueError("empty_body")
    return item.title.strip() + "。\n\n" + body


def split_narration(text: str, limit: int = 650) -> list[str]:
    """Keep sentence boundaries, Latin words, abbreviations and decimals intact."""
    units = re.split(r"(?<=[。！？!?；;])\s*|\n\s*\n|(?<=[.])\s+(?=[A-Z])", text)
    parts, current = [], ""
    for unit in units:
        unit = unit.strip()
        while len(unit) > limit:
            if current:
                parts.append(current)
                current = ""
            cut = max(unit.rfind(char, limit // 2, limit) for char in "，,、：: \n")
            cut = cut + 1 if cut >= limit // 2 else limit
            parts.append(unit[:cut].strip())
            unit = unit[cut:].strip()
        if len(current) + len(unit) + 1 > limit:
            parts.append(current)
            current = ""
        current = (current + "\n" + unit).strip()
    if current:
        parts.append(current)
    return parts


def narration_seconds(text: str) -> float:
    cjk = len(re.findall(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7a3]", text))
    words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", text))
    return max(1, cjk / 4.2 + words / 2.8)


def narration_omissions(item: Item) -> bool:
    return bool(re.search(r"<(?:pre|table)\b", item.body, re.I))


def cached_pcm(path: Path, text: str) -> bool:
    try:
        if not path.is_file() or path.stat().st_mtime < time.time() - DAY:
            return False
        manifest = json.loads(path.with_suffix(".json").read_text())
        return (4800 <= path.stat().st_size <= 18 << 20
                and manifest["text_hash"] == hashlib.sha256(text.encode()).hexdigest()
                and manifest["pcm_hash"] == hashlib.sha256(path.read_bytes()).hexdigest())
    except (OSError, ValueError, KeyError):
        return False


async def run_media_tool(*arguments: str, timeout: float = 120) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    if process.returncode:
        raise ValueError("invalid_audio")
    return output


async def probe_audio(path: Path) -> tuple[float, str]:
    output = await run_media_tool(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-show_entries",
        "format=duration,format_name:stream=codec_type", "-of", "json", str(path),
    )
    data = json.loads(output)
    duration = float(data.get("format", {}).get("duration", 0))
    if not 0 < duration <= 24 * 3600 or not any(
        stream.get("codec_type") == "audio" for stream in data.get("streams", [])
    ):
        raise ValueError("invalid_audio")
    container = data["format"].get("format_name", "")
    mime = next((mime for format_name, mime in (
        ("mp3", "audio/mpeg"), ("ogg", "audio/ogg"), ("wav", "audio/wav"),
        ("flac", "audio/flac"), ("mov", "audio/mp4"), ("aac", "audio/aac"),
        ("matroska", "audio/webm"),
    ) if format_name in container), None)
    if mime is None:
        raise ValueError("unsupported_audio")
    return duration, mime


def _uncertain_request(exc: Exception) -> bool:
    return (getattr(exc, "status_code", None) == 408
            or isinstance(exc, (TimeoutError, ConnectionError))
            or type(exc).__name__ in {"APIConnectionError", "APITimeoutError"})


def _retry_delay(exc: Exception, attempt: int) -> float | None:
    status = getattr(exc, "status_code", None)
    if (status not in {408, 429, 500, 502, 503, 504} and not _uncertain_request(exc)
            or _uncertain_request(exc) and attempt >= 1):
        return None
    headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
    try:
        retry_after = float(headers.get("Retry-After", headers.get("retry-after", 0)))
    except (TypeError, ValueError):
        retry_after = 0
    return min(300, max(retry_after, (2, 10, 30)[attempt]) + random.random())


class AudioService:
    def __init__(self, application, directory: Path, database, media):
        self.app = application
        self.store = AudioStore(database)
        self.root = directory / "audio"
        self.temporary = directory / "audio-tmp"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.media = media
        self.file_lock = threading.RLock()
        self.readers: dict[str, int] = {}
        self.soft_bytes = int(os.getenv("RSS_PIPELINE_AUDIO_SOFT_BYTES", SOFT_STORAGE_BYTES))
        self.hard_bytes = int(os.getenv("RSS_PIPELINE_AUDIO_HARD_BYTES", HARD_STORAGE_BYTES))
        self.native_max_bytes = int(os.getenv("RSS_PIPELINE_NATIVE_AUDIO_MAX_BYTES", MAX_NATIVE_BYTES))
        if not 0 < self.soft_bytes <= self.hard_bytes or not 0 < self.native_max_bytes <= self.hard_bytes:
            raise ValueError("invalid audio storage limits")
        self.tasks: dict[str, asyncio.Task] = {}
        self.semaphore = asyncio.Semaphore(1)
        self.snapshot_semaphore = asyncio.Semaphore(1)
        self.mutation_lock = asyncio.Lock()
        self.maintenance_task = None

    def start(self):
        self.maintenance_task = asyncio.create_task(self.maintain(), name="audio-maintenance")

    async def close(self):
        tasks = [*self.tasks.values(), self.maintenance_task]
        for task in tasks:
            if task:
                task.cancel()
        await asyncio.gather(*(task for task in tasks if task), return_exceptions=True)

    async def maintain(self):
        while True:
            try:
                await asyncio.to_thread(self.cleanup)
                self.prepare_snapshots()
            except (OSError, ValueError):
                logger.error("Audio maintenance failed; will retry on the next interval")
            await asyncio.sleep(3600)

    def file(self, asset: dict) -> Path | None:
        key = asset.get("storage_key")
        if not key:
            return None
        path = self.root / key
        if not path.is_relative_to(self.root) or not path.is_file():
            return None
        return path

    def storage_bytes(self) -> int:
        return sum(path.stat().st_size for root in (self.root, self.temporary)
                   for path in root.rglob("*") if path.is_file())

    def acquire_file(self, asset: dict) -> Path | None:
        with self.file_lock:
            path = self.file(asset)
            if path:
                self.readers[asset["id"]] = self.readers.get(asset["id"], 0) + 1
            return path

    def release_file(self, asset_id: str):
        with self.file_lock:
            self.readers[asset_id] = max(0, self.readers.get(asset_id, 1) - 1)

    def cleanup(self):
        now = time.time()
        self.store.sync_episodes()
        library = self.store.library()
        protected = {entry["asset_id"] for entry in library["entries"] if entry["pinned"]}
        protected.update(library["queue"])
        if library["feed_enabled"]:
            protected.update(entry["asset_id"] for entry in library["entries"][:100]
                             if entry["pinned"] or entry["added_at"] > now - 90 * DAY)
        total = self.storage_bytes()
        for asset in sorted(self.store.assets(), key=lambda asset: asset["last_access"]):
            if asset["id"] in protected or asset["id"] in self.tasks:
                continue
            with self.file_lock:
                if self.readers.get(asset["id"]):
                    continue
                asset = self.store.asset(asset["id"])
                path = self.file(asset)
                if (path and asset["protect_until"] < now
                        and (asset["last_access"] < now - 30 * DAY or total > self.soft_bytes)):
                    total -= path.stat().st_size
                    path.unlink(missing_ok=True)
                    self.store.update_asset(asset["id"], storage_key=None,
                                            state="expired" if asset["kind"] == "tts" else "available")
                    if asset["kind"] == "tts" and (job := self.store.job(asset["id"])):
                        self.store.update_job(job["id"], state="expired")
        for path in self.root.glob("*/*.part*"):
            if path.parent.name not in self.tasks and path.stat().st_mtime < now - DAY:
                path.unlink(missing_ok=True)
        for path in self.temporary.iterdir():
            if path.name not in self.tasks and now - path.stat().st_mtime > DAY:
                shutil.rmtree(path, ignore_errors=True)

    def _register(self, workflow_id: str, item: Item, kind: str, asset_id: str, **extra):
        now = time.time()
        asset = {
            "id": asset_id, "workflow_id": workflow_id, "guid": item.guid, "kind": kind,
            "title": item.title, "source": item.source, "link": item.link,
            "published": item.published.isoformat() if item.published else None,
            "metadata": item.podcast.model_dump_json() if item.podcast else "{}",
            "mime": "audio/mpeg", "state": "queued", "created_at": now, "last_access": now,
            **extra,
        }
        self.store.put_asset(asset)

    async def catalog(self) -> list[dict]:
        state = self.app.state
        async with state.state_lock:
            snapshots = [(wf, state.pollers.get(wf.id)) for wf in state.workflows.values()
                         if not wf.token_env]
            subscriptions = state.subscriptions
        def register():
            subscribed = {sub.workflow_id for sub in subscriptions}
            active_keys = {wf.id: active_source_keys(wf, subscriptions) for wf, _ in snapshots}
            for workflow, poller in snapshots:
                if poller is None or workflow.id not in subscribed:
                    continue
                for entry in poller.store.latest_entries(
                    workflow.keep_latest, active_keys[workflow.id],
                ):
                    if not entry_is_visible(workflow, entry, active_keys[workflow.id]):
                        continue
                    item = entry.item
                    if not item.audio:
                        continue
                    enclosure = next((a for a in item.audio if a.mime_type in {
                        "audio/mpeg", "audio/mp4", "audio/aac", "audio/ogg",
                    }), item.audio[0])
                    asset_id = native_id(workflow.id, item.guid)
                    self._register(workflow.id, item, "native", asset_id,
                                   upstream=enclosure.url, mime=enclosure.mime_type,
                                   byte_length=enclosure.byte_length, state="available",
                                   duration=item.podcast.duration_seconds if item.podcast else None)
                    self.store.update_asset(asset_id, upstream=enclosure.url,
                                            metadata=item.podcast.model_dump_json()
                                            if item.podcast else "{}")
                    if not self.file(self.store.asset(asset_id)):
                        self.store.update_asset(
                            asset_id, mime=enclosure.mime_type, byte_length=enclosure.byte_length,
                            duration=item.podcast.duration_seconds if item.podcast else None,
                        )
            allowed = {workflow.id for workflow, _ in snapshots} & subscribed
            source_keys = self.store.source_keys()
            return [self.public_asset(asset) for asset in self.store.assets()
                    if asset["workflow_id"] in allowed and entry_is_visible(
                        next(workflow for workflow, _ in snapshots
                             if workflow.id == asset["workflow_id"]),
                        SimpleNamespace(
                            source_key=source_keys.get((asset["workflow_id"], asset["guid"])),
                            item=SimpleNamespace(link=asset["link"]),
                        ),
                        active_keys[asset["workflow_id"]],
                    )]
        return await asyncio.to_thread(register)

    def public_asset(self, asset: dict) -> dict:
        metadata = json.loads(asset["metadata"])
        metadata.pop("image_url", None)
        job = self.store.job(asset["id"]) if asset["kind"] == "tts" else None
        return {key: asset[key] for key in (
            "id", "workflow_id", "guid", "kind", "title", "source", "link", "published",
            "duration", "byte_length", "mime", "created_at",
        )} | {"metadata": metadata, "state": job["state"] if job else asset["state"],
              "completed_segments": job["completed"] if job else None,
              "total_segments": len(json.loads(job["segments"])) if job else None,
              "error": job["error"] if job else None,
              "estimated_seconds": narration_seconds(job["text_snapshot"]) if job else None,
              "media_url": f"/reader/api/audio/assets/{asset['id']}/media",
              "artwork_url": f"/reader/api/audio/assets/{asset['id']}/artwork"
              if json.loads(asset["metadata"]).get("image_url") else None,
              "cached": bool(self.file(asset))}

    def resolve_model(self) -> ResolvedAI:
        providers = self.app.state.audio_providers
        preferred_provider = os.getenv("RSS_PIPELINE_TTS_PROVIDER")
        preferred_model = os.getenv("RSS_PIPELINE_TTS_MODEL", "gemini-3.8-flash-tts")
        for provider in providers.values():
            if (not preferred_provider or provider.id == preferred_provider) and any(
                model.id == preferred_model for model in provider.models
            ):
                return ResolvedAI(provider, preferred_model)
        raise ValueError("tts_not_configured")

    async def request(self, workflow_id: str, item: Item, *, user_id: str | None = None) -> dict:
        async with self.mutation_lock:
            model = self.resolve_model()
            text = narration_text(item)
            if len(text) > 30000:
                raise ValueError("article_too_long")
            asset_id = hashlib.sha256(
                f"{workflow_id}\0{item.guid}\0{text}\0Kore\0{NORMALIZER_VERSION}\0"
                f"{model.provider.id}\0{model.model}".encode()
            ).hexdigest()
            existing = await asyncio.to_thread(self.store.asset, asset_id)
            if existing:
                await asyncio.to_thread(self.store.set_library, asset_id, True)
                return self.public_asset(existing)
            if len(self.tasks) >= 10:
                raise ValueError("queue_full")
            if await asyncio.to_thread(self.storage_bytes) + len(text) * 15000 > self.hard_bytes:
                raise ValueError("storage_full")
            if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
                raise ValueError("encoder_unavailable")
            metadata = item.podcast.model_dump() if item.podcast else {}
            metadata["omissions"] = narration_omissions(item)
            await asyncio.to_thread(self._register, workflow_id, item, "tts", asset_id,
                                    metadata=json.dumps(metadata))
            job_id = uuid4().hex
            await asyncio.to_thread(self.store.create_job, {
                "id": job_id, "asset_id": asset_id, "text_snapshot": text,
                "segments": json.dumps(split_narration(text), ensure_ascii=False),
                "ai": AIReference(provider=model.provider.id, model=model.model).model_dump_json(),
                "state": "queued", "user_id": user_id,
            })
            await asyncio.to_thread(self.store.set_library, asset_id, True)
            self.schedule(asset_id, lambda: self.generate(asset_id))
            return self.public_asset(self.store.asset(asset_id))

    def schedule(self, key, coroutine):
        if key in self.tasks:
            return
        task = asyncio.create_task(coroutine(), name="audio-" + key[:12])
        self.tasks[key] = task
        task.add_done_callback(lambda _: self.tasks.pop(key, None))

    async def retry(self, asset_id: str, *, user_id: str | None = None):
        async with self.mutation_lock:
            job = await asyncio.to_thread(self.store.job, asset_id)
            if not job or job["state"] in ACTIVE_STATES or job["state"] == "ready":
                return
            if len(self.tasks) >= 10:
                raise ValueError("queue_full")
            if await asyncio.to_thread(self.storage_bytes) >= self.hard_bytes:
                raise ValueError("storage_full")
            await asyncio.to_thread(self.store.update_job, job["id"], state="queued", error=None,
                                    user_id=user_id)
            self.schedule(asset_id, lambda: self.generate(asset_id))

    async def cancel(self, asset_id: str):
        task = self.tasks.get(asset_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        job = await asyncio.to_thread(self.store.job, asset_id)
        if job and job["state"] != "ready":
            await asyncio.to_thread(self.store.update_job, job["id"], state="cancelled", error=None)

    async def generate(self, asset_id: str):
        job = self.store.job(asset_id)
        asset = self.store.asset(asset_id)
        # Persist the initiator on the job so retries and restarts do not inherit
        # whichever HTTP task happens to schedule the worker later.
        with usage_scope(
            UsageStore(self.store.database), actor_kind="user" if job["user_id"] else "system",
            user_id=job["user_id"], feed_id=asset["workflow_id"], guid=asset["guid"], kind="tts",
        ):
            await self._generate(asset_id, job)

    async def _generate(self, asset_id: str, job: dict):
        usage = json.loads(job["usage"])
        try:
            async with self.semaphore:
                reference = AIReference.model_validate_json(job["ai"])
                provider = self.app.state.audio_providers.get(reference.provider)
                if provider is None:
                    raise ValueError("tts_not_configured")
                model = ResolvedAI(provider, reference.model)
                client = self.app.state.audio_ai
                folder = self.temporary / asset_id
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                segments = json.loads(job["segments"])
                self.store.update_job(job["id"], state="generating", error=None)
                paths = []
                for index, segment in enumerate(segments):
                    pcm = folder / f"{index:04d}.pcm"
                    if not await asyncio.to_thread(cached_pcm, pcm, segment):
                        if await asyncio.to_thread(self.storage_bytes) + (36 << 20) > self.hard_bytes:
                            raise ValueError("storage_full")
                        for attempt in range(4):
                            submission = {"segment": index, "attempt": attempt + 1,
                                          "characters": len(segment), "state": "submitted"}
                            usage.append(submission)
                            self.store.update_job(job["id"], usage=json.dumps(usage))
                            try:
                                chunk = await client.synthesize(model, segment, "Kore")
                                submission.update(state="received", usage=chunk.usage)
                                self.store.update_job(job["id"], usage=json.dumps(usage))
                                if chunk.format == "wav":
                                    wav = folder / "chunk.wav"
                                    wav.write_bytes(chunk.data)
                                    await run_media_tool(
                                        "ffmpeg", "-v", "error", "-y", "-protocol_whitelist",
                                        "file,pipe", "-i", str(wav), "-ac", "1", "-ar", "24000",
                                        "-f", "s16le", str(pcm.with_suffix(".part")),
                                    )
                                    wav.unlink(missing_ok=True)
                                else:
                                    pcm.with_suffix(".part").write_bytes(chunk.data)
                                size = pcm.with_suffix(".part").stat().st_size
                                duration = size / PCM_BYTES_PER_SECOND
                                estimate = narration_seconds(segment)
                                if (not 4800 <= size <= 18 << 20 or size % 2
                                        or duration < estimate * 0.25
                                        or duration > max(15, estimate * 4)):
                                    raise ValueError("invalid_audio")
                                manifest = {"text_hash": hashlib.sha256(segment.encode()).hexdigest(),
                                            "pcm_hash": hashlib.sha256(pcm.with_suffix(".part").read_bytes()).hexdigest(),
                                            "duration": duration}
                                pcm.with_suffix(".part").replace(pcm)
                                pcm.with_suffix(".json").write_text(json.dumps(manifest))
                                break
                            except Exception as exc:
                                uncertain = _uncertain_request(exc)
                                if submission["state"] == "submitted":
                                    submission.update(state="uncertain" if uncertain else "failed",
                                                      possible_duplicate_billing=uncertain)
                                    self.store.update_job(job["id"], usage=json.dumps(usage))
                                delay = _retry_delay(exc, attempt) if attempt < 3 else None
                                if delay is None:
                                    raise
                                await asyncio.sleep(delay)
                    paths.append(pcm)
                    self.store.update_job(job["id"], completed=index + 1)
                self.store.update_job(job["id"], state="encoding")
                joined = folder / "joined.pcm"
                needed = sum(path.stat().st_size for path in paths) * 1.2
                if await asyncio.to_thread(self.storage_bytes) + needed > self.hard_bytes:
                    raise ValueError("storage_full")
                def concatenate():
                    with joined.open("wb") as output:
                        for index, path in enumerate(paths):
                            if index:
                                output.write(b"\0" * int(PCM_BYTES_PER_SECOND * 0.2))
                            with path.open("rb") as source:
                                shutil.copyfileobj(source, output)
                await asyncio.to_thread(concatenate)
                target_dir = self.root / asset_id
                target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = target_dir / "episode.mp3"
                temporary = target_dir / "episode.part.mp3"
                await run_media_tool(
                    "ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1",
                    "-i", str(joined), "-af", "loudnorm=I=-19:TP=-1:LRA=11",
                    "-ar", "24000", "-ac", "1", "-codec:a", "libmp3lame", "-b:a", "64k",
                    "-map_metadata", "-1", str(temporary),
                )
                duration, mime = await probe_audio(temporary)
                temporary.replace(target)
                self.store.update_asset(asset_id, storage_key=str(target.relative_to(self.root)),
                                        state="ready", duration=duration, mime=mime,
                                        byte_length=target.stat().st_size)
                self.store.update_job(job["id"], state="ready", error=None)
                self.store.sync_episodes()
                joined.unlink(missing_ok=True)
        except asyncio.CancelledError:
            self.store.update_job(job["id"], state="failed", error="interrupted")
            raise
        except Exception as exc:
            code = str(exc) if isinstance(exc, ValueError) and str(exc) in {
                "tts_not_configured", "invalid_audio", "unsupported_audio", "storage_full",
            } else "generation_failed"
            self.store.update_job(job["id"], state="failed", error=code)
        finally:
            (self.root / asset_id / "episode.part.mp3").unlink(missing_ok=True)

    async def snapshot(self, asset_id: str):
        try:
            async with self.snapshot_semaphore:
                asset = self.store.asset(asset_id)
                if asset is None or self.file(asset):
                    return
                if not self.store.in_library(asset_id) or not self.store.library()["feed_enabled"]:
                    self.store.update_asset(asset_id, state="available")
                    return
                if await asyncio.to_thread(self.storage_bytes) + self.native_max_bytes > self.hard_bytes:
                    raise ValueError("storage_full")
                folder = self.root / asset_id
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = folder / "native.audio"
                temporary = folder / "native.part"
                self.store.update_asset(asset_id, state="downloading")
                await self.media.download(asset["upstream"], temporary, self.native_max_bytes)
                duration, mime = await probe_audio(temporary)
                temporary.replace(target)
                self.store.update_asset(asset_id, storage_key=str(target.relative_to(self.root)),
                                        state="cached", mime=mime, duration=duration,
                                        byte_length=target.stat().st_size)
                self.store.sync_episodes()
        except asyncio.CancelledError:
            self.store.update_asset(asset_id, state="available")
            raise
        except Exception:
            self.store.update_asset(asset_id, state="snapshot_failed")
        finally:
            (self.root / asset_id / "native.part").unlink(missing_ok=True)

    def prepare_snapshots(self):
        library = self.store.library()
        if not library["feed_enabled"]:
            return
        for entry in library["entries"][:100]:
            asset = self.store.asset(entry["asset_id"])
            if (asset and asset["kind"] == "native" and not self.file(asset)
                    and asset["state"] != "snapshot_failed"
                    and (entry["pinned"] or entry["added_at"] > time.time() - 90 * DAY)):
                self.schedule(asset["id"], lambda asset_id=asset["id"]: self.snapshot(asset_id))

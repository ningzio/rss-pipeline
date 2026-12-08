"""Bounded public-media gateway; validate DNS and every redirect on the socket path."""

import asyncio
import re
from pathlib import Path

import aiohttp
from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from yarl import URL

from .network import _public_url

MEDIA_HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
                 "X-Content-Type-Options": "nosniff"}


class LeasedFileResponse(FileResponse):
    def __init__(self, path, release, **kwargs):
        super().__init__(path, **kwargs)
        self.release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


class PublicMedia:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    async def open(self, url: str, method="GET", headers=None):
        target = URL(url)
        for hop in range(4):
            _public_url(target)
            response = await self.session.request(
                method, target, headers={"Accept-Encoding": "identity", **(headers or {})},
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=None, connect=15, sock_read=30),
                auto_decompress=False,
            )
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.release()
                if hop == 3 or not location:
                    raise ValueError("invalid media redirect")
                target = target.join(URL(location))
                continue
            return response
        raise ValueError("invalid media response")

    async def download(self, url: str, target: Path, max_bytes: int):
        response = await self.open(url)
        try:
            if response.status != 200 or not response.headers.get("Content-Type", "").lower().startswith(
                ("audio/", "application/octet-stream")
            ):
                raise ValueError("invalid media")
            if response.content_length and response.content_length > max_bytes:
                raise ValueError("oversized media")
            size = 0
            with target.open("wb") as output:
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("oversized media")
                    output.write(chunk)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            response.release()

    async def proxy(self, url: str, request: Request, *, image=False, max_bytes=256 << 20) -> Response:
        headers = {}
        if value := request.headers.get("range"):
            if not re.fullmatch(r"bytes=(?:[0-9]{1,16}-[0-9]{0,16}|-[0-9]{1,16})", value):
                raise HTTPException(416, headers=MEDIA_HEADERS)
            headers["Range"] = value
            if value := request.headers.get("if-range"):
                headers["If-Range"] = value
        try:
            response = await self.open(url, request.method, headers)
        except (ValueError, aiohttp.ClientError, TimeoutError):
            raise HTTPException(502, "音频暂时无法连接，请重试", headers=MEDIA_HEADERS) from None
        mime = response.headers.get("Content-Type", "").partition(";")[0].lower()
        maximum = 4 << 20 if image else max_bytes
        if response.status not in {200, 206, 416} or (
            response.status != 416 and not mime.startswith("image/" if image else "audio/")
        ) or (response.content_length and response.content_length > maximum):
            response.release()
            raise HTTPException(502, "媒体格式或大小不受支持", headers=MEDIA_HEADERS)
        forwarded = dict(MEDIA_HEADERS)
        for key in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                    "ETag", "Last-Modified"):
            if key in response.headers:
                forwarded[key] = response.headers[key]
        if request.method == "HEAD" or response.status == 416:
            response.release()
            return Response(status_code=response.status, headers=forwarded)
        async def stream():
            size = 0
            try:
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > maximum:
                        break
                    yield chunk
            except (aiohttp.ClientError, TimeoutError, asyncio.CancelledError):
                return
            finally:
                response.release()
        return StreamingResponse(stream(), status_code=response.status, headers=forwarded)

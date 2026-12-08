import asyncio
import ipaddress
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from multidict import CIMultiDict
from yarl import URL

# Feed XML can include years of podcast show notes. Bound the decompressed
# body while leaving room for large feeds; article fetches keep smaller limits.
MAX_FEED_BYTES = 16 << 20


@dataclass(frozen=True)
class FetchResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str


class Fetcher(Protocol):
    async def get(
        self, url: str, *, headers: Mapping[str, str] | None = None, max_bytes: int
    ) -> FetchResponse: ...


class LimitedFetcher:
    """Bound all source, inspection and full-text requests in this worker."""

    def __init__(self, fetcher: Fetcher, limit: int = 6):
        self.fetcher = fetcher
        self.semaphore = asyncio.Semaphore(limit)

    async def get(self, url: str, *, headers=None, max_bytes: int) -> FetchResponse:
        async with self.semaphore:
            return await self.fetcher.get(url, headers=headers, max_bytes=max_bytes)


def _public_ip(host: str) -> None:
    address = ipaddress.ip_address(host)
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ValueError("URL resolves to a non-public address")


class PublicResolver(AbstractResolver):
    async def resolve(
        self, host: str, port: int = 0, family: int = socket.AF_UNSPEC
    ) -> list[ResolveResult]:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM
        )
        result = []
        for address_family, _, protocol, _, address in addresses:
            _public_ip(address[0])
            result.append(
                {
                    "hostname": host,
                    "host": address[0],
                    "port": port,
                    "family": address_family,
                    "proto": protocol,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        return result

    async def close(self) -> None:
        return None


def public_connector() -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector(resolver=PublicResolver(), limit=30, limit_per_host=4)


def _public_url(url: URL) -> None:
    if url.scheme not in {"http", "https"} or not url.host or url.user is not None:
        raise ValueError("expected a public HTTP(S) URL without credentials")
    try:
        address = ipaddress.ip_address(url.host)
    except ValueError:
        return
    _public_ip(str(address))


class PublicFetcher:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session

    async def get(
        self, url: str, *, headers: Mapping[str, str] | None = None, max_bytes: int
    ) -> FetchResponse:
        target = URL(url)
        async with asyncio.timeout(15):
            for hop in range(4):
                _public_url(target)
                async with self.session.get(
                    target, headers=headers, allow_redirects=False
                ) as reply:
                    if reply.status in {301, 302, 303, 307, 308}:
                        if hop == 3 or not reply.headers.get("Location"):
                            raise ValueError("invalid or excessive redirects")
                        target = target.join(URL(reply.headers["Location"]))
                        continue
                    body = bytearray()
                    if reply.status == 200:
                        async for chunk in reply.content.iter_chunked(65536):
                            body.extend(chunk)
                            if len(body) > max_bytes:
                                raise ValueError("HTTP response exceeds size limit")
                    return FetchResponse(
                        reply.status, CIMultiDict(reply.headers), bytes(body), str(reply.url)
                    )
        raise RuntimeError("HTTP request ended without a response")

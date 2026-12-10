"""Outbound HTTP that can't be pointed at this machine or the local network.

Every request Hunt Desk makes (feeds, and article pages you paste in) goes through here. The host
is resolved first, and the request is refused if any address it resolves to is loopback, private,
link-local, or otherwise not on the public internet. Redirects are followed by hand so each hop
is checked the same way.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from huntdesk import __version__

USER_AGENT = f"HuntDesk/{__version__} (+local feed reader)"
MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class BlockedAddress(Exception):
    """The address points somewhere Hunt Desk won't fetch from."""


class FetchError(Exception):
    """The page couldn't be fetched. The message is safe to show to the user."""


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    headers: httpx.Headers
    body: bytes


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_public_ip(ip.ipv4_mapped)
    return ip.is_global and not ip.is_multicast


def _resolve_sync(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise BlockedAddress("Only http and https addresses can be fetched.")
    host = parts.hostname
    if not host:
        raise BlockedAddress("That address has no host name.")
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(
        (".localhost", ".local", ".internal", ".lan", ".home.arpa")
    ):
        raise BlockedAddress("Addresses on this computer or the local network can't be fetched.")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [str(literal)]
    else:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            addresses = await asyncio.to_thread(_resolve_sync, host, port)
        except OSError as exc:
            raise FetchError(f"Couldn't find {host}.") from exc
    for address in addresses:
        if not is_public_ip(ipaddress.ip_address(address.split("%")[0])):
            raise BlockedAddress(
                "That address points at this computer or a private network, so it was not fetched."
            )


def fixture_transport(folder: Path) -> httpx.MockTransport:
    """Answer requests from files: https://host/path -> folder/host/path. Test use only."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/") or "index"
        target = (folder / request.url.host / path).resolve()
        if folder.resolve() not in target.parents or not target.is_file():
            return httpx.Response(404, text="not found")
        return httpx.Response(200, content=target.read_bytes())

    return httpx.MockTransport(handler)


class SafeFetcher:
    def __init__(
        self,
        fixture_dir: Path | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """`fixture_dir` serves every request from files and skips address checks (end-to-end
        tests). `transport` swaps the network for a fake but keeps the checks (unit tests)."""
        self._fixtures = fixture_dir
        if fixture_dir:
            transport = fixture_transport(fixture_dir)
        self._client = httpx.AsyncClient(
            timeout=TIMEOUT,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def check(self, url: str) -> None:
        """Raise BlockedAddress if `url` points somewhere Hunt Desk won't fetch from."""
        if self._fixtures is None:
            await check_url(url)

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> FetchResult:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if self._fixtures is None:
                await check_url(current)
            try:
                async with self._client.stream("GET", current, headers=headers) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError("The site sent a redirect with no destination.")
                        current = urljoin(current, location)
                        continue
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise FetchError("The page is too large to fetch.")
                    return FetchResult(
                        url=current,
                        status=response.status_code,
                        headers=response.headers,
                        body=bytes(body),
                    )
            except httpx.TimeoutException as exc:
                raise FetchError("The site took too long to answer.") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"Couldn't connect ({type(exc).__name__}).") from exc
        raise FetchError("Too many redirects.")

from __future__ import annotations

import asyncio
import ipaddress

import httpx
import pytest

import huntdesk.netguard as ng
from huntdesk.netguard import BlockedAddress, SafeFetcher, check_url, is_public_ip


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "224.0.0.1",
    ],
)
def test_internal_addresses_are_not_public(ip: str) -> None:
    assert not is_public_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_internet_addresses_are_public(ip: str) -> None:
    assert is_public_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8742/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://printer.local/",
        "file:///etc/passwd",
        "gopher://example.com/",
    ],
)
def test_local_and_odd_urls_are_blocked(url: str) -> None:
    with pytest.raises(BlockedAddress):
        asyncio.run(check_url(url))


def test_hostname_resolving_to_private_ip_is_blocked(monkeypatch) -> None:
    monkeypatch.setattr(ng, "_resolve_sync", lambda host, port: ["93.184.215.14", "10.0.0.5"])
    with pytest.raises(BlockedAddress):
        asyncio.run(check_url("https://sneaky.example.com/"))


def test_redirect_to_localhost_is_blocked(monkeypatch) -> None:
    def resolve(host: str, port: int) -> list[str]:
        return ["93.184.215.14"]

    monkeypatch.setattr(ng, "_resolve_sync", resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8742/"})
        return httpx.Response(200, text="should never be reached")

    async def go() -> None:
        fetcher = SafeFetcher(transport=httpx.MockTransport(handler))
        try:
            await fetcher.get("https://public.example.com/feed")
        finally:
            await fetcher.aclose()

    with pytest.raises(BlockedAddress):
        asyncio.run(go())


def test_oversized_responses_are_cut_off(monkeypatch) -> None:
    monkeypatch.setattr(ng, "_resolve_sync", lambda host, port: ["93.184.215.14"])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 5000)

    async def go() -> None:
        fetcher = SafeFetcher(transport=httpx.MockTransport(handler))
        try:
            await fetcher.get("https://big.example.com/", max_bytes=1000)
        finally:
            await fetcher.aclose()

    with pytest.raises(ng.FetchError):
        asyncio.run(go())

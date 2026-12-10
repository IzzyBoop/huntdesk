"""Search links for an indicator on public threat-intel sites. Hunt Desk only builds the links;
nothing is looked up or uploaded until the hunter opens one."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from huntdesk.iocs import host_of


@dataclass(frozen=True)
class Pivot:
    site: str
    url: str


def _q(value: str) -> str:
    return quote(value, safe="")


def pivot_links(kind: str, value: str) -> list[Pivot]:
    v = value.strip()
    if kind in {"sha256", "sha1", "md5"}:
        return [
            Pivot("VirusTotal", f"https://www.virustotal.com/gui/file/{_q(v)}"),
            Pivot(
                "MalwareBazaar", f"https://bazaar.abuse.ch/browse.php?search={_q(kind + ':' + v)}"
            ),
            Pivot("ThreatFox", f"https://threatfox.abuse.ch/browse.php?search={_q('ioc:' + v)}"),
        ]
    if kind in {"ipv4", "ipv6"}:
        return [
            Pivot("VirusTotal", f"https://www.virustotal.com/gui/ip-address/{_q(v)}"),
            Pivot("urlscan", f"https://urlscan.io/search/#{_q('page.ip:' + v)}"),
            Pivot("Shodan", f"https://www.shodan.io/host/{_q(v)}"),
            Pivot("ThreatFox", f"https://threatfox.abuse.ch/browse.php?search={_q('ioc:' + v)}"),
        ]
    if kind == "domain":
        return [
            Pivot("VirusTotal", f"https://www.virustotal.com/gui/domain/{_q(v)}"),
            Pivot("urlscan", f"https://urlscan.io/search/#{_q('page.domain:' + v)}"),
            Pivot("crt.sh", f"https://crt.sh/?q={_q(v)}"),
            Pivot("ThreatFox", f"https://threatfox.abuse.ch/browse.php?search={_q('ioc:' + v)}"),
        ]
    if kind == "url":
        host = host_of(v)
        links = [Pivot("VirusTotal", f"https://www.virustotal.com/gui/search/{_q(_q(v))}")]
        if host:
            links.append(
                Pivot("urlscan", f"https://urlscan.io/search/#{_q('page.domain:' + host)}")
            )
            links.append(Pivot("crt.sh", f"https://crt.sh/?q={_q(host)}"))
        return links
    return []

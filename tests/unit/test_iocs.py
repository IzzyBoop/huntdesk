from __future__ import annotations

import pytest

from huntdesk.iocs import (
    FoundIOC,
    classify,
    defang,
    extract,
    looks_like_a_name,
    merge,
    refang,
    to_csv,
)
from huntdesk.pivots import pivot_links


@pytest.mark.parametrize(
    ("raw", "real"),
    [
        ("hxxps://evil[.]com/a", "https://evil.com/a"),
        ("hxxp[:]//evil(.)com", "http://evil.com"),
        ("evil[dot]com", "evil.com"),
        ("bad[@]evil[.]com", "bad@evil.com"),
        ("1.2.3[.]4", "1.2.3.4"),
        ("fxp://files[.]evil[.]net", "ftp://files.evil.net"),
    ],
)
def test_refang(raw: str, real: str) -> None:
    assert refang(raw) == real


def test_defang_each_kind() -> None:
    assert defang("https://evil.com/a.b", "url") == "hxxps[:]//evil[.]com/a.b"
    assert defang("evil.com", "domain") == "evil[.]com"
    assert defang("45.83.12.7", "ipv4") == "45[.]83[.]12[.]7"
    assert defang("bad@evil.com", "email") == "bad[@]evil[.]com"
    assert defang("C:\\evil.exe", "file_path") == "C:\\evil.exe"


def test_extract_finds_each_kind_once() -> None:
    text = """
    Hash 9F86D081884C7D659A2FEAA0C55AD015A3BF4F1B2B0B822CD15D6C15B0F00A08 and again
    9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08.
    SHA1 a94a8fe5ccb19ba61c4c0873d391e987982fbbd3, MD5 5d41402abc4b2a76b9719d911017c592.
    C2 at 45.83.12[.]7 and hxxps://cdn[.]bad-site[.]com/x?y=1. Mail from ops[@]bad-site[.]com.
    Backup domain stealer-drop[.]net. IPv6 2a01:4f8:c17:1::5.
    """
    found = extract(text)
    assert found == [
        FoundIOC("sha256", "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"),
        FoundIOC("sha1", "a94a8fe5ccb19ba61c4c0873d391e987982fbbd3"),
        FoundIOC("md5", "5d41402abc4b2a76b9719d911017c592"),
        FoundIOC("url", "https://cdn.bad-site.com/x?y=1"),
        FoundIOC("email", "ops@bad-site.com"),
        FoundIOC("ipv4", "45.83.12.7"),
        FoundIOC("ipv6", "2a01:4f8:c17:1::5"),
        FoundIOC("domain", "stealer-drop.net"),
    ]


def test_extract_skips_noise() -> None:
    text = """
    Private 10.0.0.5, 192.168.1.20, loopback 127.0.0.1, version 1.2.3, time 10:30:45.
    Files: payload.exe, install.sh, notes.md, invoice.zip. Reference https://attack.mitre.org/x
    and github.com/someone. Zero hash 00000000000000000000000000000000.
    """
    assert extract(text) == []


def test_extension_like_endings_count_when_defanged() -> None:
    assert extract("drop site evil[.]zip") == [FoundIOC("domain", "evil.zip")]
    assert extract("drop file evil.zip") == []


def test_extract_ignores_the_articles_own_site() -> None:
    text = "Read more at https://blog.vendor.com/post and blog.vendor.com, C2 c2-node.ru"
    found = extract(text, ignore_domains=frozenset({"blog.vendor.com"}))
    assert found == [FoundIOC("domain", "c2-node.ru")]


def test_merge_marks_claudes_extra_suggestions() -> None:
    found = [FoundIOC("domain", "stealer-drop.net")]
    proposed = [
        ("domain", "stealer-drop[.]net", "backup C2"),
        ("domain", "invented.example", "a guess"),
        ("file_path", "/Users/Shared/.updater", "second stage"),
        ("not-a-type", "x", "odd"),
    ]
    text = "Backup stealer-drop[.]net. Drops /Users/Shared/.updater."
    rows = merge(found, proposed, text)
    by_value = {r.value: r for r in rows}
    assert by_value["stealer-drop.net"].in_article
    assert by_value["stealer-drop.net"].context == "backup C2"
    assert by_value["stealer-drop.net"].defanged == "stealer-drop[.]net"
    assert not by_value["invented.example"].in_article
    assert by_value["/Users/Shared/.updater"].in_article
    assert by_value["x"].type == "other"
    assert rows[0].value == "stealer-drop.net"  # what's in the article comes first


def test_csv_cannot_smuggle_formulas() -> None:
    rows = merge([], [("command_line", "=HYPERLINK(1)", "-x")], "")
    out = to_csv(rows)
    assert out.splitlines()[0] == "type,value,defanged,source,context"
    assert "'=HYPERLINK(1)" in out
    assert ",'-x" in out
    assert "suggested" in out


def test_pivot_links_only_build_searches() -> None:
    sites = [p.site for p in pivot_links("sha256", "ab" * 32)]
    assert sites == ["VirusTotal", "MalwareBazaar", "ThreatFox"]
    domain = pivot_links("domain", "evil.com")
    assert domain[0].url == "https://www.virustotal.com/gui/domain/evil.com"
    assert any(p.site == "crt.sh" for p in domain)
    ip = pivot_links("ipv4", "45.83.12.7")
    assert any(p.url == "https://www.shodan.io/host/45.83.12.7" for p in ip)
    url = pivot_links("url", "https://evil.com/a?b=c")
    assert url[0].url == (
        "https://www.virustotal.com/gui/search/https%253A%252F%252Fevil.com%252Fa%253Fb%253Dc"
    )
    assert pivot_links("mutex", "Global\\x") == []


def test_field_names_and_cloud_apis_are_not_domains() -> None:
    text = "Query file.name and dns.question.name; calls https://management.azure.com/ too."
    assert extract(text) == []
    assert extract("C2 at evil[.]name") == [FoundIOC("domain", "evil.name")]


# Seen on a real lead: an IIS/ASP.NET write-up listed asp.net and vb.net as domains.
NEMESIS_TEXT = (
    "NemesIIS is a pre-auth RCE in IIS for ASP.NET apps. The payload is compiled as VB.NET, "
    "then System.Net.Http pulls the next stage. Contoso.NET's own product is unaffected. "
    "The C2 sat at update-iis[.]net and cdn-iis.net."
)


def test_product_and_code_names_are_not_domains() -> None:
    found = [f.value for f in extract(NEMESIS_TEXT) if f.type == "domain"]
    assert found == ["update-iis.net", "cdn-iis.net"]


def test_a_capitalised_name_counts_when_also_written_as_a_domain() -> None:
    text = "ZETA.IO hosted it. Block zeta.io at the proxy."
    assert [f.value for f in extract(text)] == ["zeta.io"]
    assert [f.value for f in extract("They pivoted through Foo.IO and Bar.Net.")] == []
    assert [f.value for f in extract("The domain asp[.]net was spoofed.")] == ["asp.net"]


def test_looks_like_a_name() -> None:
    assert looks_like_a_name("ASP.NET")
    assert looks_like_a_name("asp.net")  # listed, so even lower case is a name
    assert looks_like_a_name("Contoso.NET")
    assert not looks_like_a_name("asp[.]net")
    assert not looks_like_a_name("evil.net")
    assert not looks_like_a_name("Evil.net")  # only the ending's case matters
    assert not looks_like_a_name("Foo.IO", "foo.io is the C2")


def test_merge_drops_names_claude_proposed_as_domains() -> None:
    rows = merge([], [("domain", "ASP.NET", "framework"), ("domain", "evil.net", "C2")], "")
    assert [r.value for r in rows] == ["evil.net"]


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("hxxps://bad[.]example/x", "url"),
        ("ftp://files.example/a", "url"),
        ("ops@evil-mail.com", "email"),
        ("45.83.12.7", "ipv4"),
        ("2001:db8::1", "ipv6"),
        ("a" * 64, "sha256"),
        ("b" * 40, "sha1"),
        ("c" * 32, "md5"),
        ("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", "registry"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)", "user_agent"),
        ("cmd.exe /c whoami", "command_line"),
        ("C:\\Windows\\Temp\\x.dll", "file_path"),
        ("/tmp/.com.apple.dt.42", "file_path"),
        ("~/Library/LaunchAgents/com.x.plist", "file_path"),
        ("evil-cdn.net", "domain"),
        ("payload[.]zip", "domain"),  # defanged, so the writer meant a domain
        ("c2-backup[.]example", "domain"),  # even with an ending Hunt Desk doesn't know
        ("payload.zip", "file_name"),
        ("aspnet_filter.dll", "file_name"),
        ("ASP.NET", "other"),
        ("vb.net", "other"),
        ("hackedhacked", "other"),
        ("   ", "other"),
    ],
)
def test_classify_works_out_the_type(value: str, kind: str) -> None:
    assert classify(value) == kind

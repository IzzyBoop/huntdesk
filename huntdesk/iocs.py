"""Finds indicators of compromise in text, without AI, and switches them between "defanged"
(safe to paste: hxxp, example[.]com) and "refanged" (the real value).

Extraction is deliberately conservative: a domain only counts if its ending is a real top-level
domain, and endings that are also common file extensions (.exe, .sh, .zip …) only count when the
writer defanged them, which shows they meant a domain. Product and code names that look like
domains (ASP.NET, VB.NET, System.IO) are left out too: see `looks_like_a_name`.
"""

from __future__ import annotations

import csv
import io
import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

IOC_TYPES = (
    "sha256",
    "sha1",
    "md5",
    "ipv4",
    "ipv6",
    "domain",
    "url",
    "email",
    "file_name",
    "file_path",
    "registry",
    "mutex",
    "user_agent",
    "command_line",
    "other",
)
TYPE_LABELS = {
    "sha256": "SHA-256",
    "sha1": "SHA-1",
    "md5": "MD5",
    "ipv4": "IP",
    "ipv6": "IPv6",
    "domain": "Domain",
    "url": "URL",
    "email": "Email",
    "file_name": "File name",
    "file_path": "File path",
    "registry": "Registry",
    "mutex": "Mutex",
    "user_agent": "User agent",
    "command_line": "Command line",
    "other": "Other",
}
NETWORK_TYPES = frozenset({"ipv4", "ipv6", "domain", "url", "email"})
HASH_TYPES = frozenset({"sha256", "sha1", "md5"})

# Common real TLDs. Not exhaustive on purpose: a missed exotic TLD is better than a flood of
# file names reported as domains.
_TLDS = frozenset(
    """
    com net org info biz io co me xyz top site online club shop store live app dev cloud tech pro
    icu cc tk ml ga cf gq pw ws su ru cn uk de fr nl eu us ca au jp kr in br it es pl ua by kz ir
    tr vn id th my sg hk tw ch at be se no fi dk cz sk hu ro bg gr pt il ae sa za ng ke mx ar cl
    pe cx to ly nu tv fm am gg im is li lu lv lt ee md ge az uz kg tj tm mn pk bd lk np af iq sy
    jo lb qa kw om bh ye eg ma dz tn gov edu mil int name mobi asia tel travel work world today
    space website link click download zip mov ink fun buzz rest bar cam monster quest sbs cfd
    bond lol beauty hair skin makeup boats autos yachts homes motorcycles mom loan win bid men
    review stream trade date racing party science faith cricket accountant gdn host press support
    services solutions network systems digital agency company email center media news blog page
    one global run sh py rs so ai gl ms la ps
    """.split()  # noqa: SIM905 (a word list reads better than 200 quoted strings)
)
# Endings that are also everyday file extensions. They only count as domains when defanged.
# ".name" is here too: log field names like file.name and dns.question.name end with it.
_EXTENSION_TLDS = frozenset(
    {"zip", "mov", "sh", "py", "rs", "so", "ms", "ps", "app", "pl", "md", "name"}
)

_BENIGN_DOMAINS = frozenset(
    {
        "attack.mitre.org",
        "mitre.org",
        "virustotal.com",
        "www.virustotal.com",
        "urlscan.io",
        "bazaar.abuse.ch",
        "threatfox.abuse.ch",
        "abuse.ch",
        "github.com",
        "twitter.com",
        "x.com",
        "linkedin.com",
        "www.linkedin.com",
        "youtube.com",
        "www.youtube.com",
        "facebook.com",
        "w3.org",
        "www.w3.org",
        "schema.org",
        "example.com",
        "example.org",
        "example.net",
        "microsoft.com",
        "azure.com",
        "microsoftonline.com",
        "learn.microsoft.com",
        "google.com",
        "apple.com",
        "developer.apple.com",
        "support.apple.com",
        "wikipedia.org",
        "en.wikipedia.org",
        "nvd.nist.gov",
        "cve.org",
        "cve.mitre.org",
    }
)

# Product and programming names that end in a real top-level domain. Written in prose they're
# almost never an indicator, so they only count when defanged.
PRODUCT_NAMES = frozenset(
    {
        "asp.net",
        "vb.net",
        "ado.net",
        "dot.net",
        "system.net",
        "system.io",
        "socket.io",
        "microsoft.net",
    }
)

_DOT = r"(?:\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\)|\{dot\}|\s\[\.\]\s|\.)"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HEX = re.compile(r"(?<![0-9a-f])([0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{32})(?![0-9a-f])", re.I)
_URL = re.compile(
    r"(?:hxxps?|https?|fxp|ftp)(?:\[:\]|:)//[^\s<>\"'`)\]}]+(?:\][^\s<>\"'`)}]*)*", re.I
)
_EMAIL = re.compile(
    rf"[a-z0-9._%+-]+(?:@|\[@\]|\[at\]|\(at\))(?:{_LABEL}{_DOT})+[a-z]{{2,24}}", re.I
)
# A match followed by ".word" is part of a longer dotted name (System.Net.Http), not a domain.
_DOMAIN = re.compile(
    rf"(?<![a-z0-9@._/-])(?:{_LABEL}{_DOT})+[a-z]{{2,24}}(?![a-z0-9_-]|\.[a-z0-9])", re.I
)
_IPV4 = re.compile(
    rf"(?<![0-9.])(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:{_DOT}(?:25[0-5]|2[0-4]\d|1?\d?\d)){{3}}"
    r"(?![0-9]|\.\d)"
)
# Anything made of hex digits and at least two colons; ipaddress decides whether it's real.
_IPV6 = re.compile(r"(?<![0-9a-z:])(?=[0-9a-f:]*:[0-9a-f:]*:)[0-9a-f:]{3,39}(?![0-9a-z:])", re.I)


def refang(value: str) -> str:
    """Turn a defanged indicator back into its real form."""
    v = value.strip()
    v = re.sub(r"^hxxp", "http", v, flags=re.I)
    v = re.sub(r"^fxp", "ftp", v, flags=re.I)
    v = re.sub(r"\[:\]//|\[://\]", "://", v)
    v = re.sub(r"\s?\[\.\]\s?|\(\.\)|\{\.\}|\[dot\]|\(dot\)|\{dot\}", ".", v, flags=re.I)
    v = re.sub(r"\[@\]|\[at\]|\(at\)", "@", v, flags=re.I)
    return v


def defang(value: str, kind: str) -> str:
    """Make an indicator safe to paste: it won't turn into a link or resolve by accident."""
    if kind not in NETWORK_TYPES:
        return value
    v = value
    if kind == "url":
        v = re.sub(r"^http", "hxxp", v, flags=re.I)
        v = re.sub(r"^ftp", "fxp", v, flags=re.I)
        scheme, sep, rest = v.partition("://")
        host, slash, path = rest.partition("/")
        return f"{scheme}[:]//{host.replace('.', '[.]')}{slash}{path}" if sep else v
    if kind == "email":
        local, _, domain = v.partition("@")
        return f"{local}[@]{domain.replace('.', '[.]')}"
    if kind == "ipv6":
        return v.replace(":", "[:]")
    return v.replace(".", "[.]")


def _was_defanged(raw: str) -> bool:
    return refang(raw) != raw


def _good_domain(domain: str, defanged: bool) -> bool:
    tld = domain.rsplit(".", 1)[-1]
    if tld not in _TLDS:
        return False
    if tld in _EXTENSION_TLDS and not defanged:
        return False
    return domain not in _BENIGN_DOMAINS and not any(
        domain.endswith("." + b) for b in _BENIGN_DOMAINS
    )


def looks_like_a_name(raw: str, text: str = "") -> bool:
    """True when something that matched as a domain is really a product or code name.

    `raw` is the match as written. Names like ASP.NET, VB.NET, and System.IO are listed; past
    those, a dotted name whose ending is written in capitals ("Contoso.NET", "Foo.IO") is a
    name, unless the same text also writes it in lower case or defanged, which shows a domain
    was meant. Defanged values are always domains: the writer went out of their way.
    """
    if _was_defanged(raw):
        return False
    value = raw.lower().rstrip(".")
    if value in PRODUCT_NAMES:
        return True
    ending = raw.rstrip(".").rsplit(".", 1)[-1]
    if ending.islower():
        return False
    lowered = re.escape(value).replace(r"\.", _DOT)
    for m in re.finditer(rf"(?<![a-z0-9._-]){lowered}(?![a-z0-9_-])", text, re.I):
        written = m.group(0)
        if _was_defanged(written) or written.rsplit(".", 1)[-1].islower():
            return False
    return True


def _good_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


@dataclass(frozen=True)
class FoundIOC:
    type: str
    value: str


def normalize(kind: str, value: str) -> str:
    """The form two indicators are compared in."""
    v = refang(value).strip().rstrip(".,;:")
    if kind in HASH_TYPES or kind in {"domain", "email", "ipv4", "ipv6"}:
        return v.lower()
    return v


def extract(text: str, *, ignore_domains: frozenset[str] = frozenset()) -> list[FoundIOC]:
    """Every indicator in the text, in the order first seen, without duplicates."""
    seen: set[tuple[str, str]] = set()
    found: list[FoundIOC] = []
    hosts_in_urls: set[str] = set()

    def add(kind: str, value: str) -> None:
        key = (kind, normalize(kind, value))
        if key not in seen:
            seen.add(key)
            found.append(FoundIOC(kind, key[1]))

    for m in _HEX.finditer(text):
        h = m.group(1)
        if len(set(h.lower())) < 4:  # 000…0, ffff…f and friends
            continue
        add({64: "sha256", 40: "sha1", 32: "md5"}[len(h)], h)

    scrubbed = text
    for m in _URL.finditer(text):
        raw = m.group(0).rstrip(".,;:'\"")
        url = refang(raw)
        host = (urlsplit(url).hostname or "").lower()
        if not host:
            continue
        if host in ignore_domains or host in _BENIGN_DOMAINS:
            continue
        if any(host.endswith("." + b) for b in _BENIGN_DOMAINS):
            continue
        if re.fullmatch(r"[\d.]+", host) and not _good_ip(host):
            continue
        hosts_in_urls.add(host)
        add("url", url)
    scrubbed = _URL.sub(" ", scrubbed)

    for m in _EMAIL.finditer(scrubbed):
        email = refang(m.group(0))
        domain = email.rpartition("@")[2].lower()
        if domain in ignore_domains or not _good_domain(domain, _was_defanged(m.group(0))):
            continue
        add("email", email)
    scrubbed = _EMAIL.sub(" ", scrubbed)

    for m in _IPV4.finditer(scrubbed):
        ip = refang(m.group(0))
        if _good_ip(ip):
            add("ipv4", ip)
    scrubbed = _IPV4.sub(" ", scrubbed)

    for m in _IPV6.finditer(scrubbed):
        candidate = m.group(0).rstrip(":") if not m.group(0).endswith("::") else m.group(0)
        if _good_ip(candidate):
            add("ipv6", candidate)

    for m in _DOMAIN.finditer(scrubbed):
        raw = m.group(0)
        domain = refang(raw).lower().rstrip(".")
        if domain in ignore_domains or domain in hosts_in_urls:
            continue
        if _good_domain(domain, _was_defanged(raw)) and not looks_like_a_name(raw, text):
            add("domain", domain)

    return found


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


@dataclass(frozen=True)
class IOCRow:
    type: str
    value: str
    defanged: str
    in_article: bool  # found in the lead's source text (any of its sources)
    context: str
    by_hunter: str = ""  # "added" or "edited" when the hunter changed it by hand


def classify(value: str) -> str:
    """The most likely indicator type for a value typed by hand. Falls back to "other"."""
    v = refang(value).strip()
    if not v:
        return "other"
    if re.match(r"^(?:https?|ftp)://", v, re.I):
        return "url"
    if "\n" in v:
        return "command_line"
    if re.fullmatch(r"[^\s@]+@[^\s@]+\.[a-z]{2,24}", v, re.I):
        return "email"
    if _good_ip_shape(v):
        return "ipv6" if ":" in v else "ipv4"
    if re.fullmatch(r"[0-9a-f]{64}", v, re.I):
        return "sha256"
    if re.fullmatch(r"[0-9a-f]{40}", v, re.I):
        return "sha1"
    if re.fullmatch(r"[0-9a-f]{32}", v, re.I):
        return "md5"
    if re.match(r"^(?:HKLM|HKCU|HKCR|HKU|HKCC|HKEY_[A-Z_]+)(?:\\|$)", v, re.I):
        return "registry"
    if v.startswith("Mozilla/") or re.match(r"^[A-Za-z-]+/\d[\w.]* \(", v):
        return "user_agent"
    if " " in v.strip():
        return "command_line"
    if re.match(r"^(?:[a-z]:\\|\\\\|/|~/|%[a-z_]+%\\)", v, re.I):
        return "file_path"
    lowered = v.lower().rstrip(".")
    if re.fullmatch(rf"(?:{_LABEL}\.)+[a-z]{{2,24}}", lowered):
        tld = lowered.rsplit(".", 1)[-1]
        typed_as_domain = _was_defanged(value) or tld not in _EXTENSION_TLDS
        if _was_defanged(value):
            return "domain"  # whoever defanged it meant a domain, whatever its ending
        if tld in _TLDS and looks_like_a_name(value.strip()):
            return "other"  # ASP.NET and friends
        if tld in _TLDS and typed_as_domain:
            return "domain"
    if re.fullmatch(r"[^\\/:*?\"<>|]+\.[A-Za-z0-9]{1,8}", v):
        return "file_name"
    return "other"


def _good_ip_shape(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def merge(
    found: list[FoundIOC], proposed: Sequence[tuple[str, str, str]], source_text: str
) -> list[IOCRow]:
    """Combine indicators found in the article with those Claude suggested.

    `proposed` is (type, value, context). Claude's suggestions that don't appear in the article
    are kept but marked as not from the article, so they're never mistaken for confirmed ones.
    """
    lowered = refang(source_text).lower()
    context_for: dict[tuple[str, str], str] = {}
    rows: list[IOCRow] = []
    keys: set[tuple[str, str]] = set()
    found_keys = {(f.type, f.value) for f in found}
    for kind, value, context in proposed:
        kind = kind if kind in IOC_TYPES else "other"
        clean = normalize(kind, value)
        if not clean:
            continue
        if kind == "domain" and looks_like_a_name(refang(value).strip(), source_text):
            continue
        key = (kind, clean)
        if key in found_keys:
            context_for[key] = context
            continue
        if key in keys:
            continue
        keys.add(key)
        rows.append(
            IOCRow(kind, clean, defang(clean, kind), clean.lower() in lowered, context.strip())
        )
    article_rows = [
        IOCRow(
            f.type,
            f.value,
            defang(f.value, f.type),
            True,
            context_for.get((f.type, f.value), "").strip(),
        )
        for f in found
    ]
    return article_rows + rows


def to_csv(rows: list[IOCRow]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["type", "value", "defanged", "source", "context"])
    for r in rows:
        writer.writerow(
            [
                r.type,
                _csv_safe(r.value),
                _csv_safe(r.defanged),
                "article" if r.in_article else "suggested",
                _csv_safe(r.context),
            ]
        )
    return out.getvalue()


def _csv_safe(value: str) -> str:
    """Stop spreadsheet apps treating a cell as a formula."""
    return "'" + value if value[:1] in {"=", "+", "-", "@", "\t", "\r"} else value

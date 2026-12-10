"""URL clean-up, so the same article or feed is recognised however it was linked."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that only track where a click came from.
TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
        "mkt_tok",
        "ref",
        "ref_src",
        "source",
        "cmpid",
        "sr_share",
    }
)


def _check(url: str) -> tuple[str, str, str, str]:
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("Only http and https addresses are supported.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("That address has no host name.")
    netloc = host
    if parts.port and not (
        (scheme == "http" and parts.port == 80) or (scheme == "https" and parts.port == 443)
    ):
        netloc = f"{host}:{parts.port}"
    return scheme, netloc, parts.path or "/", parts.query


def normalize_feed_url(url: str) -> str:
    """Lower-case the scheme and host and drop default ports. The path and query are kept as-is,
    because some feeds are only reachable with their exact query string."""
    scheme, netloc, path, query = _check(url)
    return urlunsplit((scheme, netloc, path, query, ""))


def canonical_article_url(url: str) -> str:
    """The form used to spot duplicate articles: tracking parameters, fragments, and a trailing
    slash removed, and http treated the same as https."""
    _scheme, netloc, path, query = _check(url)
    if netloc.startswith("www."):
        netloc = netloc[4:]
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    kept = [
        (k, v)
        for k, v in parse_qsl(query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    return urlunsplit(("https", netloc, path, urlencode(sorted(kept)), ""))

from __future__ import annotations

import pytest

from huntdesk.textutil import natural_key
from huntdesk.urls import canonical_article_url, normalize_feed_url


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("https://www.example.com/post/", "https://example.com/post"),
        ("http://example.com/post?utm_source=rss&utm_medium=x", "https://example.com/post"),
        ("https://example.com/post#comments", "https://example.com/post"),
        ("https://EXAMPLE.com:443/post?b=2&a=1", "https://example.com/post?a=1&b=2"),
        ("https://example.com/post?fbclid=abc&id=7", "https://example.com/post?id=7"),
    ],
)
def test_same_article_gets_the_same_canonical_url(a: str, b: str) -> None:
    assert canonical_article_url(a) == canonical_article_url(b)


def test_different_articles_stay_different() -> None:
    assert canonical_article_url("https://example.com/a?id=1") != canonical_article_url(
        "https://example.com/a?id=2"
    )


def test_feed_urls_keep_their_query_string() -> None:
    assert (
        normalize_feed_url("HTTPS://Example.com:443/feed?format=atom")
        == "https://example.com/feed?format=atom"
    )


@pytest.mark.parametrize("bad", ["ftp://example.com/x", "javascript:alert(1)", "https:///nohost"])
def test_non_web_addresses_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        canonical_article_url(bad)


def test_natural_sort_puts_2_before_10() -> None:
    names = ["Feed 10", "feed 2", "Feed 1", "Alpha"]
    assert sorted(names, key=natural_key) == ["Alpha", "Feed 1", "feed 2", "Feed 10"]

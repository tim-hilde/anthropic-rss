"""Tests for scrape.py using local fixtures (no network)."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from src.scrape import (
    _extract_detail,
    _extract_detail_list,
    _parse_date,
    parse_articles_feed,
    parse_post,
    parse_sitemap,
    slug_from_url,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


# ── official feed (article list) ──────────────────────────────────────────────

def test_feed_lists_articles_deduped():
    # The fixture repeats its first item at the end.
    entries = parse_articles_feed(fixture("articles_feed.xml"))
    slugs = [e["slug"] for e in entries]
    assert len(slugs) == 5
    assert len(set(slugs)) == len(slugs)
    assert slugs[0] == "install-as-app"


def test_feed_entry_has_title_and_utc_date():
    first = parse_articles_feed(fixture("articles_feed.xml"))[0]
    assert first["title"] == "Turn artifacts into Mac and Windows apps"
    assert first["pub_date"] == "2026-11-24T19:27:45+00:00"


def test_feed_without_items_is_empty():
    assert parse_articles_feed("<rss><channel></channel></rss>") == []


@pytest.mark.parametrize("url,slug", [
    ("https://claude.com/resources/articles/introducing-claude-ship", "introducing-claude-ship"),
    ("https://claude.com/resources/articles/introducing-claude-ship/", "introducing-claude-ship"),
    ("https://claude.com/blog/claude-code-mods", "claude-code-mods"),
    ("https://claude.com/resources/articles/rss.xml", None),
    ("https://claude.com/resources/articles", None),
])
def test_slug_from_url(url, slug):
    assert slug_from_url(url) == slug


def test_sitemap_keeps_only_english_articles():
    xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://claude.com/</loc></url>
      <url><loc>https://claude.com/resources/articles/a</loc></url>
      <url><loc>https://claude.com/resources/articles/b</loc></url>
      <url><loc>https://claude.com/resources/articles/a</loc></url>
      <url><loc>https://claude.com/de/resources/articles/only-translated</loc></url>
    </urlset>"""
    assert parse_sitemap(xml) == ["a", "b"]


# ── article page, current markup (claude.com/resources/articles) ──────────────

URL = "https://claude.com/resources/articles/introducing-claude-ship"


@pytest.fixture(scope="module")
def article() -> dict:
    return parse_post(fixture("article_example.html"), "introducing-claude-ship", URL)


def test_article_title(article):
    assert article["title"] == "Introducing Claude Ship"


def test_article_date(article):
    assert article["date_str"] == "November 23, 2026"
    assert article["pub_date"] == "2026-11-23T00:00:00+00:00"


def test_article_categories(article):
    assert article["categories"] == ["Product updates"]


def test_article_body_includes_all_sections(article):
    text = BeautifulSoup(article["html_body"], "lxml").get_text(" ", strip=True)
    # first block, the testimonials interlude and the block after it
    assert text.startswith("Anyone who has opened a pull request")
    assert "What customers are saying" in text
    assert text.rstrip(" .").endswith("documentation")
    # sidebar and hero are not part of the body
    assert "Reading time" not in text


def test_article_body_has_absolute_urls(article):
    soup = BeautifulSoup(article["html_body"], "lxml")
    for a in soup.find_all("a", href=True):
        assert a["href"].startswith(("http", "mailto:", "#")), a["href"]
    assert soup.find_all("img")
    for img in soup.find_all("img", src=True):
        assert img["src"].startswith("http"), img["src"]


def test_article_date_falls_back_to_meta():
    html = (
        '<html><head><meta property="article:published_time" content="2026-11-23"/></head>'
        "<body><h1>T</h1></body></html>"
    )
    post = parse_post(html, "t", "https://claude.com/resources/articles/t")
    assert post["pub_date"] == "2026-11-23T00:00:00+00:00"
    assert post["html_body"] == ""


# ── article page, old Webflow markup (claude.com/blog) ────────────────────────

def test_old_post_extracts_date():
    soup = BeautifulSoup(fixture("post_example.html"), "lxml")
    dt = _parse_date(_extract_detail(soup, "Date"))
    assert dt is not None
    assert dt.year >= 2024


def test_old_post_extracts_categories():
    soup = BeautifulSoup(fixture("post_example.html"), "lxml")
    assert len(_extract_detail_list(soup, "Category")) >= 1


def test_old_post_extracts_body():
    post = parse_post(fixture("post_example.html"), "x", "https://claude.com/blog/x")
    assert len(post["title"]) > 5
    assert len(BeautifulSoup(post["html_body"], "lxml").get_text()) > 200


# ── date parser ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("date_str,year", [
    ("April 14, 2026", 2026),
    ("Apr 20, 2026", 2026),
    ("January 1, 2024", 2024),
])
def test_parse_date_formats(date_str, year):
    dt = _parse_date(date_str)
    assert dt is not None
    assert dt.year == year


def test_parse_date_invalid():
    assert _parse_date("") is None
    assert _parse_date("not a date") is None

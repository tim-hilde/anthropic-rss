"""Tests for scrape.py using local fixtures (no network)."""

from pathlib import Path

import pytest
import requests
from bs4 import BeautifulSoup

from src import scrape
from src.scrape import (
    _extract_detail,
    _extract_detail_list,
    _parse_date,
    parse_articles_feed,
    parse_post,
    list_articles,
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
    ("https://claude.dev/blog/unhobbling-agent-harnesses/", "unhobbling-agent-harnesses"),
    ("https://claude.com/resources/articles/rss.xml", None),
    ("https://claude.com/resources/articles", None),
])
def test_slug_from_url(url, slug):
    assert slug_from_url(url) == slug


def test_sitemap_keeps_only_articles():
    xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://claude.com/</loc></url>
      <url><loc>https://claude.com/resources/articles/a</loc></url>
      <url><loc>https://claude.com/resources/articles/b</loc></url>
      <url><loc>https://claude.com/resources/articles/a</loc></url>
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


# ── claude.dev ────────────────────────────────────────────────────────────────

def _feed(*urls: str) -> str:
    items = "".join(f"<item><title>T</title><link>{u}</link></item>" for u in urls)
    return f"<rss><channel>{items}</channel></rss>"


def _serve(monkeypatch, pages: dict[str, str]) -> None:
    class Response:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

    class Session:
        def get(self, url, timeout):
            return Response(pages[url])

    monkeypatch.setattr(scrape, "get_session", Session)


def test_listing_merges_both_sites_deduped(monkeypatch):
    _serve(monkeypatch, {
        scrape.ARTICLES_FEED_URL: _feed(f"{scrape.BASE_URL}/a", f"{scrape.BASE_URL}/both"),
        scrape.DEV_FEED_URL: _feed("https://claude.dev/blog/both/", "https://claude.dev/blog/b/"),
    })
    assert [e["url"] for e in list_articles()] == [
        f"{scrape.BASE_URL}/a", f"{scrape.BASE_URL}/both", "https://claude.dev/blog/b/",
    ]


def test_listing_fails_if_one_feed_is_empty(monkeypatch):
    _serve(monkeypatch, {
        scrape.ARTICLES_FEED_URL: _feed(f"{scrape.BASE_URL}/a"), scrape.DEV_FEED_URL: _feed(),
    })
    with pytest.raises(scrape.ScrapeError, match="claude.dev"):
        list_articles()


def test_dev_article():
    url = "https://claude.dev/blog/x/"
    post = parse_post(fixture("dev_article_example.html"), "x", url)
    assert post["title"] == "Example article"
    assert post["pub_date"] == "2026-12-08T00:00:00+00:00"
    assert post["categories"] == ["Playbooks"]

    body = BeautifulSoup(post["html_body"], "lxml")
    text = body.get_text()
    assert "Intro text." in text and "claude update" in text
    assert "FIG 1 Caption." in text
    assert "Scores rise with effort." in text  # SVG replaced by its description
    for noise in ("SHARE", "Copy", "Pause", "Play video", "CODE"):
        assert noise not in text
    assert not body.find(["button", "svg"])
    # animation box becomes a still image linking to the video
    assert body.select_one("a[href='https://claude.dev/media/a.mp4'] > img")["src"] == "https://claude.dev/media/a.png"
    video = body.find("video")
    assert video["src"] == "https://claude.dev/media/b.mp4"
    assert video["poster"] == "https://claude.dev/media/b.jpg"


def test_article_without_charset_header_is_decoded_as_utf8(monkeypatch):
    resp = requests.Response()
    resp.status_code = 200
    resp.headers["Content-Type"] = "text/html"
    resp.encoding = "ISO-8859-1"  # what requests infers for text/html
    resp._content = "<h1>Claude’s way</h1>".encode()

    class Session:
        def get(self, url, timeout):
            return resp

    monkeypatch.setattr(scrape, "get_session", Session)
    assert scrape.fetch_post("x", "https://claude.dev/blog/x/")["title"] == "Claude’s way"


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

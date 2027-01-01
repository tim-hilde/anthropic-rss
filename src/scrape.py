"""Scrape article lists and full article content from claude.com and claude.dev.

The blog moved from claude.com/blog (Webflow) to claude.com/resources/articles
(Next.js) in October 2026. The article list now comes from the official RSS
feed, which only carries title/link/date; full text is scraped per article.
The parser still understands the old Webflow markup for the test fixtures.

claude.dev/blog is a second source with its own official feed and markup. Some
articles are published on both sites under the same slug; those appear once.
"""

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

SITE_URL = "https://claude.com"
BASE_URL = f"{SITE_URL}/resources/articles"
ARTICLES_FEED_URL = f"{BASE_URL}/rss.xml"
SITEMAP_URL = f"{SITE_URL}/sitemap.xml"
DEV_FEED_URL = "https://claude.dev/rss.xml"  # lists every article, not just recent ones
REQUEST_DELAY = 1.0
USER_AGENT = "claude-blog-rss/1.0 (+https://github.com/tim-hilde/anthropic-rss)"

_ARTICLE_PATH = re.compile(r"/(?:resources/articles|blog)/([^/?#]+)/?$")

logger = logging.getLogger(__name__)


class ScrapeError(RuntimeError):
    """Raised when the site no longer looks the way the scraper expects."""


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    adapter = requests.adapters.HTTPAdapter(
        max_retries=requests.adapters.Retry(
            total=3, backoff_factor=1, status_forcelist=[500, 502, 503, 504]
        )
    )
    s.mount("https://", adapter)
    return s


_shared_session: requests.Session | None = None


def get_session() -> requests.Session:
    global _shared_session
    if _shared_session is None:
        _shared_session = _session()
    return _shared_session


def slug_from_url(url: str) -> str | None:
    m = _ARTICLE_PATH.search(url.strip())
    if not m or m.group(1) == "rss.xml":
        return None
    return m.group(1)


# ── listing ───────────────────────────────────────────────────────────────────

def parse_articles_feed(xml_text: str) -> list[dict]:
    """Parse the official feed into [{slug, url, title, pub_date}, ...], deduped."""
    root = ET.fromstring(xml_text)
    seen: set[str] = set()
    entries: list[dict] = []
    for item in root.iter("item"):
        url = (item.findtext("link") or item.findtext("guid") or "").strip()
        slug = slug_from_url(url)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        pub_date = ""
        if raw := (item.findtext("pubDate") or "").strip():
            try:
                pub_date = parsedate_to_datetime(raw).astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                logger.warning("Could not parse feed date %r for %s", raw, slug)
        entries.append(
            {
                "slug": slug,
                "url": url,
                "title": (item.findtext("title") or "").strip(),
                "pub_date": pub_date,
            }
        )
    return entries


def list_articles() -> list[dict]:
    """Return the current article list from both official RSS feeds."""
    by_slug: dict[str, dict] = {}
    for feed_url in (ARTICLES_FEED_URL, DEV_FEED_URL):
        resp = get_session().get(feed_url, timeout=30)
        resp.raise_for_status()
        entries = parse_articles_feed(resp.text)
        if not entries:
            raise ScrapeError(f"No articles found in {feed_url}")
        for entry in entries:
            by_slug.setdefault(entry["slug"], entry)
    return list(by_slug.values())


def parse_sitemap(xml_text: str) -> list[str]:
    """Return all article slugs listed in a sitemap."""
    root = ET.fromstring(xml_text)
    slugs: dict[str, None] = {}
    for loc in root.iter():
        if loc.tag.endswith("loc") and loc.text and "/resources/articles/" in loc.text:
            if slug := slug_from_url(loc.text):
                slugs.setdefault(slug)
    return list(slugs)


def list_all_articles() -> list[dict]:
    """Backfill listing: every article in the sitemap, enriched with feed data."""
    resp = get_session().get(SITEMAP_URL, timeout=30)
    resp.raise_for_status()
    by_slug = {e["slug"]: e for e in list_articles()}
    for slug in parse_sitemap(resp.text):
        by_slug.setdefault(slug, {"slug": slug, "url": f"{BASE_URL}/{slug}", "title": "", "pub_date": ""})
    return list(by_slug.values())


# ── article page ──────────────────────────────────────────────────────────────

# Each pattern covers the new Next.js markup (hashed CSS-module classes) and
# the old Webflow markup.
_DETAIL_ITEM = re.compile(r"\bhero_blog_post_details_item\b|^DetailSidebar-module.*__item$")
_DETAIL_LABEL = re.compile(r"\bu-foreground-tertiary\b|^DetailSidebar-module.*__label$")
_DETAIL_VALUE = re.compile(r"\bu-text-style-body-3\b|^DetailSidebar-module.*__value$")
_BODY_WRAP = re.compile(r"^ArticleLayout-module.*__wrap$")


def _detail_values(soup: BeautifulSoup, label: str) -> list[str]:
    for item in soup.find_all("li", class_=_DETAIL_ITEM):
        label_el = item.find(class_=_DETAIL_LABEL)
        if not label_el or label_el.get_text(strip=True) != label:
            continue
        texts: list[str] = []
        for value_el in item.find_all(class_=_DETAIL_VALUE):
            links = value_el.find_all("a")
            parts = [a.get_text(strip=True) for a in links] if links else [value_el.get_text(strip=True)]
            texts.extend(t for t in parts if t)
        return texts
    return []


def _extract_detail(soup: BeautifulSoup, label: str) -> str:
    """First value of a sidebar detail item (e.g. 'Date')."""
    values = _detail_values(soup, label)
    return values[0] if values else ""


def _extract_detail_list(soup: BeautifulSoup, label: str) -> list[str]:
    """All values of a sidebar detail item (e.g. multiple categories)."""
    return list(dict.fromkeys(_detail_values(soup, label)))


def _clean_dev_body(body) -> None:
    """Reduce claude.dev's interactive markup to what feed readers can show."""
    for box in body.find_all("div", class_="art-anim-box"):
        # Scripted animation: show its still image, linked to the video file.
        video, still = box.find("video", src=True), box.find("img")
        if video and still:
            link = BeautifulSoup("", "lxml").new_tag("a", href=video["src"])
            link.append(still.extract())
            box.replace_with(link)
    for drawing in body.find_all("div", class_="fig-draw", attrs={"aria-label": True}):
        # Inline SVG depends on the site's CSS: fall back to its description.
        drawing.name = "p"
        drawing.string = drawing["aria-label"]
    for header in body.select("div.art-code > div.ch"):
        header.decompose()  # "CODE Shell [Copy]"
    for node in body.find_all(["button", "input"]):
        node.decompose()
    for label in body.select("figcaption > b"):
        label.insert_after(" ")
    for node in body.find_all(hidden=True):
        del node["hidden"]  # inactive tab panels


def _extract_body(soup: BeautifulSoup, page_url: str) -> str:
    dev_body = soup.select_one("div.prose#body")
    if dev_body is not None:
        _clean_dev_body(dev_body)
        return _absolutize(dev_body, page_url)
    body = soup.find("div", class_=_BODY_WRAP)
    if body is None:
        old = soup.find("div", class_="blog_post_content_wrap")
        if old is not None:
            body = old.find("div", class_=re.compile(r"\bu-rich-text-blog\b")) or old
    if body is None:
        blocks = soup.find_all("div", class_="text-rich-text--article")
        if not blocks:
            return ""
        return "\n".join(_absolutize(b, page_url) for b in blocks)
    return _absolutize(body, page_url)


def _absolutize(el, page_url: str) -> str:
    for tag, attr in (("a", "href"), ("img", "src"), ("source", "src"), ("video", "src"), ("video", "poster")):
        for node in el.find_all(tag, attrs={attr: True}):
            node[attr] = urljoin(page_url, node[attr])
    for node in el.find_all(["script", "style", "svg"]):
        node.decompose()
    return str(el)


def parse_post(html: str, slug: str, url: str) -> dict:
    soup = BeautifulSoup(html, "lxml")

    title_el = soup.find("h1")
    title = title_el.get_text(strip=True) if title_el else slug

    date_str = _extract_detail(soup, "Date")
    pub_date = _parse_date(date_str)
    if pub_date is None:
        meta = soup.find("meta", attrs={"property": "article:published_time"})
        if meta and meta.get("content"):
            try:
                pub_date = datetime.fromisoformat(meta["content"])
                if pub_date.tzinfo is None:
                    pub_date = pub_date.replace(tzinfo=timezone.utc)
            except ValueError:
                pass

    categories = _extract_detail_list(soup, "Category")
    if not categories:
        section = soup.find("meta", attrs={"property": "article:section"})
        if section and section.get("content"):
            categories = [section["content"]]

    return {
        "slug": slug,
        "url": url,
        "title": title,
        "date_str": date_str or "",
        "pub_date": pub_date.isoformat() if pub_date else "",
        "categories": categories,
        "html_body": _extract_body(soup, url),
    }


def fetch_post(slug: str, url: str) -> dict | None:
    """Fetch and parse a single article. Returns None on network failure."""
    try:
        resp = get_session().get(url, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.error("Failed to fetch %s: %s", url, exc)
        return None
    # claude.dev sends no charset, which requests would decode as ISO-8859-1.
    resp.encoding = "utf-8"
    return parse_post(resp.text, slug, url)


_DATE_FORMATS = ["%B %d, %Y", "%b %d, %Y"]


def _parse_date(date_str: str) -> datetime | None:
    if not date_str:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(date_str.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    logger.warning("Could not parse date: %r", date_str)
    return None


def fetch_posts(entries: list[dict], delay: float = REQUEST_DELAY) -> dict[str, dict]:
    """Fetch full articles for listing entries; feed date wins (it has a time)."""
    fetched: dict[str, dict] = {}
    for i, entry in enumerate(entries):
        slug = entry["slug"]
        logger.info("Fetching post %d/%d: %s", i + 1, len(entries), slug)
        post = fetch_post(slug, entry["url"])
        if post:
            if entry.get("pub_date"):
                post["pub_date"] = entry["pub_date"]
            if not post["title"] or post["title"] == slug:
                post["title"] = entry.get("title") or post["title"]
            fetched[slug] = post
        if i < len(entries) - 1:
            time.sleep(delay)
    return fetched

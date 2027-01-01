"""Orchestrate: load state → diff → scrape new → save → render feed."""

import argparse
import json
import logging
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .scrape import ScrapeError, fetch_posts, list_all_articles, list_articles
from .feed import render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

POSTS_PATH = Path(__file__).parent.parent / "data" / "posts.json"
FEED_PATH = Path(__file__).parent.parent / "docs" / "rss.xml"
DEFAULT_FEED_COUNT = 40


def load_state() -> dict[str, dict]:
    if POSTS_PATH.exists():
        with POSTS_PATH.open() as f:
            return json.load(f)
    return {}


def save_state(posts: dict[str, dict]) -> None:
    POSTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with POSTS_PATH.open("w") as f:
        json.dump(posts, f, indent=2, ensure_ascii=False)
        f.write("\n")


def save_feed(posts: dict[str, dict], feed_count: int = DEFAULT_FEED_COUNT) -> None:
    FEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    post_list = list(posts.values())
    feed_posts = sorted(post_list, key=lambda p: p.get("pub_date") or "", reverse=True)[:feed_count]
    xml = render(feed_posts)
    with FEED_PATH.open("w") as f:
        f.write(xml)
    logger.info("Feed written: %s (%d items)", FEED_PATH, len(feed_posts))


def main() -> None:
    parser = argparse.ArgumentParser(description="Update the claude.com and claude.dev RSS feed")
    parser.add_argument("--backfill", action="store_true", help="Fetch all listing pages (initial run)")
    parser.add_argument("--feed-count", type=int, default=DEFAULT_FEED_COUNT, help="Number of items in the feed (default: %(default)s)")
    args = parser.parse_args()

    posts = load_state()
    logger.info("Loaded %d known posts", len(posts))

    try:
        listing = list_all_articles() if args.backfill else list_articles()
    except ScrapeError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    new_entries = [e for e in listing if e["slug"] not in posts]
    logger.info("Listed %d articles, %d new", len(listing), len(new_entries))

    if new_entries:
        fetched = fetch_posts(new_entries)
        empty = [slug for slug, p in fetched.items() if not p["html_body"]]
        for slug in empty:
            logger.warning("No article body found for %s", slug)
        # Checked per site, so one site's articles can't mask a break on the other.
        sites = {urlsplit(p["url"]).netloc for p in fetched.values()}
        ok_sites = {urlsplit(p["url"]).netloc for p in fetched.values() if p["html_body"]}
        if broken := sites - ok_sites:
            # Every new page of a site parsed without a body: the markup changed.
            logger.error(
                "No article body found on any new page of %s; page layout probably changed.",
                ", ".join(sorted(broken)),
            )
            sys.exit(1)
        posts.update(fetched)
        save_state(posts)
        logger.info("State saved: %d total posts", len(posts))
    else:
        logger.info("No new posts found.")

    save_feed(posts, feed_count=args.feed_count)


if __name__ == "__main__":
    main()

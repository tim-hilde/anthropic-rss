"""The daily run must fail loudly when the site layout changes."""

import sys

import pytest

from src import main as main_mod
from src.scrape import ScrapeError


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "POSTS_PATH", tmp_path / "posts.json")
    monkeypatch.setattr(main_mod, "FEED_PATH", tmp_path / "rss.xml")
    monkeypatch.setattr(sys, "argv", ["main"])
    return tmp_path


def test_empty_listing_exits_nonzero(isolated, monkeypatch):
    def boom():
        raise ScrapeError("No articles found")

    monkeypatch.setattr(main_mod, "list_articles", boom)
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 1
    assert not (isolated / "posts.json").exists()


def test_all_bodies_empty_exits_nonzero(isolated, monkeypatch):
    monkeypatch.setattr(
        main_mod, "list_articles", lambda: [{"slug": "a", "title": "A", "pub_date": ""}]
    )
    monkeypatch.setattr(
        main_mod,
        "fetch_posts",
        lambda entries: {"a": {"slug": "a", "url": "u", "title": "A", "html_body": ""}},
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 1
    assert not (isolated / "posts.json").exists()


def test_new_posts_are_saved(isolated, monkeypatch):
    monkeypatch.setattr(
        main_mod, "list_articles", lambda: [{"slug": "a", "title": "A", "pub_date": ""}]
    )
    monkeypatch.setattr(
        main_mod,
        "fetch_posts",
        lambda entries: {
            "a": {"slug": "a", "url": "https://x/a", "title": "A", "pub_date": "", "html_body": "<p>x</p>"}
        },
    )
    main_mod.main()
    assert (isolated / "posts.json").exists()
    assert "https://x/a" in (isolated / "rss.xml").read_text()


def test_one_site_without_bodies_exits_nonzero(isolated, monkeypatch):
    monkeypatch.setattr(main_mod, "list_articles", lambda: [{"slug": "a"}, {"slug": "b"}])
    monkeypatch.setattr(
        main_mod,
        "fetch_posts",
        lambda entries: {
            "a": {"slug": "a", "url": "https://claude.com/a", "title": "A", "html_body": "<p>x</p>"},
            "b": {"slug": "b", "url": "https://claude.dev/b", "title": "B", "html_body": ""},
        },
    )
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 1
    assert not (isolated / "posts.json").exists()

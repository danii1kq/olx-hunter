from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import MagicMock

from olx_hunter import olx
from olx_hunter.cli import main
from olx_hunter.config import Config
from olx_hunter.olx import SearchResult, matches_query, parse_date, parse_price


def test_olx_dates_and_prices():
    now = datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)
    assert parse_date("Сегодня в 12:30", now) == datetime(2026, 12, 6, 7, 30, tzinfo=timezone.utc)
    assert parse_date("Опубликовано вчера в 22:10", now) == datetime(2026, 12, 5, 17, 10, tzinfo=timezone.utc)
    assert parse_date("04 декабря 2026 г.", now) == datetime(2026, 12, 3, 19, 0, tzinfo=timezone.utc)
    assert parse_date("неизвестно", now) is None
    assert parse_price("170 000 тг. Договорная") == 170000
    assert parse_price("Бесплатно") is None
    assert matches_query("Lenovo ThinkPad T14 Gen 2", "thinkpad t14")
    assert not matches_query("Lenovo ThinkPad T460", "thinkpad t14")


def test_source_block_is_reported_as_partial(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('query = "ThinkPad"\ncity = "Алматы"\nmax_price_kzt = 200000\n', encoding="utf-8")
    monkeypatch.setattr("olx_hunter.cli.collect", lambda *_, **__: SearchResult([], error="HTTP 403"))
    assert main(["--db", str(tmp_path / "db.sqlite3"), "scan", "--config", str(config)]) == 1


def mock_olx(monkeypatch, *, block_second_page=False):
    page = MagicMock()
    page_number = 0
    navigations = []

    def goto(url, **_):
        nonlocal page_number
        page.url = url
        navigations.append(url)
        parts = urlsplit(url)
        if "/list/" in parts.path:
            page_number = int(parts.query.removeprefix("page=") or "1")
            code = 403 if page_number == 2 and block_second_page else 200
        else:
            code = 404 if parts.path.endswith("-ID0.html") else 200
        return SimpleNamespace(status=code)

    def card(number, locale="", price="170 000 тг."):
        return {
            "href": f"/d/{locale}obyavlenie/thinkpad-ID{number}.html",
            "title": f"ThinkPad {number}",
            "price": price,
            "location": "Алматы, район - Вчера в 09:00",
            "image": None,
        }

    def evaluate(script):
        if script == olx.READ_SEARCH:
            cards = [card(number) for number in range((page_number - 1) * 9, page_number * 9)]
            if page_number == 2:
                cards = [card(1, locale="kk/"), card(99, price="300 000 тг."), *cards]
            return {"cards": cards, "next": f"?page={page_number + 1}" if page_number < 3 else None}
        return {"description": "Комплектация", "parameters": None, "published": None,
                "price": None, "blocked": False}

    page.goto.side_effect = goto
    page.evaluate.side_effect = evaluate
    playwright = MagicMock()
    playwright.__enter__.return_value.chromium.launch.return_value.new_page.return_value = page
    monkeypatch.setattr(olx, "sync_playwright", lambda: playwright)
    monkeypatch.setattr(olx.time, "sleep", lambda _: None)
    return navigations


def test_collects_three_pages_skipping_removed_duplicate_and_expensive_cards(monkeypatch):
    navigations = mock_olx(monkeypatch)
    listings = []
    result = olx.collect(
        Config(query="ThinkPad", city="Алматы", max_price_kzt=200000),
        on_listing=lambda listing, _: listings.append(listing.title),
    )
    assert result.error is None and not result.limited
    assert listings == [f"ThinkPad {number}" for number in range(1, 27)]
    assert sum("/list/" in url for url in navigations) == 3
    assert sum("ID1.html" in url for url in navigations) == 1
    assert all("ID99.html" not in url for url in navigations)


def test_collect_keeps_first_page_when_next_page_is_blocked(monkeypatch):
    mock_olx(monkeypatch, block_second_page=True)
    result = olx.collect(Config(query="ThinkPad", city="Алматы", max_price_kzt=200000))
    assert "HTTP 403" in result.error
    assert len(result.listings) == 8


def test_collect_respects_page_limit(monkeypatch):
    navigations = mock_olx(monkeypatch)
    result = olx.collect(Config(query="ThinkPad", city="Алматы", max_price_kzt=200000, max_pages=1))
    assert result.limited and result.error is None
    assert sum("/list/" in url for url in navigations) == 1


def test_known_listings_skip_detail_pages(monkeypatch):
    navigations = mock_olx(monkeypatch)
    listings = []
    olx.collect(
        Config(query="ThinkPad", city="Алматы", max_price_kzt=200000),
        on_listing=lambda listing, _: listings.append(listing.title),
        known={"1"},
    )
    assert "ThinkPad 1" not in listings
    assert not any("ID1.html" in url for url in navigations)

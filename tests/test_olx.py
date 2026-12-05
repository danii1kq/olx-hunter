from datetime import datetime, timezone

from olx_hunter.cli import main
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

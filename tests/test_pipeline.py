from datetime import datetime, timedelta, timezone
import json
import sqlite3
from threading import Barrier, Event, Thread

import requests

from olx_hunter.analysis import Analysis, cache_key, payload_for
from olx_hunter.cli import main
from olx_hunter.config import Config, load_config
from olx_hunter.listings import Listing
from olx_hunter.olx import SearchResult
from olx_hunter.service import resume_analysis, run_scan, run_watch
from olx_hunter.storage import connect


def setup_input(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('query = "ThinkPad"\ncity = "Алматы"\nmax_price_kzt = 200000\n', encoding="utf-8")
    source = tmp_path / "input.json"
    source.write_text(json.dumps([{
        "url": "https://www.olx.kz/d/obyavlenie/example-ID123.html?tracking=1",
        "title": "ThinkPad", "price_kzt": 170000, "city": "Алматы",
        "published_at": datetime.now(timezone.utc).isoformat(),
        "description": "Рабочий ноутбук, тел +7 777 123 45 67"
    }], ensure_ascii=False), encoding="utf-8")
    return config, source, tmp_path / "hunter.sqlite3"


def test_repeat_reuses_ai_and_retains_history(tmp_path, monkeypatch):
    config, source, db_path = setup_input(tmp_path)
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    calls = []
    def fake_model(payload, model):
        calls.append(payload)
        return Analysis(score=8, summary="Проверить", pros=["SSD"], risks=[], verdict="inspect")
    monkeypatch.setattr("olx_hunter.cli.ask_model", fake_model)
    command = ["--db", str(db_path), "scan", "--config", str(config), "--input", str(source), "--ai"]
    assert main(command) == 0
    assert main(command) == 0
    assert len(calls) == 1
    assert "777 123" not in json.dumps(calls)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM listings").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM run_items WHERE included=1").fetchone()[0] == 2
    assert main(["--db", str(db_path), "export", "--run-id", "1", "--output", str(tmp_path / "report.csv")]) == 0
    assert "ThinkPad" in (tmp_path / "report.csv").read_text(encoding="utf-8-sig")


def test_filters_stale_and_invalid_input(tmp_path, monkeypatch):
    config, source, db_path = setup_input(tmp_path)
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    data = json.loads(source.read_text(encoding="utf-8"))
    data[0]["published_at"] = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    source.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("olx_hunter.cli.ask_model", lambda *_: (_ for _ in ()).throw(AssertionError("unexpected call")))
    assert main(["--db", str(db_path), "scan", "--config", str(config), "--input", str(source), "--ai"]) == 0
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT reason FROM run_items").fetchone()[0] == "outside_age_window"
    source.write_text("not json", encoding="utf-8")
    assert main(["--db", str(db_path), "scan", "--config", str(config), "--input", str(source)]) == 2


def test_changed_price_changes_cache_but_threshold_does_not(tmp_path):
    config_path, source, _ = setup_input(tmp_path)
    config = load_config(config_path)
    listing = Listing.model_validate_json(source.read_text(encoding="utf-8")[1:-1])
    key = cache_key(payload_for(listing, config), config.ai.model)
    assert cache_key(payload_for(listing, config.model_copy(update={"min_score": 9})), config.ai.model) == key
    assert cache_key(payload_for(listing.model_copy(update={"price_kzt": 160000}), config), config.ai.model) != key


def test_failed_request_requires_explicit_retry(tmp_path, monkeypatch):
    config, source, db_path = setup_input(tmp_path)
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    calls = []
    def failing_model(*args):
        calls.append(1)
        raise ValueError("synthetic failure")
    monkeypatch.setattr("olx_hunter.cli.ask_model", failing_model)
    command = ["--db", str(db_path), "scan", "--config", str(config), "--input", str(source), "--ai"]
    assert main(command) == 1
    assert main(command) == 1
    assert len(calls) == 1
    assert main(command + ["--retry-failed"]) == 1
    assert main(command + ["--retry-failed"]) == 1
    assert len(calls) == 2


def test_export_sanitizes_formulas(tmp_path, monkeypatch):
    config, source, db_path = setup_input(tmp_path)
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    data = json.loads(source.read_text(encoding="utf-8"))
    data[0]["title"] = "=1+1"
    source.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr("olx_hunter.cli.ask_model", lambda *_: Analysis(
        score=8, summary="+formula", pros=[], risks=[], verdict="inspect"))
    assert main(["--db", str(db_path), "scan", "--config", str(config), "--input", str(source), "--ai"]) == 0
    output = tmp_path / "report.csv"
    assert main(["--db", str(db_path), "export", "--run-id", "1", "--output", str(output)]) == 0
    assert '"\'=1+1"' in output.read_text(encoding="utf-8-sig")
    assert '"\'+formula"' in output.read_text(encoding="utf-8-sig")


def pipeline_config():
    return Config(query="ThinkPad", city="Алматы", max_price_kzt=200000)


def sample(index):
    return Listing(
        url=f"https://www.olx.kz/d/obyavlenie/example-ID{index}.html",
        title=f"ThinkPad {index}", price_kzt=170000, city="Алматы",
        published_at=datetime.now(timezone.utc),
    )


def good_result():
    return Analysis(score=8, summary="Проверить", pros=[], risks=[], verdict="inspect")


def test_browser_saves_second_card_while_first_is_analyzed(tmp_path):
    db_path = tmp_path / "db.sqlite3"
    analysis_started, second_saved = Event(), Event()

    def collect(config, limit, on_listing):
        try:
            on_listing(sample(1))
            assert analysis_started.wait(2)
            on_listing(sample(2))
            with connect(db_path) as db:
                assert db.execute("SELECT count(*) FROM run_items").fetchone()[0] == 2
            return SearchResult([])
        finally:
            second_saved.set()

    def analyse(payload, model):
        analysis_started.set()
        assert second_saved.wait(2)
        if payload["listing"]["title"] == "ThinkPad 1":
            raise ValueError("invalid response")
        return good_result()

    _, partial, *_ = run_scan(pipeline_config(), db_path, None, None, True, False, collect, analyse)
    assert partial
    with connect(db_path) as db:
        rows = db.execute("SELECT reason, included FROM run_items ORDER BY listing_id").fetchall()
        assert [tuple(row) for row in rows] == [("retry_requires_confirmation", 0), (None, 1)]


def test_analysis_requests_run_concurrently(tmp_path):
    barrier = Barrier(3, timeout=3)

    def collect(config, limit, on_listing):
        for index in range(1, 4):
            on_listing(sample(index))
        return SearchResult([])

    def analyse(payload, model):
        barrier.wait()
        return good_result()

    config = Config(query="ThinkPad", city="Алматы", max_price_kzt=200000,
                    ai={"model": "test", "workers": 3})
    _, partial, saved, *_ = run_scan(config, tmp_path / "db.sqlite3", None, None, True, False,
                                     collect, analyse)
    assert not partial and saved == 3


def test_watch_reuses_one_run_and_skips_known_listings(tmp_path):
    db_path = tmp_path / "db.sqlite3"
    collected = []
    second_cycle = Event()

    def collect(config, limit, on_listing, known=None, cancelled=None):
        collected.append(set(known or ()))
        on_listing(sample(1))
        if len(collected) > 1:
            second_cycle.set()
        return SearchResult([])

    stop = Event()
    worker = Thread(target=run_watch, args=(
        pipeline_config(), db_path, collect, lambda *_: good_result(),
    ), kwargs={"stop": stop, "interval_seconds": 0.02})
    worker.start()
    assert second_cycle.wait(5)
    stop.set()
    worker.join(5)
    assert not worker.is_alive()
    assert len(collected) >= 2
    assert collected[0] == set() and "1" in collected[1]
    with connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM run_items").fetchone()[0] == 1
        assert db.execute("SELECT status FROM runs").fetchone()[0] == "completed"


def test_authentication_failures_do_not_exhaust_card_attempts(tmp_path):
    path = tmp_path / "db.sqlite3"

    def collect(config, limit, on_listing):
        on_listing(sample(1))
        on_listing(sample(2))
        return SearchResult([])

    def rejected(payload, model):
        response = requests.Response()
        response.status_code = 401
        raise requests.HTTPError(response=response)

    run_id, partial, saved, *_ = run_scan(pipeline_config(), path, None, None, True, False, collect, rejected)
    assert partial and saved == 2
    assert resume_analysis(path, run_id, False, rejected)[0]
    assert not resume_analysis(path, run_id, False, lambda *_: good_result())[0]
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM run_items WHERE result IS NOT NULL").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM attempts WHERE outcome='auth_rejected'").fetchone()[0] >= 1
        assert db.execute("SELECT count(*) FROM attempts WHERE outcome IN ('ambiguous', 'invalid_response')").fetchone()[0] == 0

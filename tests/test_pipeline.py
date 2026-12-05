from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from olx_hunter.analysis import Analysis, cache_key, payload_for
from olx_hunter.cli import main
from olx_hunter.config import load_config
from olx_hunter.listings import Listing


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
    monkeypatch.setenv("OPENCODE_API_KEY", "synthetic-key")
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
    monkeypatch.setenv("OPENCODE_API_KEY", "synthetic-key")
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
    monkeypatch.setenv("OPENCODE_API_KEY", "synthetic-key")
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
    monkeypatch.setenv("OPENCODE_API_KEY", "synthetic-key")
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

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    if db.execute("PRAGMA user_version").fetchone()[0] > 1:
        db.close()
        raise RuntimeError("Версия базы данных новее версии приложения")
    existing = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='listings'").fetchone()
    if existing and db.execute("PRAGMA user_version").fetchone()[0] == 0:
        backup_path = path.with_name(path.name + ".pre-web.bak")
        if not backup_path.exists():
            with sqlite3.connect(backup_path) as backup:
                db.backup(backup)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, started_at TEXT NOT NULL,
            status TEXT NOT NULL, profile TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS analyses (
            cache_key TEXT PRIMARY KEY, result TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS run_items (
            run_id INTEGER NOT NULL REFERENCES runs(id),
            listing_id INTEGER NOT NULL REFERENCES listings(id),
            snapshot TEXT NOT NULL, reason TEXT, result TEXT,
            included INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (run_id, listing_id)
        );
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id),
            cache_key TEXT NOT NULL, started_at TEXT NOT NULL, outcome TEXT NOT NULL
        );
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(listings)")}
    if "favorite" not in columns:
        db.execute("ALTER TABLE listings ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
    db.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("PRAGMA user_version=1")
    db.commit()
    return db


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def start_run(db: sqlite3.Connection, config) -> int:
    with db:
        db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
        cursor = db.execute("INSERT INTO runs VALUES (NULL, ?, 'running', ?)",
                            (timestamp(), config.model_dump_json()))
    return cursor.lastrowid


def save_item(db, run_id, listing, reason):
    now = timestamp()
    snapshot = listing.model_dump(mode="json", exclude={"description", "attributes"})
    with db:
        db.execute("INSERT INTO listings(url, first_seen, last_seen) VALUES(?,?,?) "
                   "ON CONFLICT(url) DO UPDATE SET last_seen=excluded.last_seen",
                   (listing.url, now, now))
        listing_id = db.execute("SELECT id FROM listings WHERE url=?", (listing.url,)).fetchone()[0]
        db.execute("INSERT INTO run_items(run_id,listing_id,snapshot,reason) VALUES(?,?,?,?)",
                   (run_id, listing_id, json.dumps(snapshot, ensure_ascii=False), reason))
    return listing_id


def reserve_attempt(db, run_id, cache_key, per_run, per_day):
    now = timestamp()
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT count(*) FROM attempts WHERE run_id=?", (run_id,)).fetchone()[0]
        daily = db.execute("SELECT count(*) FROM attempts WHERE substr(started_at,1,10)=?", (now[:10],)).fetchone()[0]
        if current >= per_run or daily >= per_day:
            return None
        cursor = db.execute("INSERT INTO attempts(run_id,cache_key,started_at,outcome) VALUES(?,?,?,?)",
                            (run_id, cache_key, now, "reserved"))
    return cursor.lastrowid

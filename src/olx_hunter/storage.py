from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from .listings import olx_id

SCHEMA_VERSION = 2

BASE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY, started_at TEXT NOT NULL,
        status TEXT NOT NULL, profile TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS analyses (
        cache_key TEXT PRIMARY KEY, result TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS run_items (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        listing_id INTEGER NOT NULL REFERENCES listings(id),
        snapshot TEXT NOT NULL, reason TEXT, result TEXT,
        included INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (run_id, listing_id)
    )""",
    """CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id),
        cache_key TEXT NOT NULL, started_at TEXT NOT NULL, outcome TEXT NOT NULL
    )""",
    "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


@contextmanager
def connect(path: Path):
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
        yield db


def schema_version(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError("Версия базы данных новее версии приложения")
    return version


def initialize(path: Path):
    """Call under the scan lock. Readers of an initialized database need no lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        version = schema_version(db)
        if version == SCHEMA_VERSION:
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='listings'").fetchone():
            suffix = ".pre-web.bak" if version == 0 else ".pre-queue.bak"
            backup_path = path.with_name(path.name + suffix)
            if not backup_path.exists():
                temporary = backup_path.with_suffix(".bak.tmp")
                with closing(sqlite3.connect(temporary)) as backup:
                    db.backup(backup)
                temporary.replace(backup_path)
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            for statement in BASE_SCHEMA:
                db.execute(statement)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(listings)")}
            if "favorite" not in columns:
                db.execute("ALTER TABLE listings ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE listings ADD COLUMN olx_id TEXT")
            db.execute("ALTER TABLE run_items ADD COLUMN analysis_input TEXT")
            db.execute("ALTER TABLE runs ADD COLUMN collection_finished INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE runs ADD COLUMN collection_error TEXT")
            db.execute("ALTER TABLE runs ADD COLUMN analysis_error TEXT")
            db.execute("ALTER TABLE runs ADD COLUMN analysis_retry_at TEXT")
            db.execute("UPDATE runs SET collection_finished=1 WHERE status IN ('completed', 'partial')")
            db.executemany(
                "UPDATE listings SET olx_id=? WHERE id=?",
                [(olx_id(row["url"]), row["id"]) for row in db.execute("SELECT id, url FROM listings")],
            )
            db.execute("CREATE INDEX listings_olx_id ON listings(olx_id)")
            db.execute("""UPDATE listings SET favorite=1 WHERE olx_id IN (
                SELECT olx_id FROM listings WHERE favorite=1 AND olx_id IS NOT NULL
            )""")
            db.execute("CREATE INDEX run_items_listing_run ON run_items(listing_id, run_id DESC)")
            db.execute("CREATE INDEX attempts_cache_outcome ON attempts(cache_key, outcome)")
            db.execute("CREATE INDEX attempts_started_at ON attempts(started_at)")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def recover_runs(db, keep_id=None):
    condition = " AND id!=?" if keep_id is not None else ""
    with db:
        db.execute(f"""
            UPDATE runs SET status='interrupted',
                collection_error=CASE WHEN collection_finished=0
                    THEN coalesce(collection_error, 'Сбор объявлений был прерван.')
                    ELSE collection_error END
            WHERE status IN ('running', 'watching'){condition}
        """, (keep_id,) if keep_id is not None else ())


def start_run(db, config):
    with db:
        cursor = db.execute(
            "INSERT INTO runs(started_at,status,profile) VALUES (?, 'running', ?)",
            (timestamp(), config.model_dump_json()),
        )
    return cursor.lastrowid


def save_item(db, run_id, listing, reason, payload=None, result=None, included=False):
    now = timestamp()
    snapshot = listing.model_dump_json(exclude={"description", "attributes"})
    identity = olx_id(listing.url)
    with db:
        existing = None
        if identity:
            existing = db.execute(
                "SELECT id FROM listings WHERE olx_id=? ORDER BY id LIMIT 1", (identity,),
            ).fetchone()
        if existing is None:
            existing = db.execute("SELECT id FROM listings WHERE url=?", (listing.url,)).fetchone()
        if existing is None:
            listing_id = db.execute(
                "INSERT INTO listings(url,first_seen,last_seen,olx_id) VALUES (?,?,?,?)",
                (listing.url, now, now, identity),
            ).lastrowid
        else:
            listing_id = existing["id"]
            db.execute("UPDATE listings SET last_seen=? WHERE id=?", (now, listing_id))
        cursor = db.execute("""
            INSERT INTO run_items(run_id,listing_id,snapshot,reason,result,included,analysis_input)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(run_id,listing_id) DO NOTHING
        """, (run_id, listing_id, snapshot, reason, result, included, payload))
    return listing_id if cursor.rowcount else None


def reserve_attempt(db, run_id, listing_id, cache_key, per_day):
    now = datetime.now(timezone.utc)
    day = now.date()
    with db:
        db.execute("BEGIN IMMEDIATE")
        daily = db.execute(
            "SELECT count(*) FROM attempts WHERE started_at>=? AND started_at<?",
            (day.isoformat(), (day + timedelta(days=1)).isoformat()),
        ).fetchone()[0]
        if daily >= per_day:
            return None
        cursor = db.execute(
            "INSERT INTO attempts(run_id,cache_key,started_at,outcome) VALUES (?,?,?,'reserved')",
            (run_id, cache_key, now.isoformat()),
        )
        db.execute("""
            UPDATE run_items SET reason='retry_requires_confirmation'
            WHERE run_id=? AND listing_id=?
        """, (run_id, listing_id))
    return cursor.lastrowid


def run_summaries(db, *, run_id=None, limit=100):
    where = "WHERE id=?" if run_id is not None else ""
    params = (run_id, limit) if run_id is not None else (limit,)
    rows = db.execute(f"""
        SELECT r.*, count(i.listing_id) AS saved, count(i.result) AS analyzed,
            count(i.analysis_input) AS pending, coalesce(sum(i.included), 0) AS included,
            count(CASE WHEN i.analysis_input IS NOT NULL
                AND i.reason='retry_requires_confirmation' THEN 1 END) AS needs_retry
        FROM (SELECT * FROM runs {where} ORDER BY id DESC LIMIT ?) r
        LEFT JOIN run_items i ON i.run_id=r.id
        GROUP BY r.id ORDER BY r.id DESC
    """, params)
    summaries = []
    for row in rows:
        summary = dict(row)
        profile = json.loads(summary.pop("profile"))
        summary["profile"] = {key: profile.get(key) for key in ("query", "city", "max_price_kzt", "min_score")}
        summary["collection_finished"] = bool(summary["collection_finished"])
        summaries.append(summary)
    return summaries

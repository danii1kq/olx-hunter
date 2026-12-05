"""Локальный API для пользовательского интерфейса."""

from contextlib import asynccontextmanager
import csv
import io
import json
import os
from pathlib import Path
import secrets
import threading

from dotenv import dotenv_values, set_key
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
import tomli_w

from .analysis import ask_model
from .config import Config, load_config
from .olx import collect
from .service import run_scan, scan_lock
from .storage import connect

ROOT = Path(__file__).resolve().parents[2]


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: Config
    api_key: str | None = Field(default=None, max_length=1024)


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=20, ge=1, le=20)
    retry_failed: bool = False


class FavoriteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    favorite: bool


def create_app(root: Path = ROOT, host: str = "127.0.0.1:8765") -> FastAPI:
    db_path = root / "data" / "hunter.sqlite3"
    config_path = root / "config.local.toml"
    env_path = root / ".env"
    dist = root / "frontend" / "dist"
    token = secrets.token_urlsafe(32)
    mutex = threading.Lock()
    job = {"phase": "idle", "run_id": None, "processed": 0, "error": None}

    def key_present():
        values = dotenv_values(env_path) if env_path.exists() else {}
        return bool(os.getenv("LLM_API_KEY") or os.getenv("OPENCODE_API_KEY") or
                    values.get("LLM_API_KEY") or values.get("OPENCODE_API_KEY"))

    def update_job(**values):
        with mutex:
            job.update(values)

    @asynccontextmanager
    async def lifespan(app):
        with connect(db_path) as db:
            try:
                with scan_lock(db_path.parent / "scan.lock"):
                    with db:
                        db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            except ValueError:
                pass
        yield

    app = FastAPI(title="OLX Hunter", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [{"loc": error["loc"], "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") != host or (origin and origin != f"http://{host}"):
            return Response(status_code=403)
        if request.method not in ("GET", "HEAD"):
            if origin != f"http://{host}" or not secrets.compare_digest(request.headers.get("x-local-token", ""), token):
                return Response(status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https://*.olxcdn.com; connect-src 'self'; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
        )
        return response

    @app.get("/api/bootstrap")
    def bootstrap():
        with connect(db_path) as db:
            completed = bool(db.execute("SELECT 1 FROM app_settings WHERE key='setup_completed'").fetchone())
        try:
            config = load_config(config_path).model_dump() if config_path.exists() else None
        except (OSError, ValueError):
            config = None
        if config is None:
            completed = False
        return {"token": token, "setup_completed": completed, "has_key": key_present(), "config": config}

    @app.put("/api/settings")
    def update_settings(data: SettingsUpdate):
        if data.api_key is not None and any(ch in data.api_key for ch in "\r\n\0"):
            raise HTTPException(422, "Ключ должен занимать одну строку")
        if not data.api_key and not key_present():
            raise HTTPException(422, "Укажите ключ модели")
        serialized = data.config.model_dump(exclude_none=True)
        temporary = config_path.with_suffix(".toml.tmp")
        temporary.write_text(tomli_w.dumps(serialized), encoding="utf-8")
        if data.api_key:
            env_path.touch(exist_ok=True)
            set_key(str(env_path), "LLM_API_KEY", data.api_key)
            os.environ["LLM_API_KEY"] = data.api_key
        temporary.replace(config_path)
        with connect(db_path) as db:
            with db:
                db.execute("INSERT OR REPLACE INTO app_settings VALUES('setup_completed', '1')")
        return {"ok": True, "has_key": key_present()}

    def worker(config, options):
        try:
            run_scan(config, db_path, None, options.limit, True, options.retry_failed,
                     collect, ask_model, progress=update_job)
        except Exception:
            update_job(phase="failed", error="Не удалось выполнить поиск. Проверьте настройки и подключение.")

    @app.post("/api/scans", status_code=202)
    def start_scan(options: ScanRequest):
        if not config_path.exists() or not key_present():
            raise HTTPException(400, "Сначала завершите настройку")
        config = load_config(config_path)
        with mutex:
            if job["phase"] in {"starting", "searching", "analyzing"}:
                raise HTTPException(409, "Поиск уже выполняется")
            job.update(phase="starting", run_id=None, processed=0, error=None)
        threading.Thread(target=worker, args=(config, options), daemon=True).start()
        return {"started": True}

    @app.get("/api/scans/current")
    def scan_status():
        with mutex:
            return dict(job)

    @app.get("/api/runs")
    def runs():
        with connect(db_path) as db:
            rows = db.execute("SELECT id, started_at, status FROM runs ORDER BY id DESC LIMIT 100").fetchall()
            return [dict(row) for row in rows]

    @app.get("/api/listings")
    def listings(run_id: int | None = None):
        with connect(db_path) as db:
            rows = db.execute("""
                SELECT i.*, l.favorite FROM run_items i JOIN listings l ON l.id=i.listing_id
                WHERE (? IS NULL AND i.run_id=(SELECT max(j.run_id) FROM run_items j WHERE j.listing_id=i.listing_id))
                   OR i.run_id=? ORDER BY i.run_id DESC, i.listing_id DESC
            """, (run_id, run_id)).fetchall()
        return [{"id": row["listing_id"], "run_id": row["run_id"],
                 "listing": json.loads(row["snapshot"]),
                 "analysis": json.loads(row["result"]) if row["result"] else None,
                 "reason": row["reason"], "included": bool(row["included"]),
                 "favorite": bool(row["favorite"])} for row in rows]

    @app.put("/api/listings/{listing_id}/favorite")
    def favorite(listing_id: int, data: FavoriteUpdate):
        with connect(db_path) as db:
            with db:
                cursor = db.execute("UPDATE listings SET favorite=? WHERE id=?", (int(data.favorite), listing_id))
                if cursor.rowcount == 0:
                    raise HTTPException(404, "Объявление не найдено")
        return {"favorite": data.favorite}

    @app.get("/api/runs/{run_id}/export")
    def export(run_id: int):
        with connect(db_path) as db:
            if not db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
                raise HTTPException(404, "Запуск не найден")
            rows = db.execute("SELECT snapshot, result FROM run_items WHERE run_id=? AND included=1", (run_id,)).fetchall()
        output = io.StringIO(newline="")
        writer = csv.writer(output, quoting=csv.QUOTE_ALL)
        writer.writerow(["score", "price_kzt", "title", "city", "verdict", "summary", "risks", "url"])
        for row in rows:
            item, result = json.loads(row["snapshot"]), json.loads(row["result"])
            values = [result["score"], item["price_kzt"], item["title"], item["city"], result["verdict"],
                      result["summary"], "; ".join(result["risks"]), item["url"]]
            writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values])
        return Response("\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="olx-run-{run_id}.csv"'})

    @app.get("/")
    def index():
        if not (dist / "index.html").is_file():
            raise HTTPException(503, "Интерфейс ещё не собран")
        return FileResponse(dist / "index.html")

    @app.get("/assets/{asset:path}")
    def asset(asset: str):
        base = (dist / "assets").resolve()
        target = (base / asset).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target)

    return app


app = create_app()

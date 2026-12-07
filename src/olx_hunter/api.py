"""Локальный API для пользовательского интерфейса."""

from contextlib import asynccontextmanager
import csv
from datetime import datetime, timezone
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
from .service import ScanBusy, prepare_database, resume_analysis, run_scan, run_watch
from .storage import connect, run_summaries

ROOT = Path(__file__).resolve().parents[2]
ACTIVE_PHASES = {"starting", "searching", "analyzing", "watching"}


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: Config
    api_key: str | None = Field(default=None, max_length=1024)


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retry_failed: bool = False


class ScanRequest(AnalysisRequest):
    limit: int | None = Field(default=None, ge=1)


class WatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval_seconds: int | None = Field(default=None, ge=15, le=3600)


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
    job = {"phase": "idle", "run_id": None, "error": None, "watch": False}
    watch_stop = {"event": None}

    def key_present():
        values = dotenv_values(env_path) if env_path.exists() else {}
        return bool(os.getenv("LLM_API_KEY") or os.getenv("OPENCODE_API_KEY") or
                    values.get("LLM_API_KEY") or values.get("OPENCODE_API_KEY"))

    def update_job(**values):
        with mutex:
            job.update(values)

    @asynccontextmanager
    async def lifespan(app):
        prepare_database(db_path, recover=True)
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

    def start_job(work, run_id=None, watch=False):
        def worker():
            try:
                work()
            except ScanBusy:
                update_job(phase="failed", error="Уже выполняется другое сканирование.", watch=False)
            except Exception:
                update_job(phase="failed", error="Не удалось завершить обработку. Проверьте историю запуска.", watch=False)

        with mutex:
            if job["phase"] in ACTIVE_PHASES:
                raise HTTPException(409, "Поиск уже выполняется")
            job.clear()
            job.update(phase="starting", run_id=run_id, error=None, watch=watch)
        threading.Thread(target=worker, daemon=True).start()
        return {"started": True}

    @app.post("/api/scans", status_code=202)
    def start_scan(options: ScanRequest):
        if not config_path.exists() or not key_present():
            raise HTTPException(400, "Сначала завершите настройку")
        config = load_config(config_path)
        return start_job(lambda: run_scan(
            config, db_path, None, options.limit, True, options.retry_failed,
            collect, ask_model, progress=update_job,
        ))

    @app.post("/api/watch", status_code=202)
    def start_watch(options: WatchRequest):
        if not config_path.exists() or not key_present():
            raise HTTPException(400, "Сначала завершите настройку")
        config = load_config(config_path)
        event = threading.Event()

        def work():
            with mutex:
                watch_stop["event"] = event
            try:
                run_watch(config, db_path, collect, ask_model, progress=update_job,
                          stop=event, interval_seconds=options.interval_seconds)
            finally:
                with mutex:
                    if watch_stop["event"] is event:
                        watch_stop["event"] = None

        return start_job(work, watch=True)

    @app.post("/api/watch/stop")
    def stop_watch():
        with mutex:
            event = watch_stop["event"]
        if event is None:
            raise HTTPException(409, "Фоновый поиск не запущен")
        event.set()
        return {"stopping": True}

    @app.post("/api/runs/{run_id}/resume-analysis", status_code=202)
    def restart_analysis(run_id: int, options: AnalysisRequest):
        if not key_present():
            raise HTTPException(400, "Сначала укажите ключ модели")
        with connect(db_path) as db:
            rows = run_summaries(db, run_id=run_id, limit=1)
        if not rows:
            raise HTTPException(404, "Запуск не найден")
        run = rows[0]
        if not run["pending"]:
            raise HTTPException(409, "В очереди этого запуска нет объявлений")
        if run["pending"] == run["needs_retry"] and not options.retry_failed:
            raise HTTPException(409, "Оставшиеся карточки требуют явного повтора")
        retry_time = run["analysis_retry_at"]
        if retry_time and datetime.fromisoformat(retry_time) > datetime.now(timezone.utc):
            raise HTTPException(409, "Сервис модели ещё ограничивает запросы")
        return start_job(lambda: resume_analysis(
            db_path, run_id, options.retry_failed, ask_model, progress=update_job,
        ), run_id)

    @app.get("/api/scans/current")
    def scan_status():
        with mutex:
            status = dict(job)
        run = None
        if status["run_id"] is not None or status["phase"] == "idle":
            with connect(db_path) as db:
                rows = run_summaries(db, run_id=status["run_id"], limit=1)
            if rows:
                run = rows[0]
                status["run_id"] = run["id"]
                if status["phase"] == "idle":
                    status["phase"] = run["status"]
        return {**status, "run": run, "processed": run["saved"] if run else 0}

    @app.get("/api/runs")
    def runs():
        with connect(db_path) as db:
            return run_summaries(db)

    @app.get("/api/listings")
    def listings(run_id: int | None = None, favorites: bool = False, included: bool = False):
        with connect(db_path) as db:
            if favorites:
                rows = db.execute("""
                    SELECT i.listing_id, i.run_id, i.snapshot, i.result, i.reason, i.included, l.favorite, l.olx_id
                    FROM listings l JOIN run_items i ON l.id=i.listing_id
                    WHERE l.favorite=1 AND i.run_id=(
                        SELECT max(j.run_id) FROM run_items j WHERE j.listing_id=l.id
                    ) ORDER BY i.run_id DESC, i.listing_id DESC
                """).fetchall()
            else:
                if run_id is None:
                    run_id = db.execute("SELECT max(id) FROM runs").fetchone()[0]
                rows = db.execute("""
                    SELECT i.listing_id, i.run_id, i.snapshot, i.result, i.reason, i.included, l.favorite, l.olx_id
                    FROM run_items i JOIN listings l ON l.id=i.listing_id
                    WHERE i.run_id=? AND (?=0 OR i.included=1) ORDER BY i.listing_id DESC
                """, (run_id, included)).fetchall()
        results = []
        seen = set()
        for row in rows:
            identity = row["olx_id"] or row["listing_id"]
            if favorites and identity in seen:
                continue
            seen.add(identity)
            results.append({
                "id": row["listing_id"], "run_id": row["run_id"],
                "listing": json.loads(row["snapshot"]),
                "analysis": json.loads(row["result"]) if row["result"] else None,
                "reason": row["reason"], "included": bool(row["included"]),
                "favorite": bool(row["favorite"]),
            })
        return results

    @app.put("/api/listings/{listing_id}/favorite")
    def favorite(listing_id: int, data: FavoriteUpdate):
        with connect(db_path) as db:
            with db:
                updated = db.execute("""
                    UPDATE listings SET favorite=?
                    WHERE id=? OR olx_id=(SELECT olx_id FROM listings WHERE id=?)
                    RETURNING id
                """, (int(data.favorite), listing_id, listing_id)).fetchall()
                if not updated:
                    raise HTTPException(404, "Объявление не найдено")
        return {"favorite": data.favorite, "ids": [row["id"] for row in updated]}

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

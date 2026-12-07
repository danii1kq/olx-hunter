"""Общий конвейер для интерфейса и командной строки."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import inspect
import json
from queue import SimpleQueue
import sys
from threading import Event, RLock
from time import perf_counter

import requests

from .analysis import cache_key, payload_for
from .config import Config
from .listings import filter_reason, read_listings
from .storage import (
    SCHEMA_VERSION, connect, initialize, recover_runs, reserve_attempt,
    save_item, schema_version, start_run,
)


class ScanBusy(ValueError):
    pass


@contextmanager
def scan_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        file.seek(0)
        if sys.platform == "win32":
            import msvcrt
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ScanBusy("Уже выполняется другое сканирование") from exc
        else:
            import fcntl
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ScanBusy("Уже выполняется другое сканирование") from exc
        try:
            yield
        finally:
            if sys.platform == "win32":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def prepare_database(path, *, recover=False):
    ready = False
    if path.exists():
        with connect(path) as db:
            ready = schema_version(db) == SCHEMA_VERSION
    if ready and not recover:
        return
    try:
        with scan_lock(path.parent / "scan.lock"):
            initialize(path)
            if recover:
                with connect(path) as db:
                    recover_runs(db)
    except ScanBusy:
        if not ready:
            raise


def retry_at(headers):
    now = datetime.now(timezone.utc)
    delay = headers.get("Retry-After", "")
    try:
        if delay.isdecimal():
            return (now + timedelta(seconds=int(delay))).isoformat()
        until = parsedate_to_datetime(delay)
        if until.tzinfo is not None and until > now:
            return until.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        pass
    return (now + timedelta(minutes=1)).isoformat()


def _included(result, config):
    analysis = json.loads(result)
    return analysis["score"] >= config.min_score and analysis["verdict"] == "inspect"


def _set_item(db, run_id, listing_id, reason, *, result=None, included=False, keep_payload=True):
    db.execute("""
        UPDATE run_items SET reason=?, result=?, included=?,
            analysis_input=CASE WHEN ? THEN analysis_input END
        WHERE run_id=? AND listing_id=?
    """, (reason, result, included, keep_payload, run_id, listing_id))


def _process_analysis(db_path, run_id, config, listing_ids, analyser, retry_failed, cancelled=None):
    lock = RLock()
    pause = Event()
    state = {"used": 0, "message": None, "until": None, "model_seconds": 0.0}

    def set_pause(message, until=None):
        with lock:
            if state["message"] is None:
                state["message"] = message
                state["until"] = until
            pause.set()

    def process(listing_id):
        if cancelled and cancelled.is_set() or pause.is_set():
            return
        with connect(db_path) as db:
            item = db.execute(
                "SELECT analysis_input FROM run_items WHERE run_id=? AND listing_id=?",
                (run_id, listing_id),
            ).fetchone()
            if item is None or item["analysis_input"] is None:
                return
            payload = json.loads(item["analysis_input"])
            key = cache_key(payload, config.ai.model)
            cached = db.execute("SELECT result FROM analyses WHERE cache_key=?", (key,)).fetchone()
            if cached:
                with db:
                    result = cached["result"]
                    _set_item(db, run_id, listing_id, None, result=result,
                              included=_included(result, config), keep_payload=False)
                return

            previous = db.execute("""
                SELECT count(*) AS total, count(CASE WHEN outcome='failed' THEN 1 END) AS legacy
                FROM attempts WHERE cache_key=? AND outcome IN ('reserved','ambiguous','invalid_response','failed')
            """, (key,)).fetchone()
            total, legacy = previous["total"], previous["legacy"]
            if total >= 2 and total != legacy:
                with db:
                    _set_item(db, run_id, listing_id, "retry_limit", keep_payload=False)
                return
            if total and not retry_failed:
                with db:
                    _set_item(db, run_id, listing_id, "retry_requires_confirmation")
                return

            with lock:
                if pause.is_set():
                    return
                if state["used"] >= config.ai.max_per_run:
                    set_pause("Достигнут лимит текущей сессии анализа.")
                    return
                attempt = reserve_attempt(db, run_id, listing_id, key, config.ai.max_per_day)
                if attempt is None:
                    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
                    set_pause("Достигнут суточный лимит запросов к модели.",
                              datetime.combine(tomorrow, datetime.min.time(), timezone.utc).isoformat())
                    return
                state["used"] += 1

            result = None
            start = perf_counter()
            try:
                result = analyser(payload, config.ai.model).model_dump_json()
                outcome, reason = "success", None
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if status in (401, 403):
                    set_pause("Модель отклонила ключ или доступ. Проверьте настройки.")
                    outcome, reason = "auth_rejected", "analysis_pending"
                elif status == 429:
                    set_pause("Сервис модели ограничил запросы. Продолжите анализ после паузы.",
                              retry_at(exc.response.headers))
                    outcome, reason = "rate_limited", "analysis_pending"
                else:
                    set_pause("Ошибка сервиса модели. Для текущей карточки нужен явный повтор.")
                    outcome, reason = "ambiguous", "retry_requires_confirmation"
            except (requests.ConnectionError, requests.Timeout):
                set_pause("Связь с моделью прервалась. Для текущей карточки нужен явный повтор.")
                outcome, reason = "ambiguous", "retry_requires_confirmation"
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError):
                outcome, reason = "invalid_response", "retry_requires_confirmation"
            finally:
                with lock:
                    state["model_seconds"] += perf_counter() - start

            if outcome in {"ambiguous", "invalid_response"} and total:
                reason = "retry_limit"
            with lock:
                message, until = state["message"], state["until"]
            with db:
                db.execute("UPDATE attempts SET outcome=? WHERE id=?", (outcome, attempt))
                if result:
                    db.execute("INSERT INTO analyses VALUES(?,?) ON CONFLICT DO NOTHING", (key, result))
                _set_item(db, run_id, listing_id, reason, result=result,
                          included=bool(result and _included(result, config)),
                          keep_payload=not result and reason != "retry_limit")
                if message:
                    db.execute("UPDATE runs SET analysis_error=?, analysis_retry_at=? WHERE id=?",
                               (message, until, run_id))

    with ThreadPoolExecutor(max_workers=max(1, config.ai.workers)) as executor:
        list(executor.map(process, listing_ids))
    return state["message"], state["until"], state["model_seconds"]


def _analysis_worker(path, run_id, config, listing_ids, analyser, retry_failed, cancelled):
    return _process_analysis(path, run_id, config, listing_ids, analyser, retry_failed, cancelled)


def _finish_run(db, run_id, outcome, metrics):
    message, retry_time, model_seconds = outcome
    row = db.execute("SELECT collection_error FROM runs WHERE id=?", (run_id,)).fetchone()
    remaining, terminal = db.execute("""
        SELECT count(analysis_input), count(CASE WHEN reason='retry_limit' THEN 1 END)
        FROM run_items WHERE run_id=?
    """, (run_id,)).fetchone()
    if not message and (remaining or terminal):
        message = ("Некоторые объявления ожидают подтверждения повторного анализа." if remaining
                   else "Для некоторых объявлений исчерпаны попытки анализа.")
    partial = bool(row["collection_error"] or message)
    phase = "partial" if partial else "completed"
    with db:
        db.execute("UPDATE runs SET status=?, analysis_error=?, analysis_retry_at=? WHERE id=?",
                   (phase, message, retry_time, run_id))
    metrics["model_seconds"] = round(model_seconds, 3)
    return partial, row["collection_error"] or message


def run_scan(config, db_path, input_path, limit, use_ai, retry_failed, collector, analyser,
             progress=None, *, run_id=None, keep_open=False, stop=None, skip_known=False):
    progress = progress or (lambda **_: None)
    with scan_lock(db_path.parent / "scan.lock"):
        initialize(db_path)
        with connect(db_path) as db:
            recover_runs(db, keep_id=run_id)
            if run_id is None:
                run_id = start_run(db, config)
            elif db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
                raise ValueError("Запуск не найден")
            else:
                with db:
                    db.execute("""UPDATE runs SET status='running', collection_error=NULL,
                        analysis_error=NULL, analysis_retry_at=NULL WHERE id=?""", (run_id,))
            started_at = datetime.now(timezone.utc)
            started = perf_counter()
            progress(run_id=run_id, phase="searching")
            queue = SimpleQueue()
            cancelled = stop or Event()
            processed = 0
            metrics = {}
            known = set()
            if skip_known:
                known = {row[0] for row in db.execute("""
                    SELECT DISTINCT l.olx_id FROM listings l JOIN run_items i ON i.listing_id=l.id
                    WHERE i.result IS NOT NULL AND l.olx_id IS NOT NULL
                """)}

            def store(listing, source_reason=None):
                nonlocal processed
                reason = filter_reason(listing, config, datetime.now(timezone.utc), since=started_at)
                if not input_path and reason:
                    return
                reason = reason or source_reason
                payload, cached = None, None
                if reason is None:
                    prepared = payload_for(listing, config)
                    key = cache_key(prepared, config.ai.model)
                    match = db.execute("SELECT result FROM analyses WHERE cache_key=?", (key,)).fetchone()
                    if match:
                        cached = match["result"]
                    elif use_ai:
                        payload = json.dumps(prepared, ensure_ascii=False)
                        reason = "analysis_pending"
                    else:
                        reason = "not_analyzed"
                listing_id = save_item(db, run_id, listing, reason, payload, cached,
                                       bool(cached and _included(cached, config)))
                if listing_id is not None:
                    processed += 1
                    metrics.setdefault("first_saved_seconds", round(perf_counter() - started, 3))
                    if payload is not None:
                        queue.put(listing_id)

            if use_ai:
                for row in db.execute("""SELECT listing_id FROM run_items
                        WHERE run_id=? AND analysis_input IS NOT NULL ORDER BY rowid""", (run_id,)):
                    queue.put(row[0])

            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    if use_ai:
                        future = executor.submit(
                            _analysis_worker, db_path, run_id, config, iter(queue.get, None),
                            analyser, retry_failed, cancelled,
                        )
                    try:
                        if input_path:
                            listings, errors = read_listings(input_path)
                            for listing in listings:
                                store(listing)
                            source_error = None
                            limited = False
                        else:
                            kwargs = {"on_listing": store}
                            parameters = inspect.signature(collector).parameters
                            if "known" in parameters:
                                kwargs["known"] = known
                            if "cancelled" in parameters:
                                kwargs["cancelled"] = cancelled
                            source = collector(config, limit, **kwargs)
                            errors, source_error, limited = source.errors, source.error, source.limited
                        metrics["collection_seconds"] = round(perf_counter() - started, 3)
                        if errors and not source_error:
                            source_error = f"Не удалось обработать карточек или страниц: {errors}."
                        with db:
                            if keep_open:
                                db.execute("""UPDATE runs SET
                                    collection_finished=CASE WHEN ? THEN 1 ELSE collection_finished END,
                                    collection_error=? WHERE id=?""",
                                    (not source_error and not limited, source_error, run_id))
                            else:
                                db.execute("UPDATE runs SET collection_finished=?, collection_error=? WHERE id=?",
                                           (not source_error and not limited, source_error, run_id))
                        progress(phase="analyzing" if use_ai else "searching")
                    except BaseException:
                        cancelled.set()
                        raise
                    finally:
                        queue.put(None)
                    outcome = future.result() if use_ai else (None, None, 0.0)
                partial, message = _finish_run(db, run_id, outcome, metrics)
                if keep_open:
                    with db:
                        db.execute("UPDATE runs SET status='watching' WHERE id=?", (run_id,))
            except BaseException:
                recover_runs(db)
                raise
    if keep_open:
        progress(phase="watching", metrics=metrics)
    else:
        progress(phase="partial" if partial else "completed", metrics=metrics)
    return run_id, partial, processed, errors, message


def run_watch(config, db_path, collector, analyser, use_ai=True, progress=None, *,
              stop=None, interval_seconds=None):
    progress = progress or (lambda **_: None)
    stop = stop or Event()
    interval = interval_seconds or config.watch_interval_seconds
    run_id = None
    try:
        while not stop.is_set():
            try:
                run_id, *_ = run_scan(
                    config, db_path, None, None, use_ai, False, collector, analyser,
                    progress=progress, run_id=run_id, keep_open=True, stop=stop, skip_known=True,
                )
            except ScanBusy:
                progress(phase="watching", run_id=run_id, error="Уже выполняется другое сканирование.")
            if stop.wait(interval):
                break
    finally:
        if run_id is not None:
            with connect(db_path) as db, db:
                db.execute("""UPDATE runs SET status='completed'
                    WHERE id=? AND status IN ('watching', 'running', 'partial')""", (run_id,))
        progress(phase="completed", run_id=run_id, watch=False)


def resume_analysis(db_path, run_id, retry_failed, analyser, progress=None):
    progress = progress or (lambda **_: None)
    with scan_lock(db_path.parent / "scan.lock"), connect(db_path) as db:
        run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise ValueError("Запуск не найден")
        config = Config.model_validate_json(run["profile"])
        if run["analysis_retry_at"] and datetime.fromisoformat(run["analysis_retry_at"]) > datetime.now(timezone.utc):
            raise ValueError("Сервис модели ещё ограничивает запросы")
        ids = [row[0] for row in db.execute("""
            SELECT listing_id FROM run_items
            WHERE run_id=? AND analysis_input IS NOT NULL ORDER BY rowid
        """, (run_id,))]
        if not ids:
            raise ValueError("В очереди этого запуска нет объявлений")
        with db:
            db.execute("UPDATE runs SET status='running', analysis_error=NULL, analysis_retry_at=NULL WHERE id=?",
                       (run_id,))
        progress(run_id=run_id, phase="analyzing")
        try:
            outcome = _process_analysis(db_path, run_id, config, ids, analyser, retry_failed)
            metrics = {}
            partial, message = _finish_run(db, run_id, outcome, metrics)
        except BaseException:
            recover_runs(db)
            raise
    progress(phase="partial" if partial else "completed", metrics=metrics)
    return partial, message

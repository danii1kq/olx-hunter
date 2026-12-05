"""Общий конвейер для интерфейса и командной строки."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sys

import requests

from .analysis import cache_key, payload_for
from .listings import filter_reason, read_listings
from .storage import connect, reserve_attempt, save_item, start_run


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
                raise ValueError("Уже выполняется другое сканирование") from exc
        else:
            import fcntl
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError("Уже выполняется другое сканирование") from exc
        try:
            yield
        finally:
            if sys.platform == "win32":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_UN)


def run_scan(config, db_path, input_path, limit, use_ai, retry_failed, collector, analyser, progress=None):
    progress = progress or (lambda **_: None)
    with scan_lock(db_path.parent / "scan.lock"), connect(db_path) as db:
        run_id = start_run(db, config)
        now = datetime.now(timezone.utc)
        partial = False
        stop_ai = False
        processed = 0
        errors = 0
        message = None
        progress(run_id=run_id, phase="searching", processed=0)

        def process(listing):
            nonlocal partial, stop_ai, processed, message
            reason = filter_reason(listing, config, now)
            listing_id = save_item(db, run_id, listing, reason)
            processed += 1
            progress(phase="analyzing" if use_ai else "searching", processed=processed)
            if reason:
                return
            payload = payload_for(listing, config)
            key = cache_key(payload, config.ai.model)
            cached = db.execute("SELECT result FROM analyses WHERE cache_key=?", (key,)).fetchone()
            result = cached[0] if cached else None
            if not result and use_ai and not stop_ai:
                previous = db.execute("SELECT count(*) FROM attempts WHERE cache_key=?", (key,)).fetchone()[0]
                if previous and not retry_failed:
                    reason = "retry_requires_confirmation"
                    message = "Некоторые объявления ожидают повторного анализа."
                elif previous >= 2:
                    reason = "retry_limit"
                    message = "Для некоторых объявлений достигнут лимит попыток анализа."
                else:
                    attempt = reserve_attempt(db, run_id, key, config.ai.max_per_run, config.ai.max_per_day)
                    if attempt is None:
                        reason = "ai_limit"
                        message = "Достигнут лимит запросов к модели."
                    else:
                        try:
                            result = analyser(payload, config.ai.model).model_dump_json()
                        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                            reason = "ai_error"
                            message = "Не удалось получить оценку модели. Проверьте ключ и лимиты."
                            stop_ai = True
                        with db:
                            db.execute("UPDATE attempts SET outcome=? WHERE id=?", ("success" if result else "failed", attempt))
                            if result:
                                db.execute("INSERT OR IGNORE INTO analyses VALUES(?,?)", (key, result))
                if reason:
                    partial = True
            if not result and not reason:
                reason = "ai_not_available" if stop_ai else "not_analyzed"
            score = json.loads(result) if result else None
            included = bool(score and score["score"] >= config.min_score and score["verdict"] == "inspect")
            with db:
                db.execute("UPDATE run_items SET reason=?, result=?, included=? WHERE run_id=? AND listing_id=?",
                           (reason, result, included, run_id, listing_id))
            progress(phase="searching", processed=processed)

        try:
            if input_path:
                listings, errors = read_listings(input_path)
                for listing in listings:
                    process(listing)
            else:
                source = collector(config, limit, on_listing=process)
                errors = source.errors
                if source.error:
                    message = source.error
                    partial = True
            partial = partial or errors > 0
            with db:
                db.execute("UPDATE runs SET status=? WHERE id=?", ("partial" if partial else "completed", run_id))
        except BaseException:
            with db:
                db.execute("UPDATE runs SET status='interrupted' WHERE id=?", (run_id,))
            raise
        progress(phase="partial" if partial else "completed", processed=processed, error=message)
        return run_id, partial, processed, errors, message

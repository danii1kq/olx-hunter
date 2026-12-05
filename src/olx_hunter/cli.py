import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
from pydantic import ValidationError
import requests
from rich.console import Console
from rich.table import Table
from rich.text import Text

from .analysis import ask_model, cache_key, payload_for
from .config import load_config
from .listings import filter_reason, read_listings
from .olx import collect
from .storage import connect, reserve_attempt, save_item, start_run

console = Console(highlight=False)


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


def scan(args):
    config = load_config(args.config)
    if not 1 <= args.limit <= 20:
        raise ValueError("Лимит объявлений должен быть от 1 до 20")
    if args.ai:
        load_dotenv(dotenv_path=".env")
        if not (os.getenv("LLM_API_KEY") or os.getenv("OPENCODE_API_KEY")):
            raise ValueError("Добавьте LLM_API_KEY в .env")
    with scan_lock(args.db.parent / "scan.lock"), connect(args.db) as db:
        run_id = start_run(db, config)
        now = datetime.now(timezone.utc)
        partial = False
        stop_ai = False
        try:
            if args.input:
                listings, errors = read_listings(args.input)
            else:
                console.print("Получаю объявления OLX, между запросами выдерживается пауза.")
                source = collect(config, args.limit)
                listings, errors = source.listings, source.errors
                if source.error:
                    console.print(f"Источник OLX: {source.error}", markup=False)
                    partial = True
            partial = partial or errors > 0
            for listing in listings:
                reason = filter_reason(listing, config, now)
                listing_id = save_item(db, run_id, listing, reason)
                if reason:
                    continue
                payload = payload_for(listing, config)
                key = cache_key(payload, config.ai.model)
                cached = db.execute("SELECT result FROM analyses WHERE cache_key=?", (key,)).fetchone()
                result = cached[0] if cached else None
                if not result and args.ai and not stop_ai:
                    previous = db.execute("SELECT count(*) FROM attempts WHERE cache_key=?", (key,)).fetchone()[0]
                    if previous and not args.retry_failed:
                        reason = "retry_requires_confirmation"
                        partial = True
                        continue_processing = False
                    elif previous >= 2:
                        reason = "retry_limit"
                        partial = True
                        continue_processing = False
                    else:
                        continue_processing = True
                    attempt = reserve_attempt(db, run_id, key, config.ai.max_per_run, config.ai.max_per_day) if continue_processing else None
                    if attempt is None and continue_processing:
                        reason = "ai_limit"
                        partial = True
                    elif attempt is not None:
                        try:
                            result = ask_model(payload, config.ai.model).model_dump_json()
                        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
                            reason = "ai_error"
                            partial = True
                            stop_ai = True
                            status = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
                            console.print(f"Ошибка модели{f' HTTP {status}' if status else ''}. Запуск сохранён.")
                        with db:
                            db.execute("UPDATE attempts SET outcome=? WHERE id=?", ("success" if result else "failed", attempt))
                            if result:
                                db.execute("INSERT OR IGNORE INTO analyses VALUES(?,?)", (key, result))
                if not result and not reason:
                    reason = "ai_not_available" if stop_ai else "not_analyzed"
                score = json.loads(result) if result else None
                included = bool(score and score["score"] >= config.min_score and score["verdict"] == "inspect")
                with db:
                    db.execute("UPDATE run_items SET reason=?, result=?, included=? WHERE run_id=? AND listing_id=?",
                               (reason, result, included, run_id, listing_id))
            with db:
                db.execute("UPDATE runs SET status=? WHERE id=?", ("partial" if partial else "completed", run_id))
        except BaseException:
            with db:
                db.execute("UPDATE runs SET status='interrupted' WHERE id=?", (run_id,))
            raise
        console.print(f"Запуск {run_id}. Прочитано: {len(listings)}, ошибок карточек: {errors}.")
        show_run(db, run_id, only_top=True)
        return 1 if partial else 0


def show_run(db, run_id, only_top=False):
    run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        raise ValueError("Запуск не найден")
    rows = db.execute("SELECT * FROM run_items WHERE run_id=?", (run_id,)).fetchall()
    table = Table(title=f"Запуск {run_id} ({run['status']})", expand=True)
    for heading in ("Оценка", "Цена, ₸", "Объявление", "Город", "Вердикт", "Ссылка"):
        table.add_column(heading)
    ordered = sorted(rows, key=lambda row: (-(json.loads(row["result"])["score"] if row["result"] else 0),
                                           json.loads(row["snapshot"]).get("price_kzt") or 10**20))
    displayed = 0
    for row in ordered:
        if only_top and not row["included"]:
            continue
        item = json.loads(row["snapshot"])
        result = json.loads(row["result"]) if row["result"] else None
        table.add_row(str(result["score"]) if result else "-", str(item["price_kzt"] or "-"),
                      Text(item["title"]), Text(item["city"] or "-"), result["verdict"] if result else row["reason"], Text(item["url"]))
        if result:
            table.add_row("", "", Text(result["summary"]), "", Text("; ".join(result["risks"])), "")
        displayed += 1
    console.print(table, markup=False)
    if not displayed:
        console.print("Подходящих оценённых объявлений нет. Для причин используйте history.")
    reasons = {}
    for row in rows:
        label = row["reason"] or ("в подборке" if row["included"] else "ниже порога или уточнить")
        reasons[label] = reasons.get(label, 0) + 1
    console.print("Результаты: " + ", ".join(f"{key}={value}" for key, value in reasons.items()), markup=False)


def history(args):
    with connect(args.db) as db:
        if args.run_id:
            show_run(db, args.run_id)
        else:
            for row in db.execute("SELECT id, started_at, status FROM runs ORDER BY id DESC"):
                console.print(f"{row['id']}  {row['started_at']}  {row['status']}")
    return 0


def export(args):
    with connect(args.db) as db:
        if not db.execute("SELECT 1 FROM runs WHERE id=?", (args.run_id,)).fetchone():
            raise ValueError("Запуск не найден")
        rows = db.execute("SELECT snapshot,result FROM run_items WHERE run_id=? AND included=1", (args.run_id,)).fetchall()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, quoting=csv.QUOTE_ALL)
        writer.writerow(["score", "price_kzt", "title", "city", "verdict", "summary", "risks", "url"])
        for row in rows:
            item, result = json.loads(row["snapshot"]), json.loads(row["result"])
            values = [result["score"], item["price_kzt"], item["title"], item["city"], result["verdict"],
                      result["summary"], "; ".join(result["risks"]), item["url"]]
            writer.writerow(["'" + str(v) if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in values])
    temporary.replace(args.output)
    console.print(f"Отчёт сохранён: {args.output}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="olx-hunter")
    parser.add_argument("--db", type=Path, default=Path("data/hunter.sqlite3"))
    sub = parser.add_subparsers(dest="command", required=True)
    scan_parser = sub.add_parser("scan")
    scan_parser.add_argument("--config", type=Path, default=Path("config.local.toml"))
    scan_parser.add_argument("--input", type=Path, help="Импортировать JSON вместо поиска на OLX")
    scan_parser.add_argument("--limit", type=int, default=20, help="Число карточек OLX для подробного просмотра, от 1 до 20")
    scan_parser.add_argument("--ai", action="store_true")
    scan_parser.add_argument("--retry-failed", action="store_true", help="Разрешить повтор неопределённой или неудачной попытки")
    scan_parser.set_defaults(func=scan)
    history_parser = sub.add_parser("history")
    history_parser.add_argument("--run-id", type=int)
    history_parser.set_defaults(func=history)
    export_parser = sub.add_parser("export")
    export_parser.add_argument("--run-id", type=int, required=True)
    export_parser.add_argument("--output", type=Path, required=True)
    export_parser.set_defaults(func=export)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError, ValidationError) as exc:
        console.print(f"Ошибка: {exc}", markup=False)
        return 2
    except KeyboardInterrupt:
        console.print("Остановлено пользователем")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import csv
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from .analysis import ask_model
from .config import load_config
from .olx import collect
from .storage import connect
from .service import prepare_database, resume_analysis, run_scan, run_watch

console = Console(highlight=False)


def require_model_key():
    load_dotenv(dotenv_path=".env")
    if not (os.getenv("LLM_API_KEY") or os.getenv("OPENCODE_API_KEY")):
        raise ValueError("Добавьте LLM_API_KEY в .env")


def scan(args):
    config = load_config(args.config)
    if args.limit is not None and args.limit < 1:
        raise ValueError("Лимит объявлений должен быть положительным")
    if args.ai:
        require_model_key()
    run_id, partial, processed, errors, message = run_scan(
        config, args.db, args.input, args.limit, args.ai, args.retry_failed, collect, ask_model
    )
    if message:
        console.print(message, markup=False)
    console.print(f"Запуск {run_id}. Прочитано: {processed}, ошибок карточек: {errors}.")
    with connect(args.db) as db:
        show_run(db, run_id, only_top=True)
    return 1 if partial else 0


def resume(args):
    require_model_key()
    prepare_database(args.db)
    partial, message = resume_analysis(args.db, args.run_id, args.retry_failed, ask_model)
    if message:
        console.print(message, markup=False)
    with connect(args.db) as db:
        show_run(db, args.run_id, only_top=True)
    return 1 if partial else 0


def watch(args):
    config = load_config(args.config)
    if args.ai:
        require_model_key()
    prepare_database(args.db, recover=True)
    console.print("Слежу за новыми объявлениями. Для остановки нажмите Ctrl+C.", markup=False)
    run_watch(config, args.db, collect, ask_model, use_ai=args.ai,
              interval_seconds=args.interval)
    return 0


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
    prepare_database(args.db)
    with connect(args.db) as db:
        if args.run_id:
            show_run(db, args.run_id)
        else:
            for row in db.execute("SELECT id, started_at, status FROM runs ORDER BY id DESC"):
                console.print(f"{row['id']}  {row['started_at']}  {row['status']}")
    return 0


def export(args):
    prepare_database(args.db)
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
    scan_parser.add_argument("--limit", type=int, help="Ограничить число карточек OLX для проверки")
    scan_parser.add_argument("--ai", action="store_true")
    scan_parser.add_argument("--retry-failed", action="store_true", help="Разрешить повтор неопределённой или неудачной попытки")
    scan_parser.set_defaults(func=scan)
    resume_parser = sub.add_parser("resume", help="Продолжить анализ сохранённых объявлений")
    resume_parser.add_argument("--run-id", type=int, required=True)
    resume_parser.add_argument("--retry-failed", action="store_true")
    resume_parser.set_defaults(func=resume)
    watch_parser = sub.add_parser("watch", help="Следить за новыми объявлениями в фоне")
    watch_parser.add_argument("--config", type=Path, default=Path("config.local.toml"))
    watch_parser.add_argument("--interval", type=int, help="Пауза между проверками, секунды")
    watch_parser.add_argument("--ai", action="store_true")
    watch_parser.set_defaults(func=watch)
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

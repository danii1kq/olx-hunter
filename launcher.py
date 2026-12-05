"""Подготовка и запуск локального интерфейса одной командой."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"
STATE_PATH = ROOT / ".launcher-state.json"
VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
URL = "http://127.0.0.1:8765"


def digest(paths):
    hasher = hashlib.sha256()
    for path in sorted(paths):
        hasher.update(str(path.relative_to(ROOT)).encode())
        hasher.update(path.read_bytes())
    return hasher.hexdigest()


def run(command, cwd=ROOT):
    subprocess.run(command, cwd=cwd, check=True)


def npm(*args):
    command = ["cmd", "/d", "/s", "/c", "npm", *args] if os.name == "nt" else ["npm", *args]
    run(command, FRONTEND)


def open_when_ready(process):
    for _ in range(200):
        if process.poll() is not None:
            return
        try:
            with socket.create_connection(("127.0.0.1", 8765), timeout=.2):
                webbrowser.open(URL)
                return
        except OSError:
            time.sleep(.1)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.chdir(ROOT)
    if sys.version_info < (3, 12):
        raise RuntimeError("Нужен Python 3.12 или новее")
    if not shutil.which("node") or not (shutil.which("npm") or shutil.which("npm.cmd")):
        raise RuntimeError("Установите Node.js с npm и запустите команду снова")
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", 8765)) == 0:
            raise RuntimeError("Порт 8765 занят. Закройте приложение, которое его использует")
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not VENV_PYTHON.exists():
        run([sys.executable, "-m", "venv", str(ROOT / ".venv")])
        state = {}
    python_hash = digest([ROOT / "pyproject.toml"])
    if state.get("python") != python_hash:
        print("Устанавливаем зависимости Python...", flush=True)
        run([str(VENV_PYTHON), "-m", "pip", "install", "-e", str(ROOT)])
        state["python"] = python_hash
    browser_check = subprocess.run([str(VENV_PYTHON), "-c", "from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); ok=Path(p.chromium.executable_path).exists(); p.stop(); raise SystemExit(not ok)"], cwd=ROOT)
    if browser_check.returncode:
        print("Устанавливаем браузер для поиска...", flush=True)
        run([str(VENV_PYTHON), "-m", "playwright", "install", "chromium"])
    npm_hash = digest([FRONTEND / "package-lock.json"])
    if state.get("npm") != npm_hash or not (FRONTEND / "node_modules").exists():
        print("Устанавливаем зависимости интерфейса...", flush=True)
        npm("ci", "--no-audit", "--no-fund")
        state["npm"] = npm_hash
    build_files = [FRONTEND / "package-lock.json", FRONTEND / "index.html", FRONTEND / "vite.config.ts", FRONTEND / "tsconfig.json", *[p for p in (FRONTEND / "src").rglob("*") if p.is_file()]]
    build_hash = digest(build_files)
    if state.get("build") != build_hash or not (FRONTEND / "dist" / "index.html").exists():
        print("Собираем интерфейс...", flush=True)
        npm("run", "build")
        state["build"] = build_hash
    STATE_PATH.write_text(json.dumps(state), encoding="utf-8")
    print(f"OLX Hunter запускается на {URL}. Для остановки нажмите Ctrl+C.", flush=True)
    process = subprocess.Popen([str(VENV_PYTHON), "-m", "uvicorn", "olx_hunter.api:app", "--host", "127.0.0.1", "--port", "8765"], cwd=ROOT)
    threading.Thread(target=open_when_ready, args=(process,), daemon=True).start()
    try:
        return process.wait()
    except KeyboardInterrupt:
        process.terminate()
        process.wait(timeout=10)
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Не удалось запустить приложение: {exc}", file=sys.stderr)
        raise SystemExit(1)

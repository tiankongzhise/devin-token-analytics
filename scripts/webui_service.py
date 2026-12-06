#!/usr/bin/env python
"""Manage the hidden localhost WebUI process used by the Windows launcher."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.client import HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from devin_token_analytics.webserver import (
    SHUTDOWN_HEADER,
    SHUTDOWN_HEADER_VALUE,
    WEBUI_METADATA_FILENAME,
    WEBUI_SERVICE_NAME,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DATA_DIR = ROOT / "data"
SQLITE_PATH = DATA_DIR / "devin_tokens.sqlite"
METADATA_PATH = DATA_DIR / WEBUI_METADATA_FILENAME
LOG_PATH = DATA_DIR / "webui-service.log"
USER_AGENT = "devin-token-analytics-service/0.1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def append_log(message: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as stream:
            stream.write(f"[{utc_now()}] {message}\n")
    except OSError:
        pass


def emit(message: str) -> None:
    append_log(message)
    if sys.stdout is None:
        return
    try:
        print(message)
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def client_host(host: str) -> str:
    if host in {"0.0.0.0", "::"}:
        return "127.0.0.1"
    return host


def base_url(host: str, port: int) -> str:
    visible_host = client_host(host)
    if ":" in visible_host and not visible_host.startswith("["):
        visible_host = f"[{visible_host}]"
    return f"http://{visible_host}:{port}"


def probe_server(host: str, port: int, timeout: float = 0.8) -> tuple[str, dict]:
    request = urllib.request.Request(
        f"{base_url(host, port)}/api/server-info",
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            try:
                payload = json.loads(response.read(8192).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return "occupied", {}
            if response.status == 200 and payload.get("service") == WEBUI_SERVICE_NAME:
                return "running", payload
            return "occupied", {}
    except urllib.error.HTTPError as exc:
        if "DevinTokenAnalytics" in exc.headers.get("Server", ""):
            return "running", {}
        return "occupied", {}
    except (urllib.error.URLError, HTTPException, TimeoutError, ConnectionError, OSError):
        return "stopped", {}


def write_metadata(pid: int, host: str, port: int, managed: bool) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "host": host,
        "port": port,
        "managed": managed,
        "started_at_utc": utc_now(),
        "log_path": str(LOG_PATH),
    }
    temporary = METADATA_PATH.with_name(METADATA_PATH.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(METADATA_PATH)


def read_metadata() -> dict | None:
    try:
        return json.loads(METADATA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def remove_metadata() -> None:
    try:
        METADATA_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def venv_python() -> Path | None:
    if os.name == "nt":
        candidates = [
            ROOT / ".venv" / "Scripts" / "pythonw.exe",
            ROOT / ".venv" / "Scripts" / "python.exe",
        ]
    else:
        candidates = [ROOT / ".venv" / "bin" / "python"]
    return next((path for path in candidates if path.is_file()), None)


def open_browser(url: str) -> None:
    try:
        if not webbrowser.open(url, new=2):
            append_log(f"webbrowser.open returned false for {url}")
    except (webbrowser.Error, OSError) as exc:
        append_log(f"webbrowser.open failed for {url}: {exc}")


def spawn_hidden_server(host: str, port: int, python: Path) -> subprocess.Popen:
    command = [
        str(python),
        str(ROOT / "scripts" / "devin_tokens.py"),
        "serve",
        "--host",
        host,
        "--port",
        str(port),
    ]
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("ab", buffering=0) as log:
        log.write(f"\n--- {utc_now()} spawning hidden WebUI on {host}:{port} ---\n".encode("utf-8"))
        kwargs = {
            "cwd": str(ROOT),
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
            "env": environment,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(command, **kwargs)


def wait_until_stopped(host: str, port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state, _ = probe_server(host, port, timeout=0.5)
        if state != "running":
            return True
        time.sleep(0.2)
    return False


def start_service(host: str, port: int, open_ui: bool = True, timeout: float = 12.0) -> int:
    url = base_url(host, port) + "/"
    state, _ = probe_server(host, port)
    if state == "running":
        emit(f"WebUI is already running at {url}")
        if open_ui:
            open_browser(url)
        return 0
    if state == "occupied":
        emit(f"error: port {port} is occupied by another HTTP service: {url}")
        return 4
    if not SQLITE_PATH.is_file():
        emit(f"error: SQLite database not found: {SQLITE_PATH}; run `uv run devin-tokens all` first")
        return 3
    python = venv_python()
    if python is None:
        emit(f"error: project virtualenv Python not found under {ROOT / '.venv'}; run `uv sync` first")
        return 2

    try:
        process = spawn_hidden_server(host, port, python)
    except OSError as exc:
        emit(f"error: failed to spawn hidden WebUI: {exc}")
        return 5
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state, payload = probe_server(host, port, timeout=0.6)
        if state == "running":
            observed_pid = payload.get("pid", process.pid)
            write_metadata(observed_pid, host, port, managed=True)
            emit(f"WebUI is running at {url} (pid {observed_pid})")
            if open_ui:
                open_browser(url)
            return 0
        return_code = process.poll()
        if return_code is not None:
            remove_metadata()
            emit(f"error: hidden WebUI exited during startup with code {return_code}; see {LOG_PATH}")
            return 5
        time.sleep(0.2)

    remove_metadata()
    try:
        process.terminate()
        process.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        try:
            process.kill()
            process.wait(timeout=2)
        except OSError:
            pass
    emit(f"error: hidden WebUI did not become ready within {timeout:.1f}s; see {LOG_PATH}")
    return 6


def stop_service(host: str, port: int, timeout: float = 6.0) -> int:
    state, _ = probe_server(host, port)
    if state == "occupied":
        emit(f"error: port {port} is occupied by another HTTP service; refusing to stop it")
        return 4
    if state == "stopped":
        remove_metadata()
        emit("WebUI is not running")
        return 0

    request = urllib.request.Request(
        f"{base_url(host, port)}/api/shutdown",
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            SHUTDOWN_HEADER: SHUTDOWN_HEADER_VALUE,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            response.read(8192)
    except (urllib.error.URLError, urllib.error.HTTPError, HTTPException, TimeoutError, ConnectionError, OSError) as exc:
        append_log(f"shutdown request ended with {type(exc).__name__}: {exc}")

    if wait_until_stopped(host, port, timeout):
        remove_metadata()
        emit("WebUI stopped")
        return 0
    emit("error: WebUI did not stop before the timeout")
    return 7


def status_service(host: str, port: int) -> int:
    state, payload = probe_server(host, port)
    result = {
        "state": state,
        "url": base_url(host, port) + "/" if state == "running" else None,
        "server": payload or None,
        "metadata": read_metadata(),
    }
    if sys.stdout is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if state != "occupied" else 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage the hidden Devin token analytics WebUI service")
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser after start")
    parser.add_argument("--timeout", type=float, default=12.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "start":
        return start_service(args.host, args.port, open_ui=not args.no_browser, timeout=args.timeout)
    if args.action == "stop":
        return stop_service(args.host, args.port, timeout=max(args.timeout, 1.0))
    return status_service(args.host, args.port)


if __name__ == "__main__":
    raise SystemExit(main())

"""Localhost WebUI server for the SQLite-backed token report.

The server uses only the Python standard library. Static assets are vanilla
HTML/CSS/JS; JSON endpoints query SQLite directly, so the database remains the
single source of truth and no CSV/derived data copy is required.
"""

from __future__ import annotations

from datetime import datetime
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .db import connect, rows as db_rows
from .timeutil import UTC, iso_utc
from .periods import compare_period


def _json_response(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _text_response(handler: BaseHTTPRequestHandler, body: bytes, content_type: str, status: int = 200) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _query_dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    scopes = db_rows(conn, "SELECT * FROM summary_scopes")
    scope_map = {row["scope"]: row for row in scopes}
    trailing = scope_map.get("trailing_24h_to_limit_all", {})
    trailing_start = trailing.get("start_epoch")
    trailing_end = trailing.get("end_epoch")

    projects = db_rows(
        conn,
        "SELECT * FROM summary_project WHERE scope=? ORDER BY total_tokens DESC",
        ("trailing_24h_to_limit_all",),
    )
    models = db_rows(
        conn,
        "SELECT * FROM summary_model WHERE scope=? ORDER BY total_tokens DESC",
        ("trailing_24h_to_limit_all",),
    )
    sessions = db_rows(
        conn,
        "SELECT * FROM summary_session WHERE scope=? ORDER BY total_tokens DESC LIMIT 30",
        ("trailing_24h_to_limit_all",),
    )
    daily = db_rows(conn, "SELECT * FROM usage_daily ORDER BY period_key")
    weekly = db_rows(conn, "SELECT * FROM usage_weekly ORDER BY period_key")
    monthly = db_rows(conn, "SELECT * FROM usage_monthly ORDER BY period_key")
    comparisons = db_rows(conn, "SELECT * FROM period_comparisons ORDER BY period_type, period_key")
    episodes = db_rows(conn, "SELECT * FROM rate_limit_episodes ORDER BY first_seen_epoch")
    target_episode = None
    if episodes:
        latest = episodes[-1]
        latest_day = str(latest.get("first_seen_local") or "")[:10]
        same_day = [row for row in episodes if str(row.get("first_seen_local") or "")[:10] == latest_day]
        target_episode = same_day[0] if same_day else latest
    evidence = []
    if target_episode:
        evidence = db_rows(
            conn,
            "SELECT * FROM rate_limit_events WHERE timestamp_epoch=? ORDER BY line_number LIMIT 1",
            (target_episode.get("first_seen_epoch"),),
        )
    recovery = db_rows(conn, "SELECT * FROM rate_limit_recovery ORDER BY first_hit_epoch, model_scope")
    limit_windows = db_rows(conn, "SELECT * FROM rate_limit_windows ORDER BY hit_epoch")

    if trailing_start is None:
        hourly_peaks = []
        minute_peaks = []
    else:
        hourly_peaks = db_rows(
            conn,
            """
            SELECT * FROM usage_hourly
            WHERE bucket_epoch>=? AND bucket_epoch<? AND generations>0
            ORDER BY total_tokens DESC LIMIT 24
            """,
            (trailing_start, trailing_end),
        )
        minute_peaks = db_rows(
            conn,
            """
            SELECT * FROM usage_project_minute
            WHERE bucket_epoch>=? AND bucket_epoch<? AND generations>0
            ORDER BY total_tokens DESC LIMIT 40
            """,
            (trailing_start, trailing_end),
        )

    hourly_series = db_rows(
        conn,
        """
        SELECT hour_key,bucket_epoch,bucket_local,generations,input_tokens,output_tokens,
               cache_read_tokens,cache_creation_tokens,context_input_tokens,total_tokens
        FROM usage_hourly WHERE generations>0 ORDER BY bucket_epoch
        """,
    )
    daily_project = db_rows(
        conn,
        """
        SELECT event_date_local AS day, project_name,
               COUNT(*) AS generations,
               SUM(input_tokens) AS input_tokens,
               SUM(output_tokens) AS output_tokens,
               SUM(cache_read_tokens) AS cache_read_tokens,
               SUM(cache_creation_tokens) AS cache_creation_tokens,
               SUM(total_tokens) AS total_tokens
        FROM usage_events
        GROUP BY event_date_local, project_name
        ORDER BY event_date_local, total_tokens DESC
        """,
    )
    latest_import = db_rows(conn, "SELECT * FROM import_runs ORDER BY id DESC LIMIT 1")

    return {
        "generated_at_utc": iso_utc(datetime.now(UTC)),
        "latest_import": latest_import[0] if latest_import else None,
        "rate_limit_episode": target_episode,
        "rate_limit_episodes": episodes,
        "rate_limit_recovery": recovery,
        "rate_limit_windows": limit_windows,
        "rate_limit_evidence": evidence[0] if evidence else None,
        "scopes": scopes,
        "projects": projects,
        "models": models,
        "sessions": sessions,
        "daily": daily,
        "weekly": weekly,
        "monthly": monthly,
        "comparisons": comparisons,
        "hourly_peaks": hourly_peaks,
        "minute_peaks": minute_peaks,
        "hourly_series": hourly_series,
        "daily_project": daily_project,
    }


def make_handler(sqlite_path: Path, report_path: Path, web_root: Path):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "DevinTokenAnalytics/0.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            # Keep the terminal usable; uncomment while debugging if needed.
            return

        def do_GET(self) -> None:  # noqa: N802 - stdlib API
            path = unquote(urlparse(self.path).path)
            try:
                if path == "/api/dashboard":
                    conn = connect(sqlite_path)
                    try:
                        _json_response(self, _query_dashboard(conn))
                    finally:
                        conn.close()
                    return
                if path == "/api/period-analysis":
                    query = parse_qs(urlparse(self.path).query)
                    period_type = query.get("type", ["daily"])[0]
                    key = query.get("key", [""])[0]
                    table = {"daily": "usage_daily", "weekly": "usage_weekly", "monthly": "usage_monthly"}.get(period_type)
                    if not table or not key:
                        _json_response(self, {"error": "type must be daily/weekly/monthly and key is required"}, 400)
                        return
                    conn = connect(sqlite_path)
                    try:
                        period_rows = db_rows(conn, f"SELECT * FROM {table} ORDER BY period_key")
                        _json_response(self, compare_period(period_rows, period_type, key))
                    finally:
                        conn.close()
                    return
                if path == "/api/report-markdown":
                    if not report_path.exists():
                        _json_response(self, {"error": "report not found"}, 404)
                        return
                    _json_response(self, {"markdown": report_path.read_text(encoding="utf-8")})
                    return
                if path == "/report.md":
                    if not report_path.exists():
                        _text_response(self, b"report not found", "text/plain; charset=utf-8", 404)
                        return
                    _text_response(
                        self,
                        report_path.read_bytes(),
                        "text/markdown; charset=utf-8",
                    )
                    return
                if path in {"/", "/index.html"}:
                    self._serve_static("index.html")
                    return
                if path.startswith("/static/"):
                    self._serve_static(path.removeprefix("/static/"))
                    return
                _text_response(self, b"not found", "text/plain; charset=utf-8", 404)
            except (OSError, sqlite3.Error) as exc:
                _json_response(self, {"error": str(exc)}, 500)

        def _serve_static(self, relative: str) -> None:
            safe_parts = [part for part in relative.split("/") if part not in {"", ".", ".."}]
            target = web_root.joinpath(*safe_parts).resolve()
            root = web_root.resolve()
            if root not in target.parents and target != root:
                _text_response(self, b"forbidden", "text/plain; charset=utf-8", 403)
                return
            if not target.is_file():
                _text_response(self, b"not found", "text/plain; charset=utf-8", 404)
                return
            content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if target.suffix == ".js":
                content_type = "text/javascript; charset=utf-8"
            elif target.suffix in {".html", ".css", ".svg"}:
                content_type += "; charset=utf-8"
            _text_response(self, target.read_bytes(), content_type)

    return DashboardHandler


def serve(sqlite_path: Path, report_path: Path, web_root: Path, host: str, port: int) -> None:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not web_root.exists():
        raise FileNotFoundError(f"Web root not found: {web_root}")
    handler = make_handler(sqlite_path, report_path, web_root)
    server = ThreadingHTTPServer((host, port), handler)
    url_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    print(f"WebUI listening on http://{url_host}:{server.server_port}/", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()

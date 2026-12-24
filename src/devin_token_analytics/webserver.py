"""Localhost WebUI server for the SQLite-backed token report.

The server uses only the Python standard library. Static assets are vanilla
HTML/CSS/JS; JSON endpoints query SQLite directly, so the database remains the
single source of truth and no CSV/derived data copy is required.
"""

from __future__ import annotations

from datetime import datetime
from ipaddress import ip_address
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from .analysis_check import run_analysis_check
from .analyze_fast import analyze_database_fast
from .db import (
    analysis_needs_rebuild,
    connect,
    enqueue_sync_rows,
    get_sync_meta,
    insert_missing_rows,
    insert_rows,
    mark_analysis_clean,
    mark_analysis_dirty,
    replace_analysis_data,
    rows as db_rows,
    set_sync_meta,
    upsert_dimension_rows,
)
from .identity import annotate_fact_rows, build_identity_context, dimension_rows
from .pgsql_sync import get_sync_status, start_pg_sync_worker
from .portable_bundle import MAX_JSON_BODY_BYTES, PortableBundleError, create_portable_bundle
from . import pricing as pricing_runtime
from .pricing import build_cost_analysis
from .pricing_snapshot import (
    PricingSnapshotError,
    diff_snapshots,
    embedded_pricing_snapshot,
    generate_pricing_snapshot,
    read_snapshot_json,
    source_tree_pricing_data_path,
)
from .extract import (
    attribute_episode_sessions,
    build_rate_limit_episodes,
    build_usage_quota_episodes,
    extract_limit_events_incremental,
    extract_usage_events,
    read_session_titles,
)
from .report import write_markdown_report
from .timeutil import UTC, iso_utc
from .periods import compare_period

WEBUI_SERVICE_NAME = "devin-token-analytics-webui"
WEBUI_METADATA_FILENAME = "webui-service.json"
SHUTDOWN_HEADER = "X-Devin-Token-Analytics-Shutdown"
SHUTDOWN_HEADER_VALUE = "confirmed"
PORTABLE_BUNDLE_HEADER = "X-Devin-Token-Analytics-Portable-Bundle"
PORTABLE_BUNDLE_HEADER_VALUE = "confirmed"
VERIFY_ANALYSIS_HEADER = "X-Devin-Token-Analytics-Verify-Analysis"
VERIFY_ANALYSIS_HEADER_VALUE = "confirmed"
PRICING_REFRESH_HEADER = "X-Devin-Token-Analytics-Refresh-Pricing"
PRICING_REFRESH_HEADER_VALUE = "confirmed"
PRICING_OVERRIDE_FILENAME = "pricing_snapshot.json"
_pricing_refresh_lock = threading.Lock()


class WebUIHTTPServer(ThreadingHTTPServer):
    daemon_threads = False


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


def _is_loopback_client(handler: BaseHTTPRequestHandler) -> bool:
    try:
        address = ip_address(handler.client_address[0])
    except ValueError:
        return False
    ipv4_mapped = getattr(address, "ipv4_mapped", None)
    if ipv4_mapped is not None:
        address = ipv4_mapped
    return address.is_loopback


def _read_json_body(handler: BaseHTTPRequestHandler, max_bytes: int = MAX_JSON_BODY_BYTES) -> dict[str, Any]:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise ValueError("invalid Content-Length") from exc
    if length <= 0 or length > max_bytes:
        raise ValueError(f"request body must be 1..{max_bytes} bytes")
    raw = handler.rfile.read(length)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("request body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    return payload


def _safe_print(message: str) -> None:
    if sys.stdout is None:
        return
    try:
        print(message, flush=True)
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def _remove_owned_service_metadata(sqlite_path: Path) -> None:
    metadata_path = sqlite_path.parent / WEBUI_METADATA_FILENAME
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("pid") != os.getpid():
            return
        metadata_path.unlink(missing_ok=True)
    except (OSError, json.JSONDecodeError):
        pass


def _query_dashboard(conn: sqlite3.Connection, session_titles: dict[str, str] | None = None) -> dict[str, Any]:
    scopes = db_rows(conn, "SELECT * FROM summary_scopes")
    scope_map = {row["scope"]: row for row in scopes}
    overview_scope = "current_day_all"
    overview = scope_map.get(overview_scope, {})
    overview_start = overview.get("start_epoch")
    overview_end = overview.get("end_epoch")

    projects = db_rows(
        conn,
        "SELECT * FROM summary_project WHERE scope=? ORDER BY total_tokens DESC",
        (overview_scope,),
    )
    models = db_rows(
        conn,
        "SELECT * FROM summary_model WHERE scope=? ORDER BY total_tokens DESC",
        (overview_scope,),
    )
    sessions = db_rows(
        conn,
        "SELECT * FROM summary_session WHERE scope=? ORDER BY total_tokens DESC LIMIT 30",
        (overview_scope,),
    )
    devices = db_rows(conn, "SELECT * FROM summary_device ORDER BY scope, total_tokens DESC")
    accounts = db_rows(conn, "SELECT * FROM summary_account ORDER BY scope, total_tokens DESC")
    device_accounts = db_rows(conn, "SELECT * FROM summary_device_account ORDER BY scope, total_tokens DESC")
    sync_status = get_sync_status(conn)
    title_map = session_titles or {}
    for row in sessions:
        row["session_title"] = title_map.get(str(row.get("session_id") or "")) or None
    daily = db_rows(conn, "SELECT * FROM usage_daily ORDER BY period_key DESC")
    weekly = db_rows(conn, "SELECT * FROM usage_weekly ORDER BY period_key DESC")
    monthly = db_rows(conn, "SELECT * FROM usage_monthly ORDER BY period_key DESC")
    comparisons = db_rows(conn, "SELECT * FROM period_comparisons ORDER BY period_type, period_key")
    episodes = db_rows(conn, "SELECT * FROM rate_limit_episodes ORDER BY first_seen_epoch")
    target_episode = None
    first_of_day_episode = None
    if episodes:
        target_episode = episodes[-1]
        latest_day = str(target_episode.get("first_seen_local") or "")[:10]
        same_day = [row for row in episodes if str(row.get("first_seen_local") or "")[:10] == latest_day]
        first_of_day_episode = same_day[0] if same_day else target_episode
    evidence = []
    if target_episode:
        evidence = db_rows(
            conn,
            "SELECT * FROM rate_limit_events WHERE timestamp_epoch=? ORDER BY line_number LIMIT 1",
            (target_episode.get("first_seen_epoch"),),
        )
    recovery = db_rows(conn, "SELECT * FROM rate_limit_recovery ORDER BY first_hit_epoch, model_scope")
    limit_windows = db_rows(conn, "SELECT * FROM rate_limit_windows ORDER BY hit_epoch")
    usage_quota_episodes = db_rows(conn, "SELECT * FROM usage_quota_episodes ORDER BY first_seen_epoch")
    usage_quota_windows = db_rows(conn, "SELECT * FROM usage_quota_windows ORDER BY hit_epoch, window_type")

    if overview_start is None:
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
            (overview_start, overview_end),
        )
        minute_peaks = db_rows(
            conn,
            """
            SELECT * FROM usage_project_minute
            WHERE bucket_epoch>=? AND bucket_epoch<? AND generations>0
            ORDER BY total_tokens DESC LIMIT 40
            """,
            (overview_start, overview_end),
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
        "rate_limit_first_of_day_episode": first_of_day_episode,
        "rate_limit_episodes": episodes,
        "rate_limit_recovery": recovery,
        "rate_limit_windows": limit_windows,
        "usage_quota_episodes": usage_quota_episodes,
        "usage_quota_windows": usage_quota_windows,
        "rate_limit_evidence": evidence[0] if evidence else None,
        "scopes": scopes,
        "overview_scope": overview_scope,
        "projects": projects,
        "models": models,
        "sessions": sessions,
        "devices": devices,
        "accounts": accounts,
        "device_accounts": device_accounts,
        "sync_status": sync_status,
        "daily": daily,
        "weekly": weekly,
        "monthly": monthly,
        "comparisons": comparisons,
        "hourly_peaks": hourly_peaks,
        "minute_peaks": minute_peaks,
        "hourly_series": hourly_series,
        "daily_project": daily_project,
    }


def pricing_override_path(sqlite_path: Path) -> Path:
    return sqlite_path.parent / PRICING_OVERRIDE_FILENAME


def activate_stored_pricing_snapshot(sqlite_path: Path) -> dict[str, Any] | None:
    """Activate the newest valid local runtime override, if one exists.

    The committed module remains a fallback. An override generated on an older
    date than a newer embedded release is ignored rather than deleting it.
    """
    override_path = pricing_override_path(sqlite_path)
    if not override_path.exists():
        return None
    override = read_snapshot_json(override_path)
    embedded = embedded_pricing_snapshot()
    if override.generated_on < embedded.generated_on:
        view = pricing_runtime.activate_embedded_pricing_snapshot()
        active = "embedded-newer"
    else:
        view = pricing_runtime.activate_pricing_snapshot(override, "runtime-override")
        active = "runtime-override"
    return {
        "active": active,
        "generated_on": view.generated_on,
        "override_path": str(override_path),
        "model_count": len(view.rates),
    }


def perform_pricing_refresh(sqlite_path: Path) -> dict[str, Any]:
    """Refresh official pricing, persist it, activate it, and audit old rates."""
    started = time.monotonic()
    before = pricing_runtime.current_pricing_snapshot()
    module_path = source_tree_pricing_data_path()
    override_path = pricing_override_path(sqlite_path)
    result = generate_pricing_snapshot(
        module_output_path=module_path,
        runtime_override_path=override_path,
        module_required=False,
    )
    pricing_runtime.activate_pricing_snapshot(result.snapshot, "runtime-override")
    after = pricing_runtime.current_pricing_snapshot()
    audit = diff_snapshots(before, after)
    snapshot = result.snapshot
    return {
        "ok": True,
        "generated_on": snapshot.generated_on,
        "docs_table_date": snapshot.docs_table_date,
        "model_count": len(snapshot.rates),
        "cli_rate_count": snapshot.cli_rate_count,
        "docs_rate_count": snapshot.docs_rate_count,
        "cost_tier_count": len(snapshot.tiers),
        "free_tier_count": sum(1 for tier in snapshot.tiers.values() if tier == "Free"),
        "cache_write_missing_count": sum(1 for rates in snapshot.rates.values() if rates[2] is None),
        "module_output_path": str(result.module_output_path) if result.module_output_path is not None else None,
        "module_written": result.module_written,
        "runtime_override_path": str(result.runtime_override_path) if result.runtime_override_path is not None else None,
        "runtime_override_written": result.runtime_override_written,
        "warnings": list(result.warnings),
        "audit": audit,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }


def perform_incremental_sync(
    devin_db_path: Path,
    log_dir: Path,
    sqlite_path: Path,
    report_path: Path,
) -> dict[str, Any]:
    """Merge newly persisted rows through the previous complete minute.

    Usage extraction starts a bounded overlap behind the highest imported source
    row so late duplicate copies do not require another full scan. Existing
    request ids are ignored rather than overwriting the earliest persisted copy.
    """
    started = datetime.now(UTC)
    cutoff_epoch = int(started.timestamp() // 60) * 60
    identity = build_identity_context(devin_db_path)
    conn = connect(sqlite_path)
    try:
        max_row = conn.execute(
            "SELECT COALESCE(MAX(first_row_id),0) FROM usage_events WHERE device_id=?",
            (identity.device.device_id,),
        ).fetchone()[0]
        raw_log_scan_state = get_sync_meta(conn, "log_scan_state")
    finally:
        conn.close()
    try:
        log_scan_state = json.loads(raw_log_scan_state) if raw_log_scan_state else None
    except json.JSONDecodeError:
        log_scan_state = None
    since_row_id = max(0, int(max_row or 0) - 5000)
    usage_rows, stats = extract_usage_events(
        devin_db_path,
        imported_at=started,
        since_row_id=since_row_id,
        cutoff_epoch=cutoff_epoch,
    )
    all_rate_rows, all_usage_quota_rows, next_log_scan_state, log_scan_stats = extract_limit_events_incremental(
        log_dir,
        previous_state=log_scan_state,
    )
    rate_rows = [
        row for row in all_rate_rows
        if int(row.get("timestamp_epoch") or 0) < cutoff_epoch
    ]
    usage_quota_rows = [
        row for row in all_usage_quota_rows
        if int(row.get("timestamp_epoch") or 0) < cutoff_epoch
    ]
    usage_rows, _usage_account_stats = annotate_fact_rows(usage_rows, identity, "usage", "request_id")
    rate_rows, _rate_account_stats = annotate_fact_rows(rate_rows, identity, "rate-limit", "event_key")
    usage_quota_rows, _quota_account_stats = annotate_fact_rows(usage_quota_rows, identity, "usage-quota", "event_key")
    used_accounts = {
        row["account_key"]
        for row in [*usage_rows, *rate_rows, *usage_quota_rows]
        if row.get("account_key")
    }
    device_row, account_rows = dimension_rows(identity, used_accounts, now=started)

    conn = connect(sqlite_path)
    try:
        with conn:
            inserted_usage_rows = insert_missing_rows(conn, "usage_events", usage_rows, "event_key")
            inserted_rate_rows = insert_missing_rows(conn, "rate_limit_events", rate_rows, "event_key")
            inserted_quota_rows = insert_missing_rows(conn, "usage_quota_events", usage_quota_rows, "event_key")
            inserted_usage = len(inserted_usage_rows)
            inserted_rate = len(inserted_rate_rows)
            inserted_quota = len(inserted_quota_rows)
            enqueue_sync_rows(conn, "usage_events", inserted_usage_rows)
            enqueue_sync_rows(conn, "rate_limit_events", inserted_rate_rows)
            enqueue_sync_rows(conn, "usage_quota_events", inserted_quota_rows)
            if inserted_usage or inserted_rate or inserted_quota:
                mark_analysis_dirty(conn)
            upsert_dimension_rows(conn, device_row, account_rows, enqueue=True)
            set_sync_meta(conn, "local_device_id", identity.device.device_id)
            set_sync_meta(conn, "local_device_label", identity.device.device_label)
            set_sync_meta(
                conn,
                "log_scan_state",
                json.dumps(next_log_scan_state, ensure_ascii=False, separators=(",", ":")),
            )
            all_rate_rows = db_rows(conn, "SELECT * FROM rate_limit_events ORDER BY timestamp_epoch")
            episodes = build_rate_limit_episodes(all_rate_rows)
            episodes = attribute_episode_sessions(
                episodes,
                db_rows(
                    conn,
                    "SELECT session_id, device_id, account_key, generation_model, finished_at_epoch, total_time_ms"
                    " FROM usage_events",
                ),
            )
            existing_episodes = sorted(
                db_rows(conn, "SELECT * FROM rate_limit_episodes"),
                key=lambda row: str(row.get("episode_id") or ""),
            )
            new_episodes = sorted(episodes, key=lambda row: str(row.get("episode_id") or ""))
            if existing_episodes != new_episodes:
                conn.execute("DELETE FROM rate_limit_episodes")
                insert_rows(conn, "rate_limit_episodes", episodes)
                mark_analysis_dirty(conn)
            all_quota_rows = db_rows(conn, "SELECT * FROM usage_quota_events ORDER BY timestamp_epoch")
            usage_quota_episodes = build_usage_quota_episodes(all_quota_rows)
            existing_quota_episodes = sorted(
                db_rows(conn, "SELECT * FROM usage_quota_episodes"),
                key=lambda row: str(row.get("episode_id") or ""),
            )
            new_quota_episodes = sorted(usage_quota_episodes, key=lambda row: str(row.get("episode_id") or ""))
            if existing_quota_episodes != new_quota_episodes:
                conn.execute("DELETE FROM usage_quota_episodes")
                insert_rows(conn, "usage_quota_episodes", usage_quota_episodes)
                mark_analysis_dirty(conn)
            import_run = {
                "imported_at_utc": iso_utc(started),
                "device_id": identity.device.device_id,
                "source_db_path": str(devin_db_path),
                "source_db_size": stats.get("source_db_size"),
                "source_db_mtime_epoch": stats.get("source_db_mtime_epoch"),
                "log_dir": str(log_dir),
                "usage_rows_seen": stats.get("assistant_metric_rows", 0),
                "unique_generations": stats.get("unique_generations", 0),
                "duplicate_rows_removed": stats.get("duplicate_rows_removed", 0),
                "rate_limit_rows": len(rate_rows),
                "usage_quota_rows": len(usage_quota_rows),
                "usage_conflicts": stats.get("usage_conflicts", 0),
                "min_finished_at_utc": usage_rows[0]["finished_at_utc"] if usage_rows else None,
                "max_finished_at_utc": usage_rows[-1]["finished_at_utc"] if usage_rows else None,
                "notes": (
                    f"incremental_sync=1; since_row_id={since_row_id}; cutoff_epoch={cutoff_epoch}; "
                    f"inserted_usage={inserted_usage}; inserted_rate_events={inserted_rate}; "
                    f"inserted_usage_quota_events={inserted_quota}; "
                    f"log_files_scanned={log_scan_stats.get('log_files_scanned', 0)}; "
                    f"log_files_skipped={log_scan_stats.get('log_files_skipped', 0)}; "
                    "cutoff=previous complete minute"
                ),
            }
            insert_rows(conn, "import_runs", [import_run])
        reference_epoch = int(started.timestamp())
        analysis_rebuilt = False
        if analysis_needs_rebuild(conn, reference_epoch=reference_epoch):
            tables, context = analyze_database_fast(conn, reference_epoch=reference_epoch)
            replace_analysis_data(conn, tables)
            write_markdown_report(conn, report_path, context, {**stats, **import_run, "assistant_metric_rows": stats.get("assistant_metric_rows", 0)})
            with conn:
                mark_analysis_clean(conn, reference_epoch=reference_epoch)
            analysis_rebuilt = True
        total_usage = conn.execute("SELECT count(*) FROM usage_events").fetchone()[0]
        return {
            "ok": True,
            "cutoff_epoch": cutoff_epoch,
            "cutoff_local": datetime.fromtimestamp(cutoff_epoch).astimezone().isoformat(timespec="seconds"),
            "cutoff_inclusive_local": datetime.fromtimestamp(cutoff_epoch - 1).astimezone().isoformat(timespec="seconds"),
            "since_row_id": since_row_id,
            "batch_unique_generations": stats.get("unique_generations", 0),
            "inserted_usage_rows": inserted_usage,
            "inserted_rate_limit_rows": inserted_rate,
            "inserted_usage_quota_rows": inserted_quota,
            "episodes": len(episodes),
            "usage_quota_episodes": len(usage_quota_episodes),
            "total_usage_events": total_usage,
            "analysis_rebuilt": analysis_rebuilt,
            "analysis_engine": "sql-preaggregated-single-pass" if analysis_rebuilt else "skipped-clean",
            "log_scan": log_scan_stats,
        }
    finally:
        conn.close()


def make_handler(
    devin_db_path: Path,
    log_dir: Path,
    sqlite_path: Path,
    report_path: Path,
    web_root: Path,
    pg_sync_trigger=None,
):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "DevinTokenAnalytics/0.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            # Keep the terminal usable; uncomment while debugging if needed.
            return

        def do_GET(self) -> None:  # noqa: N802 - stdlib API
            path = unquote(urlparse(self.path).path)
            try:
                if path == "/api/server-info":
                    server_host, server_port = self.server.server_address[:2]
                    _json_response(
                        self,
                        {
                            "ok": True,
                            "service": WEBUI_SERVICE_NAME,
                            "pid": os.getpid(),
                            "host": server_host,
                            "port": server_port,
                        },
                    )
                    return
                if path == "/api/dashboard":
                    session_titles = read_session_titles(devin_db_path) if _is_loopback_client(self) else {}
                    conn = connect(sqlite_path)
                    try:
                        _json_response(self, _query_dashboard(conn, session_titles))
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
                if path == "/api/costs":
                    conn = connect(sqlite_path)
                    try:
                        _json_response(self, build_cost_analysis(conn))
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

        def do_POST(self) -> None:  # noqa: N802 - stdlib API
            path = unquote(urlparse(self.path).path)
            if path == "/api/refresh-pricing":
                if not _is_loopback_client(self):
                    _json_response(self, {"ok": False, "error": "pricing refresh is limited to loopback clients"}, 403)
                    return
                if self.headers.get(PRICING_REFRESH_HEADER) != PRICING_REFRESH_HEADER_VALUE:
                    _json_response(self, {"ok": False, "error": "missing pricing refresh confirmation header"}, 403)
                    return
                if not _pricing_refresh_lock.acquire(blocking=False):
                    _json_response(self, {"ok": False, "error": "pricing refresh is already running"}, 409)
                    return
                try:
                    try:
                        result = perform_pricing_refresh(sqlite_path)
                    except PricingSnapshotError as exc:
                        _json_response(self, {"ok": False, "error": str(exc)}, 502)
                    except (OSError, ValueError) as exc:
                        _json_response(self, {"ok": False, "error": str(exc)}, 500)
                    else:
                        _json_response(self, result)
                finally:
                    _pricing_refresh_lock.release()
                return
            if path == "/api/portable-bundle":
                if not _is_loopback_client(self):
                    _json_response(self, {"ok": False, "error": "portable bundle generation is limited to loopback clients"}, 403)
                    return
                if self.headers.get(PORTABLE_BUNDLE_HEADER) != PORTABLE_BUNDLE_HEADER_VALUE:
                    _json_response(self, {"ok": False, "error": "missing portable bundle confirmation header"}, 403)
                    return
                try:
                    payload = _read_json_body(self)
                except ValueError as exc:
                    _json_response(self, {"ok": False, "error": str(exc)}, 400)
                    return
                passphrase = payload.get("credential_passphrase", "")
                include_credentials = payload.get("include_credentials", True)
                overwrite = payload.get("overwrite", False)
                output_dir = payload.get("output_dir", "")
                if not isinstance(passphrase, str):
                    _json_response(self, {"ok": False, "error": "credential_passphrase must be a string"}, 400)
                    return
                if not isinstance(include_credentials, bool) or not isinstance(overwrite, bool):
                    _json_response(self, {"ok": False, "error": "include_credentials and overwrite must be booleans"}, 400)
                    return
                if not isinstance(output_dir, str):
                    _json_response(self, {"ok": False, "error": "output_dir must be a string"}, 400)
                    return
                try:
                    result = create_portable_bundle(
                        output_dir=output_dir,
                        credential_passphrase=passphrase,
                        include_credentials=include_credentials,
                        overwrite=overwrite,
                    )
                except PortableBundleError as exc:
                    _json_response(self, {"ok": False, "error": str(exc)}, 400)
                    return
                except OSError as exc:
                    _json_response(self, {"ok": False, "error": str(exc)}, 500)
                    return
                _json_response(self, result)
                return
            if path == "/api/verify-analysis":
                if not _is_loopback_client(self):
                    _json_response(self, {"ok": False, "error": "analysis verification is limited to loopback clients"}, 403)
                    return
                if self.headers.get(VERIFY_ANALYSIS_HEADER) != VERIFY_ANALYSIS_HEADER_VALUE:
                    _json_response(self, {"ok": False, "error": "missing analysis verification confirmation header"}, 403)
                    return
                conn = connect(sqlite_path)
                try:
                    _json_response(self, run_analysis_check(conn))
                except (OSError, sqlite3.Error, ValueError) as exc:
                    _json_response(self, {"ok": False, "error": str(exc)}, 500)
                finally:
                    conn.close()
                return
            if path == "/api/shutdown":
                if not _is_loopback_client(self):
                    _json_response(self, {"ok": False, "error": "shutdown is limited to loopback clients"}, 403)
                    return
                if self.headers.get(SHUTDOWN_HEADER) != SHUTDOWN_HEADER_VALUE:
                    _json_response(self, {"ok": False, "error": "missing shutdown confirmation header"}, 403)
                    return
                _json_response(self, {"ok": True, "message": "WebUI server is shutting down"})
                self._schedule_shutdown()
                return
            if path != "/api/sync":
                _json_response(self, {"error": "not found"}, 404)
                return
            try:
                result = perform_incremental_sync(devin_db_path, log_dir, sqlite_path, report_path)
                if pg_sync_trigger is not None:
                    pg_sync_trigger()
                    result["pgsql_sync"] = "scheduled"
                _json_response(self, result)
            except (OSError, sqlite3.Error, ValueError) as exc:
                _json_response(self, {"ok": False, "error": str(exc)}, 500)

        def _schedule_shutdown(self) -> None:
            def stop_server() -> None:
                time.sleep(0.15)
                self.server.shutdown()

            threading.Thread(target=stop_server, name="webui-shutdown", daemon=True).start()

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


def _refresh_analysis_after_pg_pull(sqlite_path: Path, report_path: Path, result: Mapping[str, Any]) -> None:
    pulled = ((result.get("pull") or {}).get("pulled") or {})
    if not any(int(count or 0) > 0 for count in pulled.values()):
        return
    conn = connect(sqlite_path)
    try:
        reference_epoch = int(time.time())
        if not analysis_needs_rebuild(conn, reference_epoch=reference_epoch):
            return
        tables, context = analyze_database_fast(conn, reference_epoch=reference_epoch)
        replace_analysis_data(conn, tables)
        latest_import = conn.execute("SELECT * FROM import_runs ORDER BY id DESC LIMIT 1").fetchone()
        stats = dict(latest_import) if latest_import else {}
        stats.setdefault("assistant_metric_rows", stats.get("usage_rows_seen", 0))
        stats.setdefault("usage_conflicts", 0)
        stats.setdefault("formula_mismatches", 0)
        stats.setdefault("source_db_size", 0)
        write_markdown_report(conn, report_path, context, stats)
        with conn:
            mark_analysis_clean(conn, reference_epoch=reference_epoch)
    finally:
        conn.close()


def serve(
    devin_db_path: Path,
    log_dir: Path,
    sqlite_path: Path,
    report_path: Path,
    web_root: Path,
    host: str,
    port: int,
    pg_config=None,
) -> None:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not web_root.exists():
        raise FileNotFoundError(f"Web root not found: {web_root}")
    try:
        pricing_activation = activate_stored_pricing_snapshot(sqlite_path)
    except PricingSnapshotError as exc:
        _safe_print(f"Invalid local pricing override ignored: {exc}")
    else:
        if pricing_activation and pricing_activation["active"] == "runtime-override":
            _safe_print(
                "Using refreshed pricing snapshot "
                f"{pricing_activation['generated_on']} ({pricing_activation['model_count']} models)."
            )
    sync_worker = (
        start_pg_sync_worker(
            sqlite_path,
            pg_config,
            logger=_safe_print,
            after_sync=lambda result: _refresh_analysis_after_pg_pull(sqlite_path, report_path, result),
        )
        if pg_config is not None
        else None
    )
    handler = make_handler(
        devin_db_path,
        log_dir,
        sqlite_path,
        report_path,
        web_root,
        pg_sync_trigger=sync_worker.wake if sync_worker is not None else None,
    )
    server = WebUIHTTPServer((host, port), handler)
    url_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    _safe_print(f"WebUI listening on http://{url_host}:{server.server_port}/")
    if sync_worker:
        _safe_print(f"PostgreSQL sync worker enabled (interval {pg_config.interval_seconds}s).")
    _safe_print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    finally:
        if sync_worker:
            sync_worker.stop()
        server.server_close()
        _remove_owned_service_metadata(sqlite_path)

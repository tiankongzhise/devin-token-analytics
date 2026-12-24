"""Command line interface for Devin token analytics."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys

from .analyze_fast import analyze_database_fast
from .config import resolve_pg_sync_config
from .db import (
    connect,
    mark_analysis_clean,
    replace_analysis_data,
    replace_import_data,
    rows as db_rows,
    set_sync_meta,
    upsert_dimension_rows,
)
from .identity import annotate_fact_rows, build_identity_context, dimension_rows
from .pgsql_sync import get_sync_status, sync_once
from .extract import (
    DEFAULT_DB_PATH,
    DEFAULT_LOG_DIR,
    attribute_episode_sessions,
    build_rate_limit_episodes,
    build_usage_quota_episodes,
    extract_limit_events,
    extract_usage_events,
)
from .report import write_markdown_report
from .timeutil import UTC, iso_utc
from .webserver import serve

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _frozen_base() -> Path | None:
    """Return the portable base directory when running as a PyInstaller binary."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def _default_output_root() -> Path:
    frozen = _frozen_base()
    if frozen is not None:
        return frozen
    return PROJECT_ROOT


def _default_web_root() -> Path:
    if getattr(sys, "frozen", False):
        bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        return bundle / "web"
    return PROJECT_ROOT / "web"


_OUTPUT_ROOT = _default_output_root()
DEFAULT_SQLITE_PATH = _OUTPUT_ROOT / "data" / "devin_tokens.sqlite"
DEFAULT_REPORT_PATH = _OUTPUT_ROOT / "reports" / "devin_token_report.md"
DEFAULT_WEB_ROOT = _default_web_root()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="devin-tokens",
        description="Import and analyze local Devin token usage without exporting conversation content.",
    )
    parser.add_argument(
        "command",
        choices=["import", "analyze", "report", "all", "serve", "sync"],
        help="import raw metrics, rebuild analysis tables, write the Markdown report, synchronize PostgreSQL, or run everything",
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH, help="Devin sessions.db path")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR, help="Devin cli/logs directory")
    parser.add_argument("--sqlite-path", type=Path, default=DEFAULT_SQLITE_PATH, help="project SQLite output path")
    parser.add_argument("--report-path", type=Path, default=DEFAULT_REPORT_PATH, help="Markdown report output path")
    parser.add_argument("--web-root", type=Path, default=DEFAULT_WEB_ROOT, help="WebUI static asset directory")
    parser.add_argument("--host", default="127.0.0.1", help="WebUI bind host; keep localhost unless you understand the exposure")
    parser.add_argument("--port", type=int, default=8765, help="WebUI port")
    parser.add_argument("--device-id", default=None, help="stable device id override for multi-device sync")
    parser.add_argument("--device-label", default=None, help="human display label for this device")
    parser.add_argument("--pg-dsn", default=None, help="PostgreSQL DSN; prefer DEVIN_TOKENS_PG_DSN or user config to avoid process-list exposure")
    parser.add_argument(
        "--pg-password-credential",
        default=None,
        help="Windows Credential Manager target holding the PostgreSQL username/password; keeps secrets out of config files and command lines",
    )
    parser.add_argument("--pg-schema", default=None, help="PostgreSQL schema for replicated analytics tables (default: devin_tokens)")
    parser.add_argument("--no-pg-sync", action="store_true", help="disable PostgreSQL sync even if a DSN is configured")
    parser.add_argument("--full-pg-sync", action="store_true", help="run a full key reconciliation during `sync` or after `all`")
    parser.add_argument(
        "--pg-manage-schema",
        action="store_true",
        help="allow PostgreSQL DDL/schema migration for this run; use only with the project migration/admin DSN",
    )
    return parser


def _cluster_episodes(
    conn,
    local_device_id: str,
    local_rate_rows: list[dict],
    local_usage_quota_rows: list[dict],
    local_usage_rows: list[dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Rebuild episodes from replicated rows plus the new local batch."""
    remote_rate_rows = db_rows(
        conn,
        "SELECT * FROM rate_limit_events WHERE device_id != ? ORDER BY timestamp_epoch",
        (local_device_id,),
    )
    remote_quota_rows = db_rows(
        conn,
        "SELECT * FROM usage_quota_events WHERE device_id != ? ORDER BY timestamp_epoch",
        (local_device_id,),
    )
    remote_usage_rows = db_rows(
        conn,
        "SELECT session_id, device_id, account_key, generation_model, finished_at_epoch, total_time_ms"
        " FROM usage_events WHERE device_id != ?",
        (local_device_id,),
    )
    episodes = build_rate_limit_episodes([*remote_rate_rows, *local_rate_rows])
    episodes = attribute_episode_sessions(episodes, [*remote_usage_rows, *(local_usage_rows or [])])
    return (
        episodes,
        build_usage_quota_episodes([*remote_quota_rows, *local_usage_quota_rows]),
    )


def command_import(args: argparse.Namespace) -> dict:
    imported_at = datetime.now(UTC)
    identity = build_identity_context(
        args.db_path,
        device_id_override=getattr(args, "device_id", None),
        device_label_override=getattr(args, "device_label", None),
    )
    usage_rows, stats = extract_usage_events(args.db_path, imported_at=imported_at)
    rate_rows, usage_quota_rows = extract_limit_events(args.log_dir)
    usage_rows, usage_account_stats = annotate_fact_rows(usage_rows, identity, "usage", "request_id")
    rate_rows, rate_account_stats = annotate_fact_rows(rate_rows, identity, "rate-limit", "event_key")
    usage_quota_rows, quota_account_stats = annotate_fact_rows(usage_quota_rows, identity, "usage-quota", "event_key")

    used_accounts = {
        row["account_key"]
        for row in [*usage_rows, *rate_rows, *usage_quota_rows]
        if row.get("account_key")
    }
    device_row, account_rows = dimension_rows(identity, used_accounts, now=imported_at)
    stats["account_session_annotated_rows"] = usage_account_stats["session_annotated_rows"]
    stats["account_active_fallback_rows"] = usage_account_stats["active_fallback_rows"]
    stats["account_unknown_rows"] = usage_account_stats["unknown_account_rows"]
    stats["device_id"] = identity.device.device_id
    stats["accounts_seen"] = len(used_accounts)

    import_run = {
        "imported_at_utc": iso_utc(imported_at),
        "device_id": identity.device.device_id,
        "source_db_path": str(args.db_path),
        "source_db_size": stats.get("source_db_size"),
        "source_db_mtime_epoch": stats.get("source_db_mtime_epoch"),
        "log_dir": str(args.log_dir),
        "usage_rows_seen": stats.get("assistant_metric_rows", 0),
        "unique_generations": stats.get("unique_generations", 0),
        "duplicate_rows_removed": stats.get("duplicate_rows_removed", 0),
        "rate_limit_rows": len(rate_rows),
        "usage_quota_rows": len(usage_quota_rows),
        "usage_conflicts": stats.get("usage_conflicts", 0),
        "min_finished_at_utc": usage_rows[0]["finished_at_utc"] if usage_rows else None,
        "max_finished_at_utc": usage_rows[-1]["finished_at_utc"] if usage_rows else None,
        "notes": (
            f"rows_scanned={stats.get('rows_scanned')}; unparsed_rows={stats.get('unparsed_rows')}; "
            f"account_usage_session_annotated={usage_account_stats['session_annotated_rows']}; "
            f"account_usage_active_fallback={usage_account_stats['active_fallback_rows']}; "
            f"account_rate_fallback={rate_account_stats['active_fallback_rows']}; "
            f"account_quota_fallback={quota_account_stats['active_fallback_rows']}; "
            "privacy=no prompts, message bodies, tool payloads, session titles, emails, or secrets persisted"
        ),
    }
    conn = connect(args.sqlite_path)
    try:
        episode_rows, usage_quota_episode_rows = _cluster_episodes(
            conn,
            identity.device.device_id,
            rate_rows,
            usage_quota_rows,
            local_usage_rows=usage_rows,
        )
        replace_import_data(
            conn,
            usage_rows,
            rate_rows,
            episode_rows,
            import_run,
            usage_quota_rows,
            usage_quota_episode_rows,
            local_device_id=identity.device.device_id,
        )
        with conn:
            upsert_dimension_rows(conn, device_row, account_rows, enqueue=True)
            set_sync_meta(conn, "local_device_id", identity.device.device_id)
            set_sync_meta(conn, "local_device_label", identity.device.device_label)
    finally:
        conn.close()
    return {
        **stats,
        "rate_limit_rows": len(rate_rows),
        "usage_quota_rows": len(usage_quota_rows),
        "episodes": len(episode_rows),
        "usage_quota_episodes": len(usage_quota_episode_rows),
    }


def command_analyze(args: argparse.Namespace) -> dict:
    conn = connect(args.sqlite_path)
    try:
        tables, context = analyze_database_fast(conn)
        replace_analysis_data(conn, tables)
    finally:
        conn.close()
    return {"tables": {name: len(rows) for name, rows in tables.items()}, "context": context}


def command_report(args: argparse.Namespace, context: dict | None = None, import_stats: dict | None = None) -> Path:
    conn = connect(args.sqlite_path)
    try:
        if context is None:
            tables, context = analyze_database_fast(conn)
            replace_analysis_data(conn, tables)
        latest_import = conn.execute(
            "SELECT * FROM import_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        stats = dict(latest_import) if latest_import else {}
        stats.setdefault("assistant_metric_rows", stats.get("usage_rows_seen", 0))
        stats.setdefault("usage_conflicts", 0)
        stats.setdefault("formula_mismatches", 0)
        stats.setdefault("source_db_size", 0)
        if import_stats:
            stats.update(import_stats)
        path = write_markdown_report(conn, args.report_path, context, stats)
        with conn:
            mark_analysis_clean(conn)
        return path
    finally:
        conn.close()


def command_sync(args: argparse.Namespace, full: bool = False) -> dict:
    pg_config = resolve_pg_sync_config(
        cli_dsn=getattr(args, "pg_dsn", None),
        cli_schema=getattr(args, "pg_schema", None),
        cli_disabled=getattr(args, "no_pg_sync", False),
        cli_manage_schema=getattr(args, "pg_manage_schema", False),
        cli_password_credential=getattr(args, "pg_password_credential", None),
    )
    conn = connect(args.sqlite_path)
    try:
        result = sync_once(conn, pg_config, full=full)
        result["status"] = get_sync_status(conn)
    finally:
        conn.close()
    return result


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    args = build_parser().parse_args(argv)

    if args.command in {"import", "all"} and not args.db_path.exists():
        print(f"error: Devin sessions database not found: {args.db_path}", file=sys.stderr)
        return 2

    if args.command == "serve":
        if not args.sqlite_path.exists():
            print(f"error: SQLite database not found: {args.sqlite_path}; run `uv run devin-tokens all` first", file=sys.stderr)
            return 2
        pg_config = resolve_pg_sync_config(
            args.pg_dsn,
            args.pg_schema,
            args.no_pg_sync,
            cli_manage_schema=args.pg_manage_schema,
            cli_password_credential=getattr(args, "pg_password_credential", None),
        )
        serve(args.db_path, args.log_dir, args.sqlite_path, args.report_path, args.web_root, args.host, args.port, pg_config=pg_config)
        return 0

    if args.command == "sync":
        if not args.sqlite_path.exists():
            print(f"error: SQLite database not found: {args.sqlite_path}; run `uv run devin-tokens all` first", file=sys.stderr)
            return 2
        result = command_sync(args, full=args.full_pg_sync)
        if result.get("ok"):
            pushed = sum((result.get("push") or {}).values())
            pulled = sum(((result.get("pull") or {}).get("pulled") or {}).values())
            print(f"pgsql sync ok: pushed={pushed} pulled/upserted={pulled} pending={result['status']['pending_rows']}")
            return 0
        print(f"pgsql sync not completed: {result.get('error') or result.get('skipped')}", file=sys.stderr)
        return 2 if result.get("configured") and result.get("enabled") else 0

    import_stats = None
    context = None
    if args.command in {"import", "all"}:
        import_stats = command_import(args)
        print(
            "import ok: generations={unique_generations} duplicate_rows={duplicate_rows_removed} "
            "rate_limit_rows={rate_limit_rows} episodes={episodes} usage_quota_rows={usage_quota_rows}".format(**import_stats)
        )

    # In bidirectional mode, flush/pull immutable facts before analysis so the
    # immediately generated report/WebUI include other devices as soon as they
    # are visible in PostgreSQL. Failure never blocks the local pipeline.
    if args.command == "all":
        sync_result = command_sync(args, full=args.full_pg_sync)
        if sync_result.get("ok"):
            pushed = sum((sync_result.get("push") or {}).values())
            pulled = sum(((sync_result.get("pull") or {}).get("pulled") or {}).values())
            print(f"pgsql sync ok: pushed={pushed} pulled/upserted={pulled} pending={sync_result['status']['pending_rows']}")
        else:
            print(f"pgsql sync deferred: {sync_result.get('error') or sync_result.get('skipped')}")

    if args.command in {"analyze", "all"}:
        analysis_stats = command_analyze(args)
        context = analysis_stats["context"]
        table_count = sum(analysis_stats["tables"].values())
        print(f"analyze ok: analysis rows={table_count}")

    if args.command in {"report", "all"}:
        path = command_report(args, context=context, import_stats=import_stats)
        print(f"report ok: {path}")

    print(f"sqlite: {args.sqlite_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

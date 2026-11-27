"""Command line interface for Devin token analytics."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys

from .analyze import analyze_database
from .db import connect, replace_analysis_data, replace_import_data
from .extract import (
    DEFAULT_DB_PATH,
    DEFAULT_LOG_DIR,
    build_rate_limit_episodes,
    extract_rate_limit_events,
    extract_usage_events,
)
from .report import write_markdown_report
from .timeutil import UTC, iso_utc
from .webserver import serve

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SQLITE_PATH = PROJECT_ROOT / "data" / "devin_tokens.sqlite"
DEFAULT_REPORT_PATH = PROJECT_ROOT / "reports" / "devin_token_report.md"
DEFAULT_WEB_ROOT = PROJECT_ROOT / "web"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="devin-tokens",
        description="Import and analyze local Devin token usage without exporting conversation content.",
    )
    parser.add_argument(
        "command",
        choices=["import", "analyze", "report", "all", "serve"],
        help="import raw metrics, rebuild analysis tables, write the Markdown report, or run everything",
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH, help="Devin sessions.db path")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR, help="Devin cli/logs directory")
    parser.add_argument("--sqlite-path", type=Path, default=DEFAULT_SQLITE_PATH, help="project SQLite output path")
    parser.add_argument("--report-path", type=Path, default=DEFAULT_REPORT_PATH, help="Markdown report output path")
    parser.add_argument("--web-root", type=Path, default=DEFAULT_WEB_ROOT, help="WebUI static asset directory")
    parser.add_argument("--host", default="127.0.0.1", help="WebUI bind host; keep localhost unless you understand the exposure")
    parser.add_argument("--port", type=int, default=8765, help="WebUI port")
    return parser


def command_import(args: argparse.Namespace) -> dict:
    imported_at = datetime.now(UTC)
    usage_rows, stats = extract_usage_events(args.db_path, imported_at=imported_at)
    rate_rows = extract_rate_limit_events(args.log_dir)
    episode_rows = build_rate_limit_episodes(rate_rows)
    import_run = {
        "imported_at_utc": iso_utc(imported_at),
        "source_db_path": str(args.db_path),
        "source_db_size": stats.get("source_db_size"),
        "source_db_mtime_epoch": stats.get("source_db_mtime_epoch"),
        "log_dir": str(args.log_dir),
        "usage_rows_seen": stats.get("assistant_metric_rows", 0),
        "unique_generations": stats.get("unique_generations", 0),
        "duplicate_rows_removed": stats.get("duplicate_rows_removed", 0),
        "rate_limit_rows": len(rate_rows),
        "usage_conflicts": stats.get("usage_conflicts", 0),
        "min_finished_at_utc": usage_rows[0]["finished_at_utc"] if usage_rows else None,
        "max_finished_at_utc": usage_rows[-1]["finished_at_utc"] if usage_rows else None,
        "notes": (
            f"rows_scanned={stats.get('rows_scanned')}; unparsed_rows={stats.get('unparsed_rows')}; "
            "privacy=no prompts, message bodies, tool payloads, or session titles exported"
        ),
    }
    conn = connect(args.sqlite_path)
    try:
        replace_import_data(conn, usage_rows, rate_rows, episode_rows, import_run)
    finally:
        conn.close()
    return {**stats, "rate_limit_rows": len(rate_rows), "episodes": len(episode_rows)}


def command_analyze(args: argparse.Namespace) -> dict:
    conn = connect(args.sqlite_path)
    try:
        tables, context = analyze_database(conn)
        replace_analysis_data(conn, tables)
    finally:
        conn.close()
    return {"tables": {name: len(rows) for name, rows in tables.items()}, "context": context}


def command_report(args: argparse.Namespace, context: dict | None = None, import_stats: dict | None = None) -> Path:
    conn = connect(args.sqlite_path)
    try:
        if context is None:
            tables, context = analyze_database(conn)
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
        return write_markdown_report(conn, args.report_path, context, stats)
    finally:
        conn.close()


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
        serve(args.db_path, args.log_dir, args.sqlite_path, args.report_path, args.web_root, args.host, args.port)
        return 0

    import_stats = None
    context = None
    if args.command in {"import", "all"}:
        import_stats = command_import(args)
        print(
            "import ok: generations={unique_generations} duplicate_rows={duplicate_rows_removed} "
            "rate_limit_rows={rate_limit_rows} episodes={episodes}".format(**import_stats)
        )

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

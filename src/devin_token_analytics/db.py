"""SQLite storage layer for token usage events and derived analysis tables."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable, Mapping, Any

SCHEMA_VERSION = 4

USAGE_EVENT_SCHEMA = [
    ("request_id", "TEXT PRIMARY KEY"),
    ("message_id", "TEXT NOT NULL"),
    ("session_id", "TEXT NOT NULL"),
    ("project_name", "TEXT NOT NULL"),
    ("working_directory", "TEXT NOT NULL"),
    ("session_model", "TEXT"),
    ("generation_model", "TEXT"),
    ("finish_reason", "TEXT"),
    ("started_at_utc", "TEXT"),
    ("finished_at_utc", "TEXT"),
    ("finished_at_local", "TEXT"),
    ("finished_at_epoch", "INTEGER NOT NULL"),
    ("event_date_local", "TEXT"),
    ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("input_reported", "INTEGER NOT NULL DEFAULT 0"),
    ("output_reported", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_reported", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_reported", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_reported", "INTEGER NOT NULL DEFAULT 0"),
    ("ttft_ms", "REAL"),
    ("total_time_ms", "REAL"),
    ("tpot_ms", "REAL"),
    ("reported_tokens_per_sec", "REAL"),
    ("effective_output_tps", "REAL"),
    ("context_tokens_per_sec", "REAL"),
    ("cache_read_share", "REAL"),
    ("cache_creation_share", "REAL"),
    ("rows_seen", "INTEGER NOT NULL DEFAULT 1"),
    ("first_row_id", "INTEGER"),
    ("first_node_id", "INTEGER"),
    ("usage_conflict", "INTEGER NOT NULL DEFAULT 0"),
    ("imported_at_utc", "TEXT"),
]

RATE_LIMIT_EVENT_SCHEMA = [
    ("event_key", "TEXT PRIMARY KEY"),
    ("timestamp_utc", "TEXT NOT NULL"),
    ("timestamp_epoch", "INTEGER NOT NULL"),
    ("timestamp_local", "TEXT NOT NULL"),
    ("level", "TEXT"),
    ("event_type", "TEXT"),
    ("session_id", "TEXT"),
    ("reset_at_utc", "TEXT"),
    ("reset_at_epoch", "INTEGER"),
    ("reset_at_local", "TEXT"),
    ("message", "TEXT NOT NULL"),
    ("source_file", "TEXT NOT NULL"),
    ("line_number", "INTEGER NOT NULL"),
]

RATE_LIMIT_EPISODE_SCHEMA = [
    ("episode_id", "TEXT PRIMARY KEY"),
    ("first_seen_utc", "TEXT NOT NULL"),
    ("first_seen_epoch", "INTEGER NOT NULL"),
    ("first_seen_local", "TEXT NOT NULL"),
    ("last_seen_utc", "TEXT NOT NULL"),
    ("last_seen_epoch", "INTEGER NOT NULL"),
    ("last_seen_local", "TEXT NOT NULL"),
    ("reset_at_utc", "TEXT"),
    ("reset_at_epoch", "INTEGER"),
    ("reset_at_local", "TEXT"),
    ("event_count", "INTEGER NOT NULL"),
    ("session_ids", "TEXT"),
    ("source_files", "TEXT"),
    ("message", "TEXT NOT NULL"),
]

RATE_LIMIT_RECOVERY_SCHEMA = [
    ("pair_model_key", "TEXT PRIMARY KEY"),
    ("pair_key", "TEXT NOT NULL"),
    ("model_scope", "TEXT NOT NULL"),
    ("first_episode_id", "TEXT NOT NULL"),
    ("second_episode_id", "TEXT NOT NULL"),
    ("first_hit_utc", "TEXT NOT NULL"),
    ("first_hit_epoch", "INTEGER NOT NULL"),
    ("first_hit_local", "TEXT NOT NULL"),
    ("first_reset_utc", "TEXT"),
    ("first_reset_epoch", "INTEGER"),
    ("first_reset_local", "TEXT"),
    ("second_hit_utc", "TEXT NOT NULL"),
    ("second_hit_epoch", "INTEGER NOT NULL"),
    ("second_hit_local", "TEXT NOT NULL"),
    ("hit_to_hit_minutes", "REAL"),
    ("reset_to_second_hit_minutes", "REAL"),
    ("window_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("window_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("window_cache_creation_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("hit_window_cache_creation_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("estimated_recovery_input_tokens_per_hour", "REAL"),
    ("estimated_recovery_output_tokens_per_hour", "REAL"),
    ("estimated_recovery_cache_read_tokens_per_hour", "REAL"),
    ("estimated_recovery_cache_creation_tokens_per_hour", "REAL"),
    ("estimated_recovery_context_input_tokens_per_hour", "REAL"),
    ("estimated_recovery_total_tokens_per_hour", "REAL"),
    ("smoothed_recovery_total_tokens_per_hour", "REAL"),
    ("smoothed_recovery_output_tokens_per_hour", "REAL"),
    ("smoothing_pair_count", "INTEGER NOT NULL DEFAULT 0"),
    ("smoothing_hours", "REAL"),
    ("smoothing_method", "TEXT"),
]

RATE_LIMIT_WINDOW_SCHEMA = [
    ("episode_id", "TEXT PRIMARY KEY"),
    ("hit_utc", "TEXT NOT NULL"),
    ("hit_epoch", "INTEGER NOT NULL"),
    ("hit_local", "TEXT NOT NULL"),
    ("rolling24_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("rolling24_total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_day_total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("reset_minute_of_hour", "INTEGER"),
]

IMPORT_RUN_SCHEMA = [
    ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
    ("imported_at_utc", "TEXT NOT NULL"),
    ("source_db_path", "TEXT NOT NULL"),
    ("source_db_size", "INTEGER"),
    ("source_db_mtime_epoch", "INTEGER"),
    ("log_dir", "TEXT"),
    ("usage_rows_seen", "INTEGER NOT NULL"),
    ("unique_generations", "INTEGER NOT NULL"),
    ("duplicate_rows_removed", "INTEGER NOT NULL"),
    ("rate_limit_rows", "INTEGER NOT NULL"),
    ("usage_conflicts", "INTEGER NOT NULL"),
    ("min_finished_at_utc", "TEXT"),
    ("max_finished_at_utc", "TEXT"),
    ("notes", "TEXT"),
]

METRIC_SCHEMA = [
    ("generations", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "INTEGER NOT NULL DEFAULT 0"),
    ("input_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("output_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
    ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_share", "REAL"),
    ("cache_creation_share", "REAL"),
    ("uncached_input_share", "REAL"),
    ("output_share", "REAL"),
    ("generation_seconds", "REAL"),
    ("wall_span_seconds", "REAL"),
    ("avg_output_tps", "REAL"),
    ("median_output_tps", "REAL"),
    ("p95_output_tps", "REAL"),
    ("avg_total_time_ms", "REAL"),
    ("p50_total_time_ms", "REAL"),
    ("p95_total_time_ms", "REAL"),
    ("avg_ttft_ms", "REAL"),
    ("first_finished_at_local", "TEXT"),
    ("last_finished_at_local", "TEXT"),
]

SUMMARY_SCOPE_SCHEMA = [
    ("scope", "TEXT PRIMARY KEY"),
    ("label", "TEXT NOT NULL"),
    ("model_filter", "TEXT"),
    ("start_epoch", "INTEGER"),
    ("end_epoch", "INTEGER"),
    ("start_local", "TEXT"),
    ("end_local", "TEXT"),
] + METRIC_SCHEMA

SUMMARY_PROJECT_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("project_name", "TEXT NOT NULL"),
    ("working_directory", "TEXT NOT NULL"),
    ("peak_minute_local", "TEXT"),
    ("peak_minute_total_tps", "REAL"),
    ("peak_minute_output_tps", "REAL"),
] + METRIC_SCHEMA

SUMMARY_MODEL_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("generation_model", "TEXT NOT NULL"),
] + METRIC_SCHEMA

SUMMARY_SESSION_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("session_id", "TEXT NOT NULL"),
    ("project_name", "TEXT NOT NULL"),
    ("working_directory", "TEXT NOT NULL"),
    ("models", "TEXT"),
] + METRIC_SCHEMA

PERIOD_USAGE_SCHEMA = [
    ("period_key", "TEXT PRIMARY KEY"),
    ("period_start_local", "TEXT NOT NULL"),
    ("period_end_local", "TEXT NOT NULL"),
    ("period_start_epoch", "INTEGER NOT NULL"),
    ("period_end_epoch", "INTEGER NOT NULL"),
    ("is_partial", "INTEGER NOT NULL DEFAULT 0"),
] + METRIC_SCHEMA

HOURLY_USAGE_SCHEMA = [
    ("hour_key", "TEXT PRIMARY KEY"),
    ("bucket_epoch", "INTEGER NOT NULL"),
    ("bucket_local", "TEXT NOT NULL"),
] + METRIC_SCHEMA

MINUTE_USAGE_SCHEMA = [
    ("minute_key", "TEXT PRIMARY KEY"),
    ("bucket_epoch", "INTEGER NOT NULL"),
    ("bucket_local", "TEXT NOT NULL"),
    ("input_tokens_per_sec", "REAL"),
    ("output_tokens_per_sec", "REAL"),
    ("cache_read_tokens_per_sec", "REAL"),
    ("cache_creation_tokens_per_sec", "REAL"),
    ("context_tokens_per_sec", "REAL"),
    ("total_tokens_per_sec", "REAL"),
] + METRIC_SCHEMA

PROJECT_MINUTE_USAGE_SCHEMA = [
    ("minute_key", "TEXT NOT NULL"),
    ("project_name", "TEXT NOT NULL"),
    ("bucket_epoch", "INTEGER NOT NULL"),
    ("bucket_local", "TEXT NOT NULL"),
    ("input_tokens_per_sec", "REAL"),
    ("output_tokens_per_sec", "REAL"),
    ("cache_read_tokens_per_sec", "REAL"),
    ("cache_creation_tokens_per_sec", "REAL"),
    ("context_tokens_per_sec", "REAL"),
    ("total_tokens_per_sec", "REAL"),
] + METRIC_SCHEMA

PERIOD_COMPARISON_SCHEMA = [
    ("period_type", "TEXT NOT NULL"),
    ("period_key", "TEXT NOT NULL"),
    ("period_start_local", "TEXT NOT NULL"),
    ("period_end_local", "TEXT NOT NULL"),
    ("generations", "INTEGER NOT NULL DEFAULT 0"),
    ("total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("is_partial", "INTEGER NOT NULL DEFAULT 0"),
    ("prev_period_key", "TEXT"),
    ("prev_total_tokens", "INTEGER"),
    ("prev_change_pct", "REAL"),
    ("week_ago_period_key", "TEXT"),
    ("week_ago_total_tokens", "INTEGER"),
    ("week_ago_change_pct", "REAL"),
    ("year_ago_period_key", "TEXT"),
    ("year_ago_total_tokens", "INTEGER"),
    ("year_ago_change_pct", "REAL"),
]

TABLE_SCHEMAS = {
    "usage_events": USAGE_EVENT_SCHEMA,
    "rate_limit_events": RATE_LIMIT_EVENT_SCHEMA,
    "rate_limit_episodes": RATE_LIMIT_EPISODE_SCHEMA,
    "rate_limit_recovery": RATE_LIMIT_RECOVERY_SCHEMA,
    "rate_limit_windows": RATE_LIMIT_WINDOW_SCHEMA,
    "import_runs": IMPORT_RUN_SCHEMA,
    "summary_scopes": SUMMARY_SCOPE_SCHEMA,
    "summary_project": SUMMARY_PROJECT_SCHEMA,
    "summary_model": SUMMARY_MODEL_SCHEMA,
    "summary_session": SUMMARY_SESSION_SCHEMA,
    "usage_daily": PERIOD_USAGE_SCHEMA,
    "usage_weekly": PERIOD_USAGE_SCHEMA,
    "usage_monthly": PERIOD_USAGE_SCHEMA,
    "usage_hourly": HOURLY_USAGE_SCHEMA,
    "usage_minute": MINUTE_USAGE_SCHEMA,
    "usage_project_minute": PROJECT_MINUTE_USAGE_SCHEMA,
    "period_comparisons": PERIOD_COMPARISON_SCHEMA,
}

CORE_TABLES = ["usage_events", "rate_limit_events", "rate_limit_episodes"]
ANALYSIS_TABLES = [
    "summary_scopes",
    "summary_project",
    "summary_model",
    "summary_session",
    "usage_daily",
    "usage_weekly",
    "usage_monthly",
    "usage_hourly",
    "usage_minute",
    "usage_project_minute",
    "period_comparisons",
    "rate_limit_recovery",
    "rate_limit_windows",
]


def connect(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    initialize_schema(conn)
    return conn


def initialize_schema(conn: sqlite3.Connection) -> None:
    for table, schema in TABLE_SCHEMAS.items():
        cols = ", ".join(f'"{name}" {sql_type}' for name, sql_type in schema)
        conn.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({cols})')
        existing = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        for column_name, sql_type in schema:
            if column_name not in existing:
                # sqlite cannot add primary-key constraints retroactively, but all
                # schema evolution so far is additive nullable/defaulted data columns.
                if "PRIMARY KEY" not in sql_type:
                    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column_name}" {sql_type}')
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_finished ON usage_events(finished_at_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_project ON usage_events(project_name, finished_at_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_model ON usage_events(generation_model, finished_at_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_session ON usage_events(session_id, finished_at_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_date ON usage_events(event_date_local)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_limit_timestamp ON rate_limit_events(timestamp_epoch)")
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def insert_rows(conn: sqlite3.Connection, table: str, rows: Iterable[Mapping[str, Any]]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    schema = TABLE_SCHEMAS[table]
    columns = [name for name, _ in schema if name != "id"]
    names = ", ".join(f'"{c}"' for c in columns)
    placeholders = ", ".join("?" for _ in columns)
    sql = f'INSERT OR REPLACE INTO "{table}" ({names}) VALUES ({placeholders})'
    values = [tuple(row.get(c) for c in columns) for row in rows]
    conn.executemany(sql, values)
    return len(values)


def insert_or_ignore_rows(conn: sqlite3.Connection, table: str, rows: Iterable[Mapping[str, Any]]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    schema = TABLE_SCHEMAS[table]
    columns = [name for name, _ in schema if name != "id"]
    names = ", ".join(f'"{c}"' for c in columns)
    placeholders = ", ".join("?" for _ in columns)
    sql = f'INSERT OR IGNORE INTO "{table}" ({names}) VALUES ({placeholders})'
    values = [tuple(row.get(c) for c in columns) for row in rows]
    before = conn.total_changes
    conn.executemany(sql, values)
    return conn.total_changes - before


def replace_import_data(
    conn: sqlite3.Connection,
    usage_rows: list[Mapping[str, Any]],
    rate_limit_rows: list[Mapping[str, Any]],
    episode_rows: list[Mapping[str, Any]],
    import_run: Mapping[str, Any],
) -> None:
    with conn:
        for table in CORE_TABLES:
            conn.execute(f'DELETE FROM "{table}"')
        insert_rows(conn, "usage_events", usage_rows)
        insert_rows(conn, "rate_limit_events", rate_limit_rows)
        insert_rows(conn, "rate_limit_episodes", episode_rows)
        insert_rows(conn, "import_runs", [import_run])


def replace_analysis_data(conn: sqlite3.Connection, analysis_tables: Mapping[str, list[Mapping[str, Any]]]) -> None:
    with conn:
        for table in ANALYSIS_TABLES:
            conn.execute(f'DELETE FROM "{table}"')
        for table in ANALYSIS_TABLES:
            insert_rows(conn, table, analysis_tables.get(table, []))


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]

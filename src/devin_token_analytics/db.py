"""SQLite storage layer for token usage events and derived analysis tables."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable, Mapping, Any

from .identity import stable_event_key, resolve_device_identity
from .timeutil import UTC, epoch_to_local, iso_utc
from datetime import datetime

SCHEMA_VERSION = 6

USAGE_EVENT_SCHEMA = [
    ("event_key", "TEXT PRIMARY KEY"),
    ("device_id", "TEXT NOT NULL DEFAULT 'unknown-device'"),
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("account_attribution", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("request_id", "TEXT NOT NULL"),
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
    ("device_id", "TEXT NOT NULL DEFAULT 'unknown-device'"),
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("account_attribution", "TEXT NOT NULL DEFAULT 'unknown'"),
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
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("device_ids", "TEXT"),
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
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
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
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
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

USAGE_QUOTA_EVENT_SCHEMA = [
    ("event_key", "TEXT PRIMARY KEY"),
    ("device_id", "TEXT NOT NULL DEFAULT 'unknown-device'"),
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("account_attribution", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("timestamp_utc", "TEXT NOT NULL"),
    ("timestamp_epoch", "INTEGER NOT NULL"),
    ("timestamp_local", "TEXT NOT NULL"),
    ("level", "TEXT"),
    ("event_type", "TEXT"),
    ("quota_period", "TEXT NOT NULL"),
    ("session_id", "TEXT"),
    ("message", "TEXT NOT NULL"),
    ("source_file", "TEXT NOT NULL"),
    ("line_number", "INTEGER NOT NULL"),
]

USAGE_QUOTA_EPISODE_SCHEMA = [
    ("episode_id", "TEXT PRIMARY KEY"),
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("device_ids", "TEXT"),
    ("quota_period", "TEXT NOT NULL"),
    ("first_seen_utc", "TEXT NOT NULL"),
    ("first_seen_epoch", "INTEGER NOT NULL"),
    ("first_seen_local", "TEXT NOT NULL"),
    ("last_seen_utc", "TEXT NOT NULL"),
    ("last_seen_epoch", "INTEGER NOT NULL"),
    ("last_seen_local", "TEXT NOT NULL"),
    ("event_count", "INTEGER NOT NULL"),
    ("session_ids", "TEXT"),
    ("source_files", "TEXT"),
    ("message", "TEXT NOT NULL"),
]

USAGE_QUOTA_WINDOW_SCHEMA = [
    ("row_key", "TEXT PRIMARY KEY"),
    ("episode_id", "TEXT NOT NULL"),
    ("account_key", "TEXT NOT NULL DEFAULT 'unknown-account'"),
    ("quota_period", "TEXT NOT NULL"),
    ("hit_utc", "TEXT NOT NULL"),
    ("hit_epoch", "INTEGER NOT NULL"),
    ("hit_local", "TEXT NOT NULL"),
    ("window_type", "TEXT NOT NULL"),
    ("window_start_epoch", "INTEGER NOT NULL"),
    ("window_end_epoch", "INTEGER NOT NULL"),
    ("window_start_local", "TEXT NOT NULL"),
    ("window_end_local", "TEXT NOT NULL"),
    ("generations", "INTEGER NOT NULL DEFAULT 0"),
    ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("context_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("total_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("cache_creation_reported_generations", "INTEGER NOT NULL DEFAULT 0"),
]

IMPORT_RUN_SCHEMA = [
    ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"),
    ("imported_at_utc", "TEXT NOT NULL"),
    ("device_id", "TEXT NOT NULL DEFAULT 'unknown-device'"),
    ("source_db_path", "TEXT NOT NULL"),
    ("source_db_size", "INTEGER"),
    ("source_db_mtime_epoch", "INTEGER"),
    ("log_dir", "TEXT"),
    ("usage_rows_seen", "INTEGER NOT NULL"),
    ("unique_generations", "INTEGER NOT NULL"),
    ("duplicate_rows_removed", "INTEGER NOT NULL"),
    ("rate_limit_rows", "INTEGER NOT NULL"),
    ("usage_quota_rows", "INTEGER NOT NULL DEFAULT 0"),
    ("usage_conflicts", "INTEGER NOT NULL"),
    ("min_finished_at_utc", "TEXT"),
    ("max_finished_at_utc", "TEXT"),
    ("notes", "TEXT"),
]

METRIC_SCHEMA = [
    ("generations", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "INTEGER NOT NULL DEFAULT 0"),
    ("devices", "INTEGER NOT NULL DEFAULT 0"),
    ("accounts", "INTEGER NOT NULL DEFAULT 0"),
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
    ("device_id", "TEXT"),
    ("account_key", "TEXT"),
    ("project_name", "TEXT NOT NULL"),
    ("working_directory", "TEXT NOT NULL"),
    ("models", "TEXT"),
] + METRIC_SCHEMA

SUMMARY_DEVICE_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("device_id", "TEXT NOT NULL"),
    ("device_label", "TEXT NOT NULL"),
    ("hostname", "TEXT"),
] + METRIC_SCHEMA

SUMMARY_ACCOUNT_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("account_key", "TEXT NOT NULL"),
    ("account_label", "TEXT NOT NULL"),
    ("user_id", "TEXT"),
    ("org_id", "TEXT"),
] + METRIC_SCHEMA

SUMMARY_DEVICE_ACCOUNT_SCHEMA = [
    ("scope", "TEXT NOT NULL"),
    ("device_id", "TEXT NOT NULL"),
    ("device_label", "TEXT NOT NULL"),
    ("account_key", "TEXT NOT NULL"),
    ("account_label", "TEXT NOT NULL"),
] + METRIC_SCHEMA

DEVICE_SCHEMA = [
    ("device_id", "TEXT PRIMARY KEY"),
    ("device_label", "TEXT NOT NULL"),
    ("hostname", "TEXT"),
    ("first_seen_at_utc", "TEXT"),
    ("last_seen_at_utc", "TEXT"),
]

ACCOUNT_SCHEMA = [
    ("account_key", "TEXT PRIMARY KEY"),
    ("user_id", "TEXT"),
    ("team_account_id", "TEXT"),
    ("org_id", "TEXT"),
    ("account_label", "TEXT NOT NULL"),
    ("first_seen_at_utc", "TEXT"),
    ("last_seen_at_utc", "TEXT"),
]

SYNC_OUTBOX_SCHEMA = [
    ("outbox_key", "TEXT PRIMARY KEY"),
    ("table_name", "TEXT NOT NULL"),
    ("row_key", "TEXT NOT NULL"),
    ("operation", "TEXT NOT NULL DEFAULT 'upsert'"),
    ("enqueued_at_utc", "TEXT NOT NULL"),
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("last_error", "TEXT"),
]

SYNC_META_SCHEMA = [
    ("key", "TEXT PRIMARY KEY"),
    ("value", "TEXT"),
]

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
    "devices": DEVICE_SCHEMA,
    "accounts": ACCOUNT_SCHEMA,
    "sync_outbox": SYNC_OUTBOX_SCHEMA,
    "sync_meta": SYNC_META_SCHEMA,
    "usage_events": USAGE_EVENT_SCHEMA,
    "rate_limit_events": RATE_LIMIT_EVENT_SCHEMA,
    "rate_limit_episodes": RATE_LIMIT_EPISODE_SCHEMA,
    "rate_limit_recovery": RATE_LIMIT_RECOVERY_SCHEMA,
    "rate_limit_windows": RATE_LIMIT_WINDOW_SCHEMA,
    "usage_quota_events": USAGE_QUOTA_EVENT_SCHEMA,
    "usage_quota_episodes": USAGE_QUOTA_EPISODE_SCHEMA,
    "usage_quota_windows": USAGE_QUOTA_WINDOW_SCHEMA,
    "import_runs": IMPORT_RUN_SCHEMA,
    "summary_scopes": SUMMARY_SCOPE_SCHEMA,
    "summary_project": SUMMARY_PROJECT_SCHEMA,
    "summary_model": SUMMARY_MODEL_SCHEMA,
    "summary_session": SUMMARY_SESSION_SCHEMA,
    "summary_device": SUMMARY_DEVICE_SCHEMA,
    "summary_account": SUMMARY_ACCOUNT_SCHEMA,
    "summary_device_account": SUMMARY_DEVICE_ACCOUNT_SCHEMA,
    "usage_daily": PERIOD_USAGE_SCHEMA,
    "usage_weekly": PERIOD_USAGE_SCHEMA,
    "usage_monthly": PERIOD_USAGE_SCHEMA,
    "usage_hourly": HOURLY_USAGE_SCHEMA,
    "usage_minute": MINUTE_USAGE_SCHEMA,
    "usage_project_minute": PROJECT_MINUTE_USAGE_SCHEMA,
    "period_comparisons": PERIOD_COMPARISON_SCHEMA,
}

FACT_TABLES = ["usage_events", "rate_limit_events", "usage_quota_events"]
EPISODE_TABLES = ["rate_limit_episodes", "usage_quota_episodes"]
CORE_TABLES = FACT_TABLES + EPISODE_TABLES
SYNCABLE_TABLES = {
    "devices": "device_id",
    "accounts": "account_key",
    "usage_events": "event_key",
    "rate_limit_events": "event_key",
    "usage_quota_events": "event_key",
}
ANALYSIS_TABLES = [
    "summary_scopes",
    "summary_project",
    "summary_model",
    "summary_session",
    "summary_device",
    "summary_account",
    "summary_device_account",
    "usage_daily",
    "usage_weekly",
    "usage_monthly",
    "usage_hourly",
    "usage_minute",
    "usage_project_minute",
    "period_comparisons",
    "rate_limit_recovery",
    "rate_limit_windows",
    "usage_quota_windows",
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


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]


def _create_table(conn: sqlite3.Connection, table: str) -> None:
    schema = TABLE_SCHEMAS[table]
    cols = ", ".join(f'"{name}" {sql_type}' for name, sql_type in schema)
    conn.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({cols})')


def _migration_device_id() -> str:
    return resolve_device_identity().device_id


def _migrate_usage_events_table(conn: sqlite3.Connection, device_id: str) -> None:
    columns = _table_columns(conn, "usage_events")
    if not columns or "event_key" in columns:
        return

    conn.execute('ALTER TABLE "usage_events" RENAME TO "usage_events_legacy_v5"')
    _create_table(conn, "usage_events")
    new_columns = [name for name, _ in USAGE_EVENT_SCHEMA]
    placeholders = ", ".join("?" for _ in new_columns)
    names = ", ".join(f'"{name}"' for name in new_columns)
    insert_sql = f'INSERT OR REPLACE INTO "usage_events" ({names}) VALUES ({placeholders})'
    legacy_rows = [dict(row) for row in conn.execute('SELECT * FROM "usage_events_legacy_v5"')]
    values = []
    for old in legacy_rows:
        row_device = str(old.get("device_id") or device_id)
        request_id = str(old.get("request_id") or "")
        row = dict(old)
        row["event_key"] = stable_event_key("usage", row_device, request_id)
        row["device_id"] = row_device
        row["account_key"] = old.get("account_key") or "unknown-account"
        row["account_attribution"] = old.get("account_attribution") or "legacy-unknown"
        values.append(tuple(row.get(column) for column in new_columns))
    conn.executemany(insert_sql, values)
    conn.execute('DROP TABLE "usage_events_legacy_v5"')


def _migrate_log_event_table(conn: sqlite3.Connection, table: str, kind: str, device_id: str) -> None:
    columns = _table_columns(conn, table)
    if not columns or "device_id" in columns:
        return
    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "device_id" TEXT NOT NULL DEFAULT \'unknown-device\'')
    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "account_key" TEXT NOT NULL DEFAULT \'unknown-account\'')
    conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "account_attribution" TEXT NOT NULL DEFAULT \'legacy-unknown\'')
    conn.execute(f'UPDATE "{table}" SET device_id=? WHERE device_id=?', (device_id, "unknown-device"))
    key_rows = conn.execute(f'SELECT event_key, device_id FROM "{table}"').fetchall()
    for row in key_rows:
        conn.execute(
            f'UPDATE "{table}" SET event_key=? WHERE event_key=?',
            (stable_event_key(kind, row[1], row[0]), row[0]),
        )


def _migrate_schema(conn: sqlite3.Connection) -> None:
    device_id = _migration_device_id()
    with conn:
        _migrate_usage_events_table(conn, device_id)
        _migrate_log_event_table(conn, "rate_limit_events", "rate-limit", device_id)
        _migrate_log_event_table(conn, "usage_quota_events", "usage-quota", device_id)


def initialize_schema(conn: sqlite3.Connection) -> None:
    _migrate_schema(conn)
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_device ON usage_events(device_id, finished_at_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_events_account ON usage_events(account_key, finished_at_epoch)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_device_request ON usage_events(device_id, request_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_limit_account ON rate_limit_events(account_key, timestamp_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_quota_account ON usage_quota_events(account_key, timestamp_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_limit_timestamp ON rate_limit_events(timestamp_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_quota_timestamp ON usage_quota_events(timestamp_epoch)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_quota_window_hit ON usage_quota_windows(hit_epoch)")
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


def insert_missing_rows(
    conn: sqlite3.Connection,
    table: str,
    rows: Iterable[Mapping[str, Any]],
    key_column: str,
) -> list[dict[str, Any]]:
    """Insert rows whose immutable key is absent and return the inserted rows."""
    materialized = [dict(row) for row in rows]
    if not materialized:
        return []
    candidate_keys = []
    seen = set()
    for row in materialized:
        key = str(row.get(key_column) or "")
        if key and key not in seen:
            seen.add(key)
            candidate_keys.append(key)
    existing = set()
    # SQLite commonly accepts at most 999 host parameters. Keeping the lookup
    # candidate-scoped avoids reading the whole fact table on every incremental sync.
    for start in range(0, len(candidate_keys), 500):
        chunk = candidate_keys[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        existing.update(
            str(row[0])
            for row in conn.execute(
                f'SELECT "{key_column}" FROM "{table}" WHERE "{key_column}" IN ({placeholders})',
                tuple(chunk),
            )
        )
    missing = [row for row in materialized if str(row.get(key_column) or "") not in existing]
    insert_rows(conn, table, missing)
    return missing


def enqueue_sync_rows(
    conn: sqlite3.Connection,
    table: str,
    rows: Iterable[Mapping[str, Any]],
    key_column: str | None = None,
) -> int:
    """Record locally owned fact rows for idempotent asynchronous PostgreSQL push."""
    materialized = list(rows)
    if not materialized or table not in SYNCABLE_TABLES:
        return 0
    key_column = key_column or SYNCABLE_TABLES[table]
    timestamp = iso_utc(datetime.now(UTC))
    values = []
    seen: set[str] = set()
    for row in materialized:
        row_key = str(row.get(key_column) or "")
        if not row_key or row_key in seen:
            continue
        seen.add(row_key)
        outbox_key = f"{table}|{len(row_key)}|{row_key}"
        values.append((outbox_key, table, row_key, "upsert", timestamp, 0, None))
    if not values:
        return 0
    conn.executemany(
        """
        INSERT INTO sync_outbox (outbox_key, table_name, row_key, operation, enqueued_at_utc, attempts, last_error)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(outbox_key) DO UPDATE SET
          enqueued_at_utc=excluded.enqueued_at_utc,
          operation=excluded.operation,
          last_error=NULL
        """,
        values,
    )
    return len(values)


def set_sync_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        'INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?,?)',
        (key, None if value is None else str(value)),
    )


def get_sync_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute('SELECT value FROM sync_meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def mark_analysis_dirty(conn: sqlite3.Connection) -> None:
    """Record that derived analysis tables/report no longer match fact tables."""
    set_sync_meta(conn, "analysis_dirty", "1")


def mark_analysis_clean(conn: sqlite3.Connection, reference_epoch: int | None = None) -> None:
    """Record a successful analysis+report rebuild for the current local day."""
    epoch = int(reference_epoch if reference_epoch is not None else datetime.now(UTC).timestamp())
    set_sync_meta(conn, "analysis_dirty", "0")
    set_sync_meta(conn, "analysis_local_date", epoch_to_local(epoch).date().isoformat())


def analysis_needs_rebuild(conn: sqlite3.Connection, reference_epoch: int | None = None) -> bool:
    """Return whether derived analysis output is dirty or crossed a local-day boundary."""
    if get_sync_meta(conn, "analysis_dirty", "1") != "0":
        return True
    epoch = int(reference_epoch if reference_epoch is not None else datetime.now(UTC).timestamp())
    if get_sync_meta(conn, "analysis_local_date") != epoch_to_local(epoch).date().isoformat():
        return True
    try:
        scope_count = conn.execute("SELECT COUNT(*) FROM summary_scopes").fetchone()[0]
    except sqlite3.Error:
        return True
    return scope_count == 0


def upsert_dimension_rows(
    conn: sqlite3.Connection,
    device_row: Mapping[str, Any],
    account_rows: Iterable[Mapping[str, Any]],
    enqueue: bool = True,
) -> None:
    """Merge device/account metadata while preserving first-seen timestamps."""
    analysis_relevant_change = False
    device = dict(device_row)
    existing = conn.execute(
        'SELECT first_seen_at_utc, device_label, hostname FROM devices WHERE device_id=?',
        (device.get("device_id"),),
    ).fetchone()
    if existing is None or existing[1] != device.get("device_label") or existing[2] != device.get("hostname"):
        analysis_relevant_change = True
    if existing and existing[0] and device.get("first_seen_at_utc") and str(existing[0]) < str(device["first_seen_at_utc"]):
        device["first_seen_at_utc"] = existing[0]
    insert_rows(conn, "devices", [device])

    merged_accounts = []
    for original in account_rows:
        account = dict(original)
        existing = conn.execute(
            'SELECT first_seen_at_utc, user_id, org_id, account_label FROM accounts WHERE account_key=?',
            (account.get("account_key"),),
        ).fetchone()
        if (
            existing is None
            or existing[1] != account.get("user_id")
            or existing[2] != account.get("org_id")
            or existing[3] != account.get("account_label")
        ):
            analysis_relevant_change = True
        if existing and existing[0] and account.get("first_seen_at_utc") and str(existing[0]) < str(account["first_seen_at_utc"]):
            account["first_seen_at_utc"] = existing[0]
        merged_accounts.append(account)
    insert_rows(conn, "accounts", merged_accounts)
    if analysis_relevant_change:
        mark_analysis_dirty(conn)
    if enqueue:
        enqueue_sync_rows(conn, "devices", [device])
        enqueue_sync_rows(conn, "accounts", merged_accounts)


def replace_import_data(
    conn: sqlite3.Connection,
    usage_rows: list[Mapping[str, Any]],
    rate_limit_rows: list[Mapping[str, Any]],
    episode_rows: list[Mapping[str, Any]],
    import_run: Mapping[str, Any],
    usage_quota_rows: list[Mapping[str, Any]] | None = None,
    usage_quota_episode_rows: list[Mapping[str, Any]] | None = None,
    local_device_id: str | None = None,
) -> None:
    """Replace only the local device's facts and rebuild derived episodes.

    Rows pulled from other devices share the same SQLite tables but are owned by
    their immutable device-scoped event keys. A full local re-import must not
    delete those replicated rows.
    """
    usage_rows = list(usage_rows)
    rate_limit_rows = list(rate_limit_rows)
    usage_quota_rows = list(usage_quota_rows or [])
    device_id = local_device_id or next(
        (str(row.get("device_id")) for row in [*usage_rows, *rate_limit_rows, *usage_quota_rows] if row.get("device_id")),
        "unknown-device",
    )
    run = dict(import_run)
    run.setdefault("device_id", device_id)
    with conn:
        for table in FACT_TABLES:
            conn.execute(f'DELETE FROM "{table}" WHERE device_id=?', (device_id,))
        for table in EPISODE_TABLES:
            conn.execute(f'DELETE FROM "{table}"')
        insert_rows(conn, "usage_events", usage_rows)
        insert_rows(conn, "rate_limit_events", rate_limit_rows)
        insert_rows(conn, "usage_quota_events", usage_quota_rows)
        insert_rows(conn, "rate_limit_episodes", episode_rows)
        insert_rows(conn, "usage_quota_episodes", usage_quota_episode_rows or [])
        insert_rows(conn, "import_runs", [run])
        mark_analysis_dirty(conn)
        enqueue_sync_rows(conn, "usage_events", usage_rows)
        enqueue_sync_rows(conn, "rate_limit_events", rate_limit_rows)
        enqueue_sync_rows(conn, "usage_quota_events", usage_quota_rows)


def replace_analysis_data(conn: sqlite3.Connection, analysis_tables: Mapping[str, list[Mapping[str, Any]]]) -> None:
    with conn:
        for table in ANALYSIS_TABLES:
            conn.execute(f'DELETE FROM "{table}"')
        for table in ANALYSIS_TABLES:
            insert_rows(conn, table, analysis_tables.get(table, []))


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]

"""Asynchronous PostgreSQL replication for privacy-safe analytics facts.

Local SQLite remains the write-through store. Locally owned fact rows are first
recorded in sync_outbox; this module pushes them with idempotent upserts and
pulls other devices' rows back into SQLite. There are no deletes in the
replication protocol: usage/log events are immutable observed facts, so central
state converges by upsert and periodic key reconciliation.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from .config import PgSyncConfig, inject_dsn_credentials
from .db import (
    SYNCABLE_TABLES,
    TABLE_SCHEMAS,
    connect,
    enqueue_sync_rows,
    get_sync_meta,
    insert_rows,
    rows as db_rows,
    set_sync_meta,
)
from .extract import attribute_episode_sessions, build_rate_limit_episodes, build_usage_quota_episodes
from .identity import resolve_device_identity
from .timeutil import UTC, iso_utc

PG_SEQUENCE_NAME = "devin_token_sync_seq"
PG_TABLE_NAMES = {
    "devices": "devin_token_devices",
    "accounts": "devin_token_accounts",
    "usage_events": "devin_token_usage_events",
    "rate_limit_events": "devin_token_rate_limit_events",
    "usage_quota_events": "devin_token_usage_quota_events",
}
PUSH_ORDER = ["devices", "accounts", "usage_events", "rate_limit_events", "usage_quota_events"]
PULL_ORDER = ["devices", "accounts", "usage_events", "rate_limit_events", "usage_quota_events"]
_SCHEMA_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PASSWORD_RE = re.compile(r"(?i)(password=)[^\s]+")
_URL_CREDENTIAL_RE = re.compile(r"(postgres(?:ql)?://[^:/\s]+:)[^@\s]+@", re.IGNORECASE)


class PgSyncError(RuntimeError):
    pass


def validate_pg_schema(schema: str) -> str:
    if not _SCHEMA_RE.match(schema or ""):
        raise PgSyncError(f"unsafe or invalid PostgreSQL schema identifier: {schema!r}")
    return schema


def sanitize_sync_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = _PASSWORD_RE.sub(r"\1<redacted>", text)
    text = _URL_CREDENTIAL_RE.sub(r"\1<redacted>@", text)
    return text[:500]


def _assert_pg_transaction_committed(pgconn) -> None:
    status = getattr(getattr(pgconn, "info", None), "transaction_status", None)
    if status is None:
        return
    try:
        from psycopg.pq import TransactionStatus
        idle = TransactionStatus.IDLE
    except ImportError:
        idle = 0
    if status != idle:
        raise PgSyncError(
            "PostgreSQL upsert batch did not return to idle before outbox acknowledgement "
            f"(transaction_status={status!r}); preserving outbox for retry"
        )


def _quote_ident(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_name(schema: str, table: str) -> str:
    return f"{_quote_ident(schema)}.{_quote_ident(PG_TABLE_NAMES[table])}"


def _sequence_literal(schema: str) -> str:
    return f"'{_quote_ident(schema)}.{_quote_ident(PG_SEQUENCE_NAME)}'"


def _sequence_nextval_sql(schema: str) -> str:
    return f"nextval({_sequence_literal(schema)})"


def _sqlite_columns(table: str) -> list[str]:
    return [name for name, _ in TABLE_SCHEMAS[table] if name != "id"]


def _pg_type(sqlite_type: str) -> str:
    upper = sqlite_type.upper()
    if upper.startswith("INTEGER"):
        return "BIGINT"
    if upper.startswith("REAL"):
        return "DOUBLE PRECISION"
    return "TEXT"


def _connect_postgres(config: PgSyncConfig):
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise PgSyncError("psycopg is not installed; run `uv sync`") from exc
    dsn = config.dsn or ""
    if config.password_credential:
        try:
            from .win_cred import read_generic_credential

            credential = read_generic_credential(config.password_credential)
        except Exception as exc:
            raise PgSyncError(f"cannot read Windows credential for PostgreSQL sync: {type(exc).__name__}") from exc
        if credential is None:
            raise PgSyncError(
                "PostgreSQL account credential missing: the Windows Credential Manager target "
                f"{config.password_credential!r} does not exist on this device. Ask the project administrator "
                "to provision the database account and store its username/password under this target, "
                "or configure a DSN that already contains credentials."
            )
        try:
            dsn = inject_dsn_credentials(dsn, credential.get("username") or "", credential.get("password") or "")
        except ValueError as exc:
            raise PgSyncError(f"cannot inject Windows credential into PostgreSQL DSN: {exc}") from exc
    return psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row, autocommit=True)


def ensure_pg_schema(pgconn, schema: str) -> None:
    schema = validate_pg_schema(schema)
    with pgconn.transaction():
        pgconn.execute(f"CREATE SCHEMA IF NOT EXISTS {_quote_ident(schema)}")
        pgconn.execute(
            f"CREATE SEQUENCE IF NOT EXISTS {_quote_ident(schema)}.{_quote_ident(PG_SEQUENCE_NAME)}"
        )
        for table in PUSH_ORDER:
            key_column = SYNCABLE_TABLES[table]
            definitions = []
            for column, sqlite_type in TABLE_SCHEMAS[table]:
                if column == "id":
                    continue
                pg_type = _pg_type(sqlite_type)
                if column == key_column:
                    pg_type += " PRIMARY KEY"
                definitions.append(f"{_quote_ident(column)} {pg_type}")
            definitions.append('"sync_seq" BIGINT NOT NULL')
            pgconn.execute(
                f"CREATE TABLE IF NOT EXISTS {_table_name(schema, table)} ({', '.join(definitions)})"
            )
            for column, sqlite_type in TABLE_SCHEMAS[table]:
                if column == "id":
                    continue
                pgconn.execute(
                    f"ALTER TABLE {_table_name(schema, table)} "
                    f"ADD COLUMN IF NOT EXISTS {_quote_ident(column)} {_pg_type(sqlite_type)}"
                )
            pgconn.execute(
                f"ALTER TABLE {_table_name(schema, table)} ADD COLUMN IF NOT EXISTS \"sync_seq\" BIGINT"
            )
            pgconn.execute(
                f"CREATE INDEX IF NOT EXISTS {_quote_ident(PG_TABLE_NAMES[table] + '_sync_seq_idx')} "
                f"ON {_table_name(schema, table)} (\"sync_seq\")"
            )
        pgconn.execute(
            f"CREATE INDEX IF NOT EXISTS {_quote_ident(PG_TABLE_NAMES['usage_events'] + '_device_time_idx')} "
            f"ON {_table_name(schema, 'usage_events')} (device_id, finished_at_epoch)"
        )
        pgconn.execute(
            f"CREATE INDEX IF NOT EXISTS {_quote_ident(PG_TABLE_NAMES['usage_events'] + '_account_time_idx')} "
            f"ON {_table_name(schema, 'usage_events')} (account_key, finished_at_epoch)"
        )


def pg_schema_missing_objects(pgconn, schema: str) -> list[str]:
    """Return project schema objects missing or invisible to the current PostgreSQL user.

    This inspection is intentionally read-only. Normal synchronization uses a
    least-privilege runtime role and must not attempt DDL; schema creation and
    additive migration are opt-in through ``manage_schema``.
    """
    schema = validate_pg_schema(schema)
    schema_row = pgconn.execute(
        "SELECT schema_name FROM information_schema.schemata WHERE schema_name = %s",
        (schema,),
    ).fetchone()
    if not schema_row:
        return [f"schema {schema}"]

    missing: list[str] = []
    sequence_row = pgconn.execute(
        "SELECT sequence_name FROM information_schema.sequences "
        "WHERE sequence_schema = %s AND sequence_name = %s",
        (schema, PG_SEQUENCE_NAME),
    ).fetchone()
    if not sequence_row:
        missing.append(f"sequence {schema}.{PG_SEQUENCE_NAME}")

    pg_tables = [PG_TABLE_NAMES[table] for table in PUSH_ORDER]
    placeholders = ", ".join(["%s"] * len(pg_tables))
    rows = pgconn.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        f"WHERE table_schema = %s AND table_name IN ({placeholders})",
        (schema, *pg_tables),
    ).fetchall()
    columns_by_table: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if isinstance(row, Mapping):
            table_name = row.get("table_name")
            column_name = row.get("column_name")
        else:
            table_name, column_name = row[0], row[1]
        if table_name and column_name:
            columns_by_table[str(table_name)].add(str(column_name))

    for table in PUSH_ORDER:
        pg_table = PG_TABLE_NAMES[table]
        if pg_table not in columns_by_table:
            missing.append(f"table {schema}.{pg_table}")
            continue
        expected_columns = set(_sqlite_columns(table)) | {"sync_seq"}
        missing_columns = sorted(expected_columns - columns_by_table[pg_table])
        if missing_columns:
            missing.append(f"columns {schema}.{pg_table}({', '.join(missing_columns)})")
    return missing


def pg_schema_missing_runtime_privileges(pgconn, schema: str) -> list[str]:
    """Return runtime privileges missing for an already-initialized project schema."""
    schema = validate_pg_schema(schema)
    checks: list[tuple[str, str, str]] = [
        ("schema_usage", "has_schema_privilege(current_user, %s, 'USAGE')", schema),
        (
            "sequence_usage",
            "has_sequence_privilege(current_user, %s, 'USAGE')",
            f"{_quote_ident(schema)}.{_quote_ident(PG_SEQUENCE_NAME)}",
        ),
    ]
    labels = {
        "schema_usage": f"USAGE on schema {schema}",
        "sequence_usage": f"USAGE on sequence {schema}.{PG_SEQUENCE_NAME}",
    }
    for table in PUSH_ORDER:
        pg_table = PG_TABLE_NAMES[table]
        object_name = f"{_quote_ident(schema)}.{_quote_ident(pg_table)}"
        display_name = f"{schema}.{pg_table}"
        for privilege in ("SELECT", "INSERT", "UPDATE"):
            check_name = f"{table}_{privilege.lower()}"
            checks.append((
                check_name,
                f"has_table_privilege(current_user, %s, '{privilege}')",
                object_name,
            ))
            labels[check_name] = f"{privilege} on table {display_name}"

    parts = []
    params: list[str] = []
    for check_name, expression, object_name in checks:
        parts.append(f"SELECT %s AS check_name, {expression} AS allowed")
        params.extend([check_name, object_name])
    rows = pgconn.execute(" UNION ALL ".join(parts), tuple(params)).fetchall()

    missing = []
    for row in rows:
        if isinstance(row, Mapping):
            check_name = row.get("check_name")
            allowed = row.get("allowed")
        else:
            check_name, allowed = row[0], row[1]
        if not allowed:
            missing.append(labels.get(str(check_name), str(check_name)))
    return missing


def assert_pg_schema_ready(pgconn, schema: str) -> None:
    missing = pg_schema_missing_objects(pgconn, schema)
    if missing:
        preview = "; ".join(missing[:8])
        if len(missing) > 8:
            preview += f"; ... {len(missing) - 8} more"
        raise PgSyncError(
            f"PostgreSQL schema {schema!r} is not initialized or not visible to the current user ({preview}). "
            "Run the manual SQL setup, then run one migration with --pg-manage-schema using the project admin DSN."
        )

    missing_privileges = pg_schema_missing_runtime_privileges(pgconn, schema)
    if missing_privileges:
        preview = "; ".join(missing_privileges[:8])
        if len(missing_privileges) > 8:
            preview += f"; ... {len(missing_privileges) - 8} more"
        raise PgSyncError(
            f"PostgreSQL schema {schema!r} is initialized, but the current user lacks runtime privileges ({preview}). "
            "Use the project runtime app DSN or rerun the manual positive-grant SQL for the project schema."
        )


def _upsert_pg_rows(pgconn, schema: str, table: str, rows: list[Mapping[str, Any]]) -> int:
    if not rows:
        return 0
    key_column = SYNCABLE_TABLES[table]
    columns = _sqlite_columns(table)
    materialized = [row for row in rows if row.get(key_column)]
    if not materialized:
        return 0
    quoted_columns = ", ".join(_quote_ident(column) for column in columns)
    value_placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(
        f"{_quote_ident(column)}=EXCLUDED.{_quote_ident(column)}"
        for column in columns
        if column != key_column
    )
    if updates:
        updates += ", "
    updates += f'"sync_seq"={_sequence_nextval_sql(schema)}'
    sql = (
        f"INSERT INTO {_table_name(schema, table)} ({quoted_columns}, \"sync_seq\") "
        f"VALUES ({value_placeholders}, {_sequence_nextval_sql(schema)}) "
        f"ON CONFLICT ({_quote_ident(key_column)}) DO UPDATE SET {updates}"
    )
    values = [tuple(row.get(column) for column in columns) for row in materialized]
    with pgconn.cursor() as cursor:
        cursor.executemany(sql, values)
    return len(materialized)


def _sqlite_rows_by_keys(sqlite_conn: sqlite3.Connection, table: str, keys: list[str]) -> list[dict[str, Any]]:
    if not keys:
        return []
    key_column = SYNCABLE_TABLES[table]
    placeholders = ",".join("?" for _ in keys)
    return db_rows(
        sqlite_conn,
        f'SELECT * FROM "{table}" WHERE "{key_column}" IN ({placeholders})',
        tuple(keys),
    )


def _mark_outbox_error(sqlite_conn: sqlite3.Connection, outbox_keys: Iterable[str], error: str) -> None:
    keys = list(outbox_keys)
    if not keys:
        return
    placeholders = ",".join("?" for _ in keys)
    with sqlite_conn:
        sqlite_conn.execute(
            f"UPDATE sync_outbox SET attempts=attempts+1, last_error=? WHERE outbox_key IN ({placeholders})",
            (error, *keys),
        )


def push_pending(sqlite_conn: sqlite3.Connection, pgconn, config: PgSyncConfig) -> dict[str, int]:
    schema = validate_pg_schema(config.schema)
    pending = db_rows(
        sqlite_conn,
        "SELECT * FROM sync_outbox ORDER BY enqueued_at_utc, outbox_key LIMIT ?",
        (max(config.batch_size * 4, config.batch_size),),
    )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in pending:
        if row.get("operation") == "upsert" and row.get("table_name") in SYNCABLE_TABLES:
            grouped[row["table_name"]].append(row)

    pushed: dict[str, int] = defaultdict(int)
    for table in PUSH_ORDER:
        outbox_rows = grouped.get(table, [])
        for start in range(0, len(outbox_rows), config.batch_size):
            batch = outbox_rows[start:start + config.batch_size]
            keys = [str(row["row_key"]) for row in batch]
            outbox_keys = [str(row["outbox_key"]) for row in batch]
            rows = _sqlite_rows_by_keys(sqlite_conn, table, keys)
            missing_keys = set(keys) - {str(row.get(SYNCABLE_TABLES[table])) for row in rows}
            try:
                with pgconn.transaction():
                    pushed[table] += _upsert_pg_rows(pgconn, schema, table, rows)
                _assert_pg_transaction_committed(pgconn)
            except Exception as exc:
                _mark_outbox_error(sqlite_conn, outbox_keys, sanitize_sync_error(exc))
                raise
            with sqlite_conn:
                # Missing local rows have no delete propagation in this immutable-fact
                # protocol. Dropping their outbox entries prevents an impossible retry loop.
                placeholders = ",".join("?" for _ in outbox_keys)
                sqlite_conn.execute(
                    f"DELETE FROM sync_outbox WHERE outbox_key IN ({placeholders})",
                    tuple(outbox_keys),
                )
            if missing_keys:
                pushed.setdefault("missing_local_rows", 0)
                pushed["missing_local_rows"] += len(missing_keys)
    return dict(pushed)


def _select_pg_rows(
    pgconn,
    schema: str,
    table: str,
    since_seq: int,
    limit: int,
    keys: list[str] | None = None,
) -> list[dict[str, Any]]:
    columns = _sqlite_columns(table)
    selected = ", ".join(_quote_ident(column) for column in columns)
    sql = f"SELECT {selected}, \"sync_seq\" FROM {_table_name(schema, table)}"
    params: list[Any] = []
    clauses = []
    if keys is not None:
        if not keys:
            return []
        placeholders = ",".join(["%s"] * len(keys))
        clauses.append(f"{_quote_ident(SYNCABLE_TABLES[table])} IN ({placeholders})")
        params.extend(keys)
    else:
        clauses.append('"sync_seq" > %s')
        params.append(since_seq)
    sql += " WHERE " + " AND ".join(clauses) + ' ORDER BY "sync_seq" LIMIT %s'
    params.append(limit)
    return list(pgconn.execute(sql, tuple(params)).fetchall())


def _insert_pulled_rows(sqlite_conn: sqlite3.Connection, table: str, pulled: list[dict[str, Any]]) -> int:
    columns = set(_sqlite_columns(table))
    rows = []
    for original in pulled:
        rows.append({key: value for key, value in original.items() if key in columns})
    if not rows:
        return 0

    key_column = SYNCABLE_TABLES[table]
    keys = []
    seen = set()
    for row in rows:
        key = str(row.get(key_column) or "")
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    existing: dict[str, dict[str, Any]] = {}
    for start in range(0, len(keys), 500):
        chunk = keys[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for old in db_rows(
            sqlite_conn,
            f'SELECT * FROM "{table}" WHERE "{key_column}" IN ({placeholders})',
            tuple(chunk),
        ):
            existing[str(old.get(key_column) or "")] = old

    analysis_columns = {
        "devices": {"device_label", "hostname"},
        "accounts": {"user_id", "org_id", "account_label"},
    }.get(table)
    changed = []
    analysis_relevant_change = False
    for row in rows:
        key = str(row.get(key_column) or "")
        old = existing.get(key)
        if old is None or any(old.get(column) != row.get(column) for column in columns):
            changed.append(row)
            if analysis_columns is None or old is None or any(old.get(column) != row.get(column) for column in analysis_columns):
                analysis_relevant_change = True
    if not changed:
        return 0
    with sqlite_conn:
        # Replicated rows are never enqueued again; only newly observed local facts enter outbox.
        insert_rows(sqlite_conn, table, changed)
        if analysis_relevant_change:
            set_sync_meta(sqlite_conn, "analysis_dirty", "1")
    return len(changed)


def _rebuild_episode_tables(sqlite_conn: sqlite3.Connection) -> None:
    """Rebuild local derived episodes after replicated raw log facts change."""
    with sqlite_conn:
        rate_rows = db_rows(sqlite_conn, "SELECT * FROM rate_limit_events ORDER BY timestamp_epoch")
        sqlite_conn.execute("DELETE FROM rate_limit_episodes")
        episodes = attribute_episode_sessions(
            build_rate_limit_episodes(rate_rows),
            db_rows(
                sqlite_conn,
                "SELECT session_id, device_id, account_key, generation_model, finished_at_epoch, total_time_ms"
                " FROM usage_events",
            ),
        )
        insert_rows(sqlite_conn, "rate_limit_episodes", episodes)
        quota_rows = db_rows(sqlite_conn, "SELECT * FROM usage_quota_events ORDER BY timestamp_epoch")
        sqlite_conn.execute("DELETE FROM usage_quota_episodes")
        insert_rows(sqlite_conn, "usage_quota_episodes", build_usage_quota_episodes(quota_rows))


def pull_changes(
    sqlite_conn: sqlite3.Connection,
    pgconn,
    config: PgSyncConfig,
    full: bool = False,
) -> dict[str, Any]:
    schema = validate_pg_schema(config.schema)
    last_value = get_sync_meta(sqlite_conn, "pg_last_pull_seq", "0") or "0"
    try:
        last_seq = int(last_value)
    except ValueError:
        last_seq = 0
    since_seq = 0 if full or last_seq == 0 else max(0, last_seq - config.pull_overlap_seq)
    max_seen = last_seq
    pulled: dict[str, int] = defaultdict(int)

    for table in PULL_ORDER:
        table_since = since_seq
        while True:
            batch = _select_pg_rows(pgconn, schema, table, table_since, config.batch_size)
            if not batch:
                break
            pulled[table] += _insert_pulled_rows(sqlite_conn, table, batch)
            table_since = max(int(row.get("sync_seq") or 0) for row in batch)
            max_seen = max(max_seen, table_since)
            if len(batch) < config.batch_size:
                break

    if pulled.get("rate_limit_events") or pulled.get("usage_quota_events"):
        _rebuild_episode_tables(sqlite_conn)

    remote_max = 0
    for table in PULL_ORDER:
        row = pgconn.execute(
            f"SELECT COALESCE(MAX(\"sync_seq\"),0) AS max_seq FROM {_table_name(schema, table)}"
        ).fetchone()
        remote_max = max(remote_max, int((row or {}).get("max_seq") or 0))
    watermark = max(last_seq, max_seen, remote_max)
    with sqlite_conn:
        set_sync_meta(sqlite_conn, "pg_last_pull_seq", watermark)
    return {"pulled": dict(pulled), "last_pull_seq": watermark, "since_seq": since_seq}


def _remote_keys(pgconn, schema: str, table: str) -> set[str]:
    key_column = SYNCABLE_TABLES[table]
    rows = pgconn.execute(
        f"SELECT {_quote_ident(key_column)} AS key FROM {_table_name(schema, table)}"
    ).fetchall()
    return {str(row["key"]) for row in rows if row.get("key") is not None}


def _local_keys(sqlite_conn: sqlite3.Connection, table: str) -> set[str]:
    key_column = SYNCABLE_TABLES[table]
    return {
        str(row[key_column])
        for row in db_rows(sqlite_conn, f'SELECT "{key_column}" FROM "{table}"')
        if row.get(key_column) is not None
    }


def reconcile_full(
    sqlite_conn: sqlite3.Connection,
    pgconn,
    config: PgSyncConfig,
    local_device_id: str,
) -> dict[str, int]:
    """Repair rare missed incremental rows and re-enqueue missing local facts.

    This never deletes rows. Remote rows owned by other devices are pulled only;
    missing central rows are re-enqueued when they are owned by this device (or
    are shared account metadata).
    """
    schema = validate_pg_schema(config.schema)
    stats: dict[str, int] = defaultdict(int)
    for table in PUSH_ORDER:
        remote_keys = _remote_keys(pgconn, schema, table)
        local_keys = _local_keys(sqlite_conn, table)
        missing_local = sorted(remote_keys - local_keys)
        for start in range(0, len(missing_local), config.batch_size):
            keys = missing_local[start:start + config.batch_size]
            batch = _select_pg_rows(pgconn, schema, table, 0, config.batch_size, keys=keys)
            stats[f"{table}_reconciled_pull"] += _insert_pulled_rows(sqlite_conn, table, batch)

        missing_remote = sorted(local_keys - remote_keys)
        if not missing_remote:
            continue
        rows = _sqlite_rows_by_keys(sqlite_conn, table, missing_remote)
        if table == "devices":
            rows = [row for row in rows if row.get("device_id") == local_device_id]
        elif table in {"usage_events", "rate_limit_events", "usage_quota_events"}:
            rows = [row for row in rows if row.get("device_id") == local_device_id]
        with sqlite_conn:
            stats[f"{table}_reconciled_enqueue"] += enqueue_sync_rows(sqlite_conn, table, rows)
    with sqlite_conn:
        set_sync_meta(sqlite_conn, "pg_last_full_reconcile_epoch", int(time.time()))
        set_sync_meta(sqlite_conn, "pg_last_full_reconcile_at_utc", iso_utc(datetime.now(UTC)))
    return dict(stats)


def _meta_int(sqlite_conn: sqlite3.Connection, key: str, default: int = 0) -> int:
    try:
        return int(get_sync_meta(sqlite_conn, key, str(default)) or default)
    except ValueError:
        return default


def sync_once(
    sqlite_conn: sqlite3.Connection,
    config: PgSyncConfig,
    local_device_id: str | None = None,
    full: bool = False,
) -> dict[str, Any]:
    """Run one store-and-forward replication round without blocking local writes."""
    local_device_id = local_device_id or get_sync_meta(sqlite_conn, "local_device_id") or resolve_device_identity().device_id
    result: dict[str, Any] = {
        "ok": False,
        "configured": config.configured,
        "enabled": config.enabled,
        "schema": config.schema,
        "device_id": local_device_id,
    }
    with sqlite_conn:
        set_sync_meta(sqlite_conn, "pg_sync_configured", "1" if config.enabled and config.configured else "0")
        set_sync_meta(sqlite_conn, "pg_sync_schema", config.schema)
    if not config.enabled or not config.configured:
        with sqlite_conn:
            set_sync_meta(sqlite_conn, "pg_last_error", "")
        result["skipped"] = "disabled" if not config.enabled else "no PostgreSQL DSN configured"
        return result

    started = datetime.now(UTC)
    try:
        validate_pg_schema(config.schema)
        pgconn = _connect_postgres(config)
    except Exception as exc:
        error = sanitize_sync_error(exc)
        with sqlite_conn:
            set_sync_meta(sqlite_conn, "pg_last_error", error)
            set_sync_meta(sqlite_conn, "pg_last_error_at_utc", iso_utc(started))
        result["error"] = error
        return result

    try:
        if config.manage_schema:
            ensure_pg_schema(pgconn, config.schema)
        else:
            assert_pg_schema_ready(pgconn, config.schema)
        now_epoch = int(time.time())
        last_reconcile = _meta_int(sqlite_conn, "pg_last_full_reconcile_epoch", 0)
        reconcile_due = full or now_epoch - last_reconcile >= config.full_reconcile_interval_seconds
        if reconcile_due:
            result["reconcile"] = reconcile_full(sqlite_conn, pgconn, config, local_device_id)
        result["push"] = push_pending(sqlite_conn, pgconn, config)
        first_pull = get_sync_meta(sqlite_conn, "pg_last_pull_seq") is None
        result["pull"] = pull_changes(sqlite_conn, pgconn, config, full=full or first_pull)
        finished = iso_utc(datetime.now(UTC))
        with sqlite_conn:
            set_sync_meta(sqlite_conn, "pg_sync_configured", "1")
            set_sync_meta(sqlite_conn, "pg_sync_schema", config.schema)
            set_sync_meta(sqlite_conn, "pg_last_success_at_utc", finished)
            set_sync_meta(sqlite_conn, "pg_last_error", "")
        result["ok"] = True
        result["finished_at_utc"] = finished
        return result
    except Exception as exc:
        error = sanitize_sync_error(exc)
        with sqlite_conn:
            set_sync_meta(sqlite_conn, "pg_last_error", error)
            set_sync_meta(sqlite_conn, "pg_last_error_at_utc", iso_utc(datetime.now(UTC)))
        result["error"] = error
        return result
    finally:
        try:
            pgconn.close()
        except Exception:
            pass


def get_sync_status(sqlite_conn: sqlite3.Connection) -> dict[str, Any]:
    pending_rows = db_rows(
        sqlite_conn,
        "SELECT table_name, COUNT(*) AS count FROM sync_outbox GROUP BY table_name ORDER BY table_name",
    )
    keys = [
        "local_device_id",
        "local_device_label",
        "pg_sync_configured",
        "pg_sync_schema",
        "pg_last_success_at_utc",
        "pg_last_error",
        "pg_last_error_at_utc",
        "pg_last_pull_seq",
        "pg_last_full_reconcile_at_utc",
    ]
    meta = {key: get_sync_meta(sqlite_conn, key) for key in keys}
    return {
        **meta,
        "pending_rows": sum(int(row["count"]) for row in pending_rows),
        "pending_by_table": {row["table_name"]: int(row["count"]) for row in pending_rows},
    }


class PgSyncWorker:
    """Small daemon worker used by the long-running localhost WebUI."""

    def __init__(self, sqlite_path: str | Path, config: PgSyncConfig, logger=None, after_sync=None):
        self.sqlite_path = Path(sqlite_path)
        self.config = config
        self.logger = logger
        self.after_sync = after_sync
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="pgsql-sync-worker", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _log(self, message: str) -> None:
        if self.logger:
            try:
                self.logger(message)
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            conn = None
            try:
                conn = connect(self.sqlite_path)
                result = sync_once(conn, self.config)
                if result.get("error"):
                    self._log(f"PostgreSQL sync retry pending: {result['error']}")
                elif result.get("ok") and self.after_sync is not None:
                    self.after_sync(result)
            except Exception as exc:
                self._log(f"PostgreSQL sync worker error: {sanitize_sync_error(exc)}")
            finally:
                if conn is not None:
                    conn.close()
            self._wake.wait(self.config.interval_seconds)
            self._wake.clear()


def start_pg_sync_worker(sqlite_path: str | Path, config: PgSyncConfig, logger=None, after_sync=None) -> PgSyncWorker | None:
    if not config.enabled or not config.configured:
        return None
    worker = PgSyncWorker(sqlite_path, config, logger=logger, after_sync=after_sync)
    worker.start()
    return worker

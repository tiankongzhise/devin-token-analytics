"""Extract privacy-preserving token usage facts from local Devin data.

The extractor deliberately ignores message content, prompts and tool input/output,
and it never persists session titles in analytics storage. The separate title
reader below exists only for transient localhost WebUI display annotation.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any, Iterable

from .timeutil import UTC, iso_local, iso_utc, parse_iso_utc, utc_epoch

USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "context_input_tokens",
)

DEFAULT_DB_PATH = Path.home() / "AppData" / "Roaming" / "Devin" / "cli" / "sessions.db"
DEFAULT_LOG_DIR = Path.home() / "AppData" / "Roaming" / "Devin" / "cli" / "logs"


def _sqlite_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def connect_source_readonly(path: Path) -> sqlite3.Connection:
    """Open the live database read-only, falling back to a temporary snapshot.

    Devin keeps its database in WAL mode. A direct read-only connection normally
    works, but the snapshot fallback avoids interfering with the running app if
    SQLite cannot attach the live WAL shared-memory file.
    """
    try:
        conn = sqlite3.connect(_sqlite_uri(path), uri=True)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn
    except sqlite3.Error:
        tmpdir = tempfile.mkdtemp(prefix="devin-token-db-")
        snapshot = Path(tmpdir) / "sessions.db"
        shutil.copy2(path, snapshot)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(path) + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, Path(str(snapshot) + suffix))
        return sqlite3.connect(str(snapshot))


def read_session_titles(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, str]:
    """Read user-visible session titles for transient localhost UI display.

    Titles are intentionally not part of the analytics import schema: they are
    returned as an in-memory mapping only, so they cannot leak into SQLite,
    Markdown reports, notebooks, or git artifacts. Missing/older source schemas
    and read failures degrade to an empty mapping and the UI falls back to ids.
    """
    path = Path(db_path)
    if not path.exists():
        return {}
    conn = None
    try:
        conn = sqlite3.connect(_sqlite_uri(path), uri=True)
        conn.row_factory = sqlite3.Row
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
        if "id" not in columns or "title" not in columns:
            return {}
        titles: dict[str, str] = {}
        for row in conn.execute("SELECT id, title FROM sessions WHERE title IS NOT NULL"):
            session_id = str(row["id"] or "")
            title = str(row["title"] or "").strip()
            if session_id and title:
                titles[session_id] = title
        return titles
    except (OSError, sqlite3.Error):
        return {}
    finally:
        if conn is not None:
            conn.close()


def _int_or_zero(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _project_name(working_directory: str | None) -> str:
    if not working_directory:
        return "(unknown)"
    normalized = working_directory.replace("/", "\\").rstrip("\\")
    return normalized.split("\\")[-1] or normalized


def extract_usage_events(
    db_path: str | Path = DEFAULT_DB_PATH,
    imported_at: datetime | None = None,
    since_row_id: int = 0,
    cutoff_epoch: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract unique model generations from Devin's session database.

    Devin persists the same assistant generation multiple times when rendering,
    branching or rebuilding a conversation tree. The API request id is stable in
    those copies, so rows are deduplicated globally by request id. The earliest
    persisted row is retained as the best approximation of the original event.
    """
    db_path = Path(db_path)
    imported_at = imported_at or datetime.now(UTC)
    conn = connect_source_readonly(db_path)
    conn.row_factory = sqlite3.Row

    query = """
        SELECT
          mn.row_id,
          mn.session_id,
          mn.node_id,
          mn.created_at,
          mn.chat_message,
          s.working_directory,
          s.model AS session_model
        FROM message_nodes mn
        JOIN sessions s ON s.id = mn.session_id
        WHERE mn.chat_message LIKE '%"metrics"%' AND mn.row_id > ?
        ORDER BY mn.row_id
    """

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows_scanned = 0
    assistant_metric_rows = 0
    unparsed_rows = 0

    for rec in conn.execute(query, (int(since_row_id or 0),)):
        rows_scanned += 1
        try:
            message = json.loads(rec["chat_message"])
        except (json.JSONDecodeError, TypeError):
            unparsed_rows += 1
            continue
        metadata = message.get("metadata") or {}
        metrics = metadata.get("metrics") or {}
        if message.get("role") != "assistant" or not metrics:
            continue
        assistant_metric_rows += 1
        request_id = metadata.get("request_id") or message.get("message_id") or f"row-{rec['row_id']}"
        groups[str(request_id)].append(
            {
                "row_id": rec["row_id"],
                "node_id": rec["node_id"],
                "created_at": int(rec["created_at"] or 0),
                "message": message,
                "metadata": metadata,
                "metrics": metrics,
                "session_id": rec["session_id"],
                "working_directory": rec["working_directory"] or "",
                "session_model": rec["session_model"] or "",
            }
        )

    conn.close()

    events: list[dict[str, Any]] = []
    usage_conflicts = 0
    missing_started = 0
    formula_mismatches = 0

    for request_id, copies in groups.items():
        copies.sort(key=lambda item: (item["created_at"], item["row_id"]))
        first = copies[0]
        metrics = first["metrics"]
        metadata = first["metadata"]
        message = first["message"]

        usage_signatures = {
            tuple((copy["metrics"].get(key) or 0) for key in USAGE_KEYS) for copy in copies
        }
        usage_conflict = int(len(usage_signatures) > 1)
        usage_conflicts += usage_conflict

        total_time_ms = _float_or_none(metrics.get("total_time_ms"))
        started_at = parse_iso_utc(metadata.get("started_generation_at"))
        row_created = datetime.fromtimestamp(first["created_at"], UTC)
        metadata_created = parse_iso_utc(metadata.get("created_at"))
        if started_at is None and total_time_ms is not None:
            started_at = (metadata_created or row_created) - timedelta(milliseconds=total_time_ms)
        if started_at is None:
            missing_started += 1
            started_at = metadata_created or row_created
        if total_time_ms is not None:
            finished_at = started_at + timedelta(milliseconds=total_time_ms)
        else:
            finished_at = metadata_created or row_created
        # The row timestamp is authoritative if malformed metadata produces an impossible date.
        if finished_at.year < 2020 or finished_at > datetime.now(UTC) + timedelta(days=1):
            finished_at = row_created

        input_tokens = _int_or_zero(metrics.get("input_tokens"))
        output_tokens = _int_or_zero(metrics.get("output_tokens"))
        cache_read_tokens = _int_or_zero(metrics.get("cache_read_tokens"))
        cache_creation_tokens = _int_or_zero(metrics.get("cache_creation_tokens"))
        context_input_tokens = _int_or_zero(metrics.get("context_input_tokens"))
        if context_input_tokens != input_tokens + cache_read_tokens + cache_creation_tokens:
            formula_mismatches += 1
        total_tokens = context_input_tokens + output_tokens
        generation_seconds = (total_time_ms or 0.0) / 1000.0
        effective_output_tps = output_tokens / generation_seconds if generation_seconds > 0 else None
        context_tokens_per_sec = context_input_tokens / generation_seconds if generation_seconds > 0 else None
        finished_epoch = utc_epoch(finished_at)
        if cutoff_epoch is not None and finished_epoch >= cutoff_epoch:
            continue
        working_directory = first["working_directory"]

        events.append(
            {
                "request_id": request_id,
                "message_id": str(message.get("message_id") or ""),
                "session_id": first["session_id"],
                "project_name": _project_name(working_directory),
                "working_directory": working_directory,
                "session_model": first["session_model"] or None,
                "generation_model": metadata.get("generation_model") or "(missing)",
                "finish_reason": metadata.get("finish_reason"),
                "started_at_utc": iso_utc(started_at),
                "finished_at_utc": iso_utc(finished_at),
                "finished_at_local": iso_local(finished_at),
                "finished_at_epoch": finished_epoch,
                "event_date_local": iso_local(finished_at)[:10],
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
                "cache_creation_tokens": cache_creation_tokens,
                "context_input_tokens": context_input_tokens,
                "total_tokens": total_tokens,
                "input_reported": int(metrics.get("input_tokens") is not None),
                "output_reported": int(metrics.get("output_tokens") is not None),
                "cache_read_reported": int(metrics.get("cache_read_tokens") is not None),
                "cache_creation_reported": int(metrics.get("cache_creation_tokens") is not None),
                "context_input_reported": int(metrics.get("context_input_tokens") is not None),
                "ttft_ms": _float_or_none(metrics.get("ttft_ms")),
                "total_time_ms": total_time_ms,
                "tpot_ms": _float_or_none(metrics.get("tpot_ms")),
                "reported_tokens_per_sec": _float_or_none(metrics.get("tokens_per_sec")),
                "effective_output_tps": effective_output_tps,
                "context_tokens_per_sec": context_tokens_per_sec,
                "cache_read_share": cache_read_tokens / context_input_tokens if context_input_tokens else None,
                "cache_creation_share": cache_creation_tokens / context_input_tokens if context_input_tokens else None,
                "rows_seen": len(copies),
                "first_row_id": first["row_id"],
                "first_node_id": first["node_id"],
                "usage_conflict": usage_conflict,
                "imported_at_utc": iso_utc(imported_at),
            }
        )

    events.sort(key=lambda row: (row["finished_at_epoch"], row["request_id"]))
    stat = os.stat(db_path)
    stats = {
        "rows_scanned": rows_scanned,
        "assistant_metric_rows": assistant_metric_rows,
        "unparsed_rows": unparsed_rows,
        "unique_generations": len(events),
        "duplicate_rows_removed": assistant_metric_rows - len(events),
        "usage_conflicts": usage_conflicts,
        "missing_started": missing_started,
        "formula_mismatches": formula_mismatches,
        "source_db_size": stat.st_size,
        "source_db_mtime_epoch": int(stat.st_mtime),
        "since_row_id": int(since_row_id or 0),
        "cutoff_epoch": cutoff_epoch,
    }
    return events, stats


_RATE_LIMIT_TEXT = "Reached free model rate limit"
_USAGE_QUOTA_TEXT = "usage quota has been exhausted"
_RATE_MESSAGE_RE = re.compile(r"Reached free model rate limit\..*?\(at \d{2}:\d{2} UTC\)\.")
_USAGE_QUOTA_RE = re.compile(r"Your (daily|weekly) usage quota has been exhausted\.")
# Only session_db persistence lines ("Saved N message nodes for session <slug>")
# name a conversation. Bare "session_id=" lines come from toolbox exec sessions
# (e.g. session_id=e98d4b or user-named shells like session_id=baseline-tests)
# and must never be used for conversation attribution.
_SESSION_RE = re.compile(r"for session\s+([A-Za-z0-9][A-Za-z0-9_-]*)")
_RESET_RE = re.compile(r"\(at (\d{2}):(\d{2}) UTC\)")
_TS_RE = re.compile(r"^(\S+)")
_ACP_FREE_MODEL_LIMIT_MARKER = "ACP: agent error (FreeModelLimit)"


def _iter_log_lines(path: Path) -> Iterable[tuple[int, str]]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                yield number, line
    else:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                yield number, line


def _normalized_rate_message(line: str) -> str:
    match = _RATE_MESSAGE_RE.search(line)
    if match:
        return match.group(0)
    start = line.find(_RATE_LIMIT_TEXT)
    if start >= 0:
        return line[start : start + 240].strip()
    return line.strip()[:240]


def _normalized_quota_message(line: str) -> str:
    match = _USAGE_QUOTA_RE.search(line)
    if match:
        return match.group(0)
    start = line.find(_USAGE_QUOTA_TEXT)
    if start >= 0:
        return line[start : start + 240].strip()
    return line.strip()[:240]


def _parse_reset(timestamp: datetime, line: str) -> datetime | None:
    match = _RESET_RE.search(line)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    reset = timestamp.replace(hour=hour, minute=minute, second=0, microsecond=0)
    # The displayed reset is minute-precision and the message is composed just
    # before the log write, so the reset minute can legitimately fall a few
    # seconds behind the hit timestamp when both share the same minute. Only
    # roll to the next day when the reset minute is clearly in the past;
    # otherwise keep the same-day minute instead of corrupting it by +24h.
    if reset < timestamp - timedelta(minutes=2):
        reset += timedelta(days=1)
    return reset


def _log_files(log_dir: Path) -> list[Path]:
    if not log_dir.exists():
        return []
    return sorted(
        path
        for path in log_dir.iterdir()
        if path.is_file() and (path.name.endswith(".log") or path.name.endswith(".log.gz"))
    )


def _scan_log_lines(path: Path, lines: Iterable[tuple[int, str]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan one ordered log-line stream for the two quota error families."""
    free_events: list[dict[str, Any]] = []
    quota_events: list[dict[str, Any]] = []
    pending: deque[dict[str, Any]] = deque()
    recent_session_id = None
    recent_session_line = -10_000

    for line_number, line in lines:
        session_match = _SESSION_RE.search(line)
        if session_match:
            recent_session_id = session_match.group(1)
            recent_session_line = line_number
            for event in pending:
                if event.get("session_id") is None:
                    event["session_id"] = recent_session_id
                    break
        for event in list(pending):
            event["_lines_left"] -= 1
            if event["_lines_left"] <= 0:
                pending.remove(event)

        is_free = _RATE_LIMIT_TEXT in line
        is_quota = _USAGE_QUOTA_TEXT in line
        if not (is_free or is_quota):
            continue
        ts_match = _TS_RE.search(line)
        timestamp = parse_iso_utc(ts_match.group(1) if ts_match else None)
        if timestamp is None:
            continue
        level = "ERROR" if " ERROR " in line else "WARN" if " WARN " in line else None
        direct_session = _SESSION_RE.search(line)
        session_id = direct_session.group(1) if direct_session else None
        if session_id is None and recent_session_id is not None and 0 <= line_number - recent_session_line <= 6:
            session_id = recent_session_id

        if is_free:
            if "Exhausted inference retries" in line:
                event_type = "retry_exhausted"
            elif "Transient inference error" in line:
                event_type = "retry_warning"
            elif _ACP_FREE_MODEL_LIMIT_MARKER in line:
                # New form (Devin CLI ~3000.18+): the limit is no longer retried
                # inside the agent control loop. It is delivered straight to the
                # conversation as an ACP session error tagged FreeModelLimit,
                # which the IDE renders as the in-conversation notice ending
                # with the "Switch to Free + Paid" pricing tail. One delivery is
                # logged per affected ACP session and each is typically mirrored
                # twice a few milliseconds apart by the translator.
                event_type = "acp_free_model_limit"
            elif "ACP: agent error" in line:
                event_type = "acp_error"
            elif "Sending error response" in line:
                event_type = "rpc_error"
            else:
                event_type = "log_match"
            message = _normalized_rate_message(line)
            reset_at = _parse_reset(timestamp, line)
            kind = "free_rate_limit"
            extra = {
                "reset_at_utc": iso_utc(reset_at),
                "reset_at_epoch": utc_epoch(reset_at) if reset_at else None,
                "reset_at_local": iso_local(reset_at) if reset_at else None,
            }
        else:
            if "Title generation failed" in line:
                event_type = "title_generation_error"
            elif "ACP: agent error" in line:
                event_type = "acp_error"
            elif "Sending error response" in line:
                event_type = "rpc_error"
            else:
                event_type = "log_match"
            message = _normalized_quota_message(line)
            quota_match = _USAGE_QUOTA_RE.search(line)
            kind = "paid_usage_quota"
            extra = {"quota_period": quota_match.group(1) if quota_match else "unknown"}

        digest = hashlib.sha256(
            f"{kind}|{path.name}|{line_number}|{iso_utc(timestamp)}|{event_type}|{message}".encode("utf-8")
        ).hexdigest()[:32]
        event = {
            "event_key": digest,
            "timestamp_utc": iso_utc(timestamp),
            "timestamp_epoch": utc_epoch(timestamp),
            "timestamp_local": iso_local(timestamp),
            "level": level,
            "event_type": event_type,
            "session_id": session_id,
            "message": message,
            "source_file": str(path),
            "line_number": line_number,
            "_lines_left": 6,
            **extra,
        }
        (free_events if is_free else quota_events).append(event)
        pending.append(event)
    return free_events, quota_events


def _finish_log_event_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for event in rows:
        event.pop("_lines_left", None)
        unique.setdefault(event["event_key"], event)
    return sorted(unique.values(), key=lambda row: (row["timestamp_epoch"], row["source_file"], row["line_number"]))


def extract_limit_events(log_dir: str | Path = DEFAULT_LOG_DIR) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan Devin CLI logs for free-rate-limit and paid-quota errors.

    The two error families are returned separately. Session attribution is an
    approximation based on a nearby session persistence line because neither
    error message itself carries a model or reliable structured session field.
    """
    log_dir = Path(log_dir)
    free_events: list[dict[str, Any]] = []
    quota_events: list[dict[str, Any]] = []

    for path in _log_files(log_dir):
        try:
            free, quota = _scan_log_lines(path, _iter_log_lines(path))
        except (OSError, gzip.BadGzipFile):
            continue
        free_events.extend(free)
        quota_events.extend(quota)

    return _finish_log_event_rows(free_events), _finish_log_event_rows(quota_events)


def _scan_plain_log_incremental(
    path: Path,
    start_offset: int,
    start_line_number: int,
    keep_positions: int = 12,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Scan complete lines in a plain log from an exact byte/line checkpoint.

    A trailing partial line is deliberately left for the next scan. Devin log
    writes are line-oriented, so this avoids persisting an event parsed from a
    half-written line while keeping line numbers stable across rotations.
    """
    positions: deque[tuple[int, int]] = deque(maxlen=max(1, int(keep_positions or 12)))
    end_offset = start_offset
    line_count = start_line_number - 1
    lines_scanned = 0

    def lines() -> Iterable[tuple[int, str]]:
        nonlocal end_offset, line_count, lines_scanned
        with path.open("rb") as handle:
            handle.seek(start_offset)
            number = start_line_number
            while True:
                line_start = handle.tell()
                raw = handle.readline()
                if not raw:
                    end_offset = line_start
                    break
                if not raw.endswith(b"\n"):
                    end_offset = line_start
                    break
                line_end = handle.tell()
                positions.append((number, line_start))
                end_offset = line_end
                line_count = number
                lines_scanned += 1
                yield number, raw.decode("utf-8", errors="replace")
                number += 1

    free, quota = _scan_log_lines(path, lines())
    return free, quota, {
        "offset": end_offset,
        "line_count": line_count,
        "positions": [[number, offset] for number, offset in positions],
        "lines_scanned": lines_scanned,
    }


def extract_limit_events_incremental(
    log_dir: str | Path = DEFAULT_LOG_DIR,
    previous_state: dict[str, Any] | None = None,
    overlap_lines: int = 12,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, int]]:
    """Scan only new or changed portions of Devin CLI logs.

    ``previous_state`` is local SQLite metadata, not a privacy-bearing report
    artifact. Unchanged files are skipped by size/mtime. Plain logs resume from
    an exact byte+line checkpoint with a small overlap so the six-line session
    attribution heuristic sees the same context as a full scan; compressed
    rotated logs are treated as immutable and are rescanned only if their file
    signature changes.
    """
    log_dir = Path(log_dir)
    prior_state = previous_state if isinstance(previous_state, dict) else {}
    prior_files = prior_state.get("files") if isinstance(prior_state.get("files"), dict) else {}
    files_state: dict[str, Any] = {}
    free_events: list[dict[str, Any]] = []
    quota_events: list[dict[str, Any]] = []
    stats = {
        "log_files_total": 0,
        "log_files_scanned": 0,
        "log_files_skipped": 0,
        "log_files_failed": 0,
        "log_lines_scanned": 0,
        "log_bytes_scanned": 0,
    }

    def counted(lines: Iterable[tuple[int, str]]) -> Iterable[tuple[int, str]]:
        for item in lines:
            stats["log_lines_scanned"] += 1
            yield item

    paths = _log_files(log_dir)
    stats["log_files_total"] = len(paths)
    for path in paths:
        name = path.name
        try:
            stat = path.stat()
        except OSError:
            stats["log_files_failed"] += 1
            continue
        prior = prior_files.get(name) if isinstance(prior_files.get(name), dict) else None
        try:
            unchanged = (
                prior is not None
                and prior.get("size") is not None
                and prior.get("mtime_ns") is not None
                and int(prior["size"]) == stat.st_size
                and int(prior["mtime_ns"]) == stat.st_mtime_ns
            )
        except (TypeError, ValueError):
            unchanged = False
        if unchanged:
            stats["log_files_skipped"] += 1
            files_state[name] = prior
            continue

        try:
            if path.suffix == ".gz":
                free, quota = _scan_log_lines(path, counted(_iter_log_lines(path)))
                entry = {
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "compressed": True,
                }
                scanned_bytes = stat.st_size
                scanned_lines = 0
            else:
                start_offset = 0
                start_line_number = 1
                if prior is not None and stat.st_size >= int(prior.get("offset") or 0):
                    positions = prior.get("positions") if isinstance(prior.get("positions"), list) else []
                    valid_positions = []
                    for item in positions:
                        if not isinstance(item, (list, tuple)) or len(item) != 2:
                            continue
                        try:
                            valid_positions.append((int(item[0]), int(item[1])))
                        except (TypeError, ValueError):
                            continue
                    if valid_positions:
                        start_line_number, start_offset = valid_positions[0]
                    else:
                        start_offset = int(prior.get("offset") or 0)
                        start_line_number = int(prior.get("line_count") or 0) + 1
                free, quota, scan_state = _scan_plain_log_incremental(
                    path,
                    start_offset,
                    start_line_number,
                    keep_positions=max(1, int(overlap_lines or 12)),
                )
                entry = {
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "compressed": False,
                    "offset": scan_state["offset"],
                    "line_count": scan_state["line_count"],
                    "positions": scan_state["positions"][-max(1, int(overlap_lines or 12)):],
                }
                scanned_bytes = max(0, stat.st_size - start_offset)
                scanned_lines = scan_state["lines_scanned"]
            files_state[name] = entry
            stats["log_files_scanned"] += 1
            stats["log_bytes_scanned"] += scanned_bytes
            stats["log_lines_scanned"] += scanned_lines
            free_events.extend(free)
            quota_events.extend(quota)
        except (OSError, gzip.BadGzipFile, UnicodeError, ValueError):
            stats["log_files_failed"] += 1
            continue

    new_state = dict(prior_state)
    new_state["version"] = 1
    new_state["files"] = files_state
    return _finish_log_event_rows(free_events), _finish_log_event_rows(quota_events), new_state, stats


def extract_rate_limit_events(log_dir: str | Path = DEFAULT_LOG_DIR) -> list[dict[str, Any]]:
    """Scan Devin CLI logs for free-model rate-limit errors only."""
    return extract_limit_events(log_dir)[0]


def extract_usage_quota_events(log_dir: str | Path = DEFAULT_LOG_DIR) -> list[dict[str, Any]]:
    """Scan Devin CLI logs for paid usage-quota exhaustion errors only."""
    return extract_limit_events(log_dir)[1]


def build_rate_limit_episodes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse repeated retry/ACP log lines into account-scoped rate-limit episodes."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        account_key = event.get("account_key") or f"device:{event.get('device_id') or 'unknown-device'}"
        if event.get("reset_at_epoch"):
            key = f"{account_key}|reset-{event['reset_at_epoch']}"
        else:
            key = f"{account_key}|unreset-{event['timestamp_epoch'] // 3600}"
        groups[key].append(event)

    episodes: list[dict[str, Any]] = []
    for key, items in groups.items():
        items.sort(key=lambda row: row["timestamp_epoch"])
        first, last = items[0], items[-1]
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        sessions = sorted({row["session_id"] for row in items if row.get("session_id")})
        devices = sorted({row["device_id"] for row in items if row.get("device_id")})
        account_keys = sorted({row["account_key"] for row in items if row.get("account_key")})
        sources = sorted({Path(row["source_file"]).name for row in items})
        episodes.append(
            {
                "episode_id": digest,
                "account_key": account_keys[0] if len(account_keys) == 1 else "unknown-account",
                "device_ids": ",".join(devices),
                "first_seen_utc": first["timestamp_utc"],
                "first_seen_epoch": first["timestamp_epoch"],
                "first_seen_local": first["timestamp_local"],
                "last_seen_utc": last["timestamp_utc"],
                "last_seen_epoch": last["timestamp_epoch"],
                "last_seen_local": last["timestamp_local"],
                "reset_at_utc": first.get("reset_at_utc"),
                "reset_at_epoch": first.get("reset_at_epoch"),
                "reset_at_local": first.get("reset_at_local"),
                "event_count": len(items),
                "session_ids": ",".join(sessions),
                "source_files": ",".join(sources),
                "message": first["message"],
            }
        )
    return sorted(episodes, key=lambda row: row["first_seen_epoch"])


def attribute_episode_sessions(
    episodes: list[dict[str, Any]],
    usage_rows: Iterable[dict[str, Any]],
    before_seconds: int = 300,
    after_seconds: int = 120,
) -> list[dict[str, Any]]:
    """Re-attribute episode session_ids from free-model generation activity.

    Since Devin CLI ~3000.18 the free-model rate limit is delivered as an ACP
    session error tagged FreeModelLimit and rendered as an in-conversation
    notice. Those log lines carry no conversation identifier, the limit itself
    is account/device scoped, and concurrent sessions interleave their
    session_db persistence lines, so proximity attribution is noise. The
    affected conversations are better approximated by sessions with free-model
    generation activity near the hit: generations finished within
    [hit - before_seconds, hit + after_seconds] or still in flight across the
    hit. The log-derived session set is kept only when no usage evidence
    exists, e.g. when a fresh conversation hits the limit on its first prompt.
    """
    from .analyze import billing_category

    free_rows = [
        row
        for row in usage_rows
        if row.get("session_id") and billing_category(row.get("generation_model")) == "free"
    ]
    output: list[dict[str, Any]] = []
    for original in episodes:
        episode = dict(original)
        hit = original.get("first_seen_epoch")
        if hit is None:
            output.append(episode)
            continue
        hit_epoch = int(hit)
        devices = {part for part in str(original.get("device_ids") or "").split(",") if part}
        account_key = original.get("account_key")
        active_sessions: set[str] = set()
        for row in free_rows:
            if devices and str(row.get("device_id") or "") not in devices:
                continue
            if account_key and account_key != "unknown-account" and row.get("account_key") not in {None, account_key}:
                continue
            finished = row.get("finished_at_epoch")
            if finished is None:
                continue
            finished = int(finished)
            if hit_epoch - before_seconds <= finished <= hit_epoch + after_seconds:
                active_sessions.add(str(row["session_id"]))
                continue
            total_time_ms = row.get("total_time_ms")
            if total_time_ms:
                started = finished - float(total_time_ms) / 1000.0
                if started <= hit_epoch <= finished:
                    active_sessions.add(str(row["session_id"]))
        if active_sessions:
            episode["session_ids"] = ",".join(sorted(active_sessions))
        output.append(episode)
    return output


def build_usage_quota_episodes(events: list[dict[str, Any]], gap_seconds: int = 900) -> list[dict[str, Any]]:
    """Collapse nearby paid-quota log lines into account-scoped hit episodes.

    Paid quota errors do not include a reset timestamp. The small time-gap rule
    is observational de-duplication only; it does not claim to know the server's
    daily/weekly quota boundary. Clustering is per account so simultaneous hits
    on different accounts/devices are not merged incorrectly.
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for event in sorted(events, key=lambda row: row["timestamp_epoch"]):
        account_key = event.get("account_key") or f"device:{event.get('device_id') or 'unknown-device'}"
        quota_period = event.get("quota_period") or "unknown"
        grouped[(account_key, quota_period)].append(event)

    episodes: list[dict[str, Any]] = []
    for (account_key, quota_period), account_events in grouped.items():
        clusters: list[list[dict[str, Any]]] = []
        for event in account_events:
            if clusters and event["timestamp_epoch"] - clusters[-1][-1]["timestamp_epoch"] <= gap_seconds:
                clusters[-1].append(event)
            else:
                clusters.append([event])

        for items in clusters:
            first, last = items[0], items[-1]
            digest = hashlib.sha256(
                f"paid-quota|{account_key}|{quota_period}|{first['timestamp_epoch']}|{last['timestamp_epoch']}|{len(items)}".encode("utf-8")
            ).hexdigest()[:24]
            sessions = sorted({row["session_id"] for row in items if row.get("session_id")})
            devices = sorted({row["device_id"] for row in items if row.get("device_id")})
            account_keys = sorted({row["account_key"] for row in items if row.get("account_key")})
            sources = sorted({Path(row["source_file"]).name for row in items})
            episodes.append(
                {
                    "episode_id": digest,
                    "account_key": account_keys[0] if len(account_keys) == 1 else "unknown-account",
                    "device_ids": ",".join(devices),
                    "quota_period": quota_period,
                    "first_seen_utc": first["timestamp_utc"],
                    "first_seen_epoch": first["timestamp_epoch"],
                    "first_seen_local": first["timestamp_local"],
                    "last_seen_utc": last["timestamp_utc"],
                    "last_seen_epoch": last["timestamp_epoch"],
                    "last_seen_local": last["timestamp_local"],
                    "event_count": len(items),
                    "session_ids": ",".join(sessions),
                    "source_files": ",".join(sources),
                    "message": first["message"],
                }
            )
    return sorted(episodes, key=lambda row: row["first_seen_epoch"])

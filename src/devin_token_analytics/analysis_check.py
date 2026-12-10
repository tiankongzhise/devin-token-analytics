"""Manual consistency check between the optimized and reference analysis engines."""

from __future__ import annotations

from datetime import datetime
import json
import sqlite3
import time
from typing import Any

from .analyze import analyze_database
from .analyze_fast import analyze_database_fast
from .timeutil import UTC, iso_utc

FLOAT_ABS_TOLERANCE = 1e-8
FLOAT_REL_TOLERANCE = 1e-9
MAX_REPORTED_MISMATCHES = 30


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numeric_equal(left: Any, right: Any) -> bool:
    if not (_is_number(left) and _is_number(right)):
        return False
    a = float(left)
    b = float(right)
    return abs(a - b) <= max(FLOAT_ABS_TOLERANCE, FLOAT_REL_TOLERANCE * max(abs(a), abs(b)))


def _preview(value: Any, limit: int = 180) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=repr)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _record_mismatch(
    mismatches: list[dict[str, str]],
    counter: dict[str, int],
    item: dict[str, str],
) -> None:
    counter["count"] += 1
    if len(mismatches) < MAX_REPORTED_MISMATCHES:
        mismatches.append(item)


def compare_analysis_values(
    reference: Any,
    optimized: Any,
    path: str = "",
    mismatches: list[dict[str, str]] | None = None,
    counter: dict[str, int] | None = None,
) -> list[dict[str, str]]:
    if mismatches is None:
        mismatches = []
    if counter is None:
        counter = {"count": 0}

    if _numeric_equal(reference, optimized):
        return mismatches
    if isinstance(reference, dict) and isinstance(optimized, dict):
        reference_keys = set(reference)
        optimized_keys = set(optimized)
        if reference_keys != optimized_keys:
            _record_mismatch(
                mismatches,
                counter,
                {
                    "path": path or "$",
                    "kind": "keys",
                    "python_value": _preview(sorted(reference_keys - optimized_keys)),
                    "optimized_value": _preview(sorted(optimized_keys - reference_keys)),
                },
            )
            return mismatches
        for key in sorted(reference):
            child = f"{path}.{key}" if path else str(key)
            compare_analysis_values(reference[key], optimized[key], child, mismatches, counter)
        return mismatches

    if isinstance(reference, list) and isinstance(optimized, list):
        if len(reference) != len(optimized):
            _record_mismatch(
                mismatches,
                counter,
                {
                    "path": path or "$",
                    "kind": "length",
                    "python_value": str(len(reference)),
                    "optimized_value": str(len(optimized)),
                },
            )
            return mismatches
        for index, (left, right) in enumerate(zip(reference, optimized)):
            compare_analysis_values(left, right, f"{path}[{index}]", mismatches, counter)
        return mismatches

    if type(reference) is not type(optimized) or reference != optimized:
        _record_mismatch(
            mismatches,
            counter,
            {
                "path": path or "$",
                "kind": "value",
                "python_value": _preview(reference),
                "optimized_value": _preview(optimized),
            },
        )
    return mismatches


def compare_analysis_results(
    reference_tables: dict[str, list[dict[str, Any]]],
    reference_context: dict[str, Any],
    optimized_tables: dict[str, list[dict[str, Any]]],
    optimized_context: dict[str, Any],
) -> dict[str, Any]:
    counter = {"count": 0}
    mismatches = compare_analysis_values(
        {"tables": reference_tables, "context": reference_context},
        {"tables": optimized_tables, "context": optimized_context},
        counter=counter,
    )
    return {
        "ok": counter["count"] == 0,
        "mismatch_count": counter["count"],
        "mismatches": mismatches,
        "mismatches_truncated": counter["count"] > len(mismatches),
    }


def run_analysis_check(conn: sqlite3.Connection) -> dict[str, Any]:
    """Run both engines at one fixed reference time and compare their outputs."""
    reference_epoch = int(time.time())
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN")
    try:
        started_python = time.perf_counter()
        reference_tables, reference_context = analyze_database(conn, reference_epoch=reference_epoch)
        python_ms = int((time.perf_counter() - started_python) * 1000)

        started_optimized = time.perf_counter()
        optimized_tables, optimized_context = analyze_database_fast(conn, reference_epoch=reference_epoch)
        optimized_ms = int((time.perf_counter() - started_optimized) * 1000)

        comparison = compare_analysis_results(
            reference_tables,
            reference_context,
            optimized_tables,
            optimized_context,
        )
    finally:
        if owns_transaction:
            conn.rollback()
    rows_by_table = {name: len(rows) for name, rows in optimized_tables.items()}
    consistent = comparison["ok"]
    return {
        "ok": True,
        "consistent": consistent,
        "status": "pass" if consistent else "mismatch",
        "message": "一致通过" if consistent else "不一致异常",
        "reference_engine": "python-reference",
        "optimized_engine": "sql-preaggregated-single-pass",
        "reference_epoch": reference_epoch,
        "checked_at_utc": iso_utc(datetime.now(UTC)),
        "tables_checked": len(rows_by_table),
        "rows_checked": sum(rows_by_table.values()),
        "rows_by_table": rows_by_table,
        "duration_ms": {
            "python_reference": python_ms,
            "optimized": optimized_ms,
        },
        "mismatch_count": comparison["mismatch_count"],
        "mismatches": comparison["mismatches"],
        "mismatches_truncated": comparison["mismatches_truncated"],
    }

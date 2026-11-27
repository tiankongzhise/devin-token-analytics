"""Selectable day/week/month period comparison logic."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Any


def pct_change(current: int | float | None, reference: int | float | None) -> float | None:
    if current is None or reference in (None, 0):
        return None
    return (current - reference) / reference * 100.0


def shift_months_clamped(day: date, months: int) -> tuple[date, bool]:
    index = day.year * 12 + day.month - 1 + months
    year, month0 = divmod(index, 12)
    month = month0 + 1
    last = calendar.monthrange(year, month)[1]
    clamped = day.day > last
    return date(year, month, min(day.day, last)), clamped


def shift_year_clamped(day: date, years: int) -> tuple[date, bool]:
    year = day.year + years
    try:
        return day.replace(year=year), False
    except ValueError:
        return day.replace(year=year, day=28), True


def iso_key(day: date) -> str:
    value = day.isocalendar()
    return f"{value.year}-W{value.week:02d}"


def parse_week_key(key: str) -> date:
    year_text, week_text = key.split("-W")
    return date.fromisocalendar(int(year_text), int(week_text), 1)


def reference_specs(period_type: str, key: str) -> list[dict[str, Any]]:
    """Return comparison references and transparent adjustment notes."""
    if period_type == "daily":
        day = date.fromisoformat(key)
        month_day, month_adjusted = shift_months_clamped(day, -1)
        year_day, year_adjusted = shift_year_clamped(day, -1)
        return [
            {"kind": "prev", "label": "环比：前一日", "key": (day - timedelta(days=1)).isoformat(), "note": ""},
            {"kind": "week_ago", "label": "上周同期：同星期", "key": (day - timedelta(days=7)).isoformat(), "note": ""},
            {"kind": "month_ago", "label": "上月同期：同日数", "key": month_day.isoformat(), "note": "上月无该日数，已改用上月最后一日" if month_adjusted else ""},
            {"kind": "year_ago", "label": "去年同期", "key": year_day.isoformat(), "note": "去年无2月29日，已改用2月28日" if year_adjusted else ""},
        ]
    if period_type == "weekly":
        start = parse_week_key(key)
        month_start, month_adjusted = shift_months_clamped(start, -1)
        month_key = iso_key(month_start)
        iso = start.isocalendar()
        year_adjusted = False
        try:
            year_start = date.fromisocalendar(iso.year - 1, iso.week, 1)
        except ValueError:
            year_start = date.fromisocalendar(iso.year - 1, 52, 1)
            year_adjusted = True
        return [
            {"kind": "prev", "label": "环比：前一周", "key": iso_key(start - timedelta(days=7)), "note": ""},
            {"kind": "month_ago", "label": "上月同期：周起点前移一个自然月所在周", "key": month_key, "note": "上月对应日不存在，已用上月最后一日所在周" if month_adjusted else ""},
            {"kind": "year_ago", "label": "去年同期：同 ISO 周", "key": iso_key(year_start), "note": "去年无该 ISO 周，已改用去年第52周" if year_adjusted else ""},
        ]
    if period_type == "monthly":
        year_text, month_text = key.split("-")
        year, month = int(year_text), int(month_text)
        prev_index = year * 12 + month - 2
        py, pm0 = divmod(prev_index, 12)
        return [
            {"kind": "prev", "label": "环比：前一月", "key": f"{py}-{pm0 + 1:02d}", "note": ""},
            {"kind": "year_ago", "label": "去年同期：同月份", "key": f"{year - 1}-{month:02d}", "note": ""},
        ]
    raise ValueError(f"unsupported period type: {period_type}")


def metric_payload(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    keys = [
        "period_key", "period_start_local", "period_end_local", "generations", "input_tokens",
        "output_tokens", "cache_read_tokens", "cache_creation_tokens", "context_input_tokens",
        "total_tokens", "cache_read_share", "is_partial",
    ]
    return {key: row.get(key) for key in keys}


def compare_period(rows: list[dict[str, Any]], period_type: str, key: str) -> dict[str, Any]:
    lookup = {row["period_key"]: row for row in rows}
    current = lookup.get(key)
    comparisons = []
    for spec in reference_specs(period_type, key):
        ref = lookup.get(spec["key"])
        comparisons.append({
            **spec,
            "row": metric_payload(ref),
            "available": ref is not None,
            "outside_imported_range": ref is None,
            "change_pct": pct_change(current.get("total_tokens") if current else None, ref.get("total_tokens") if ref else None),
        })
    return {
        "period_type": period_type,
        "period_key": key,
        "current": metric_payload(current),
        "available": current is not None,
        "comparisons": comparisons,
    }

"""Aggregation and comparative analysis for Devin token usage."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import sqlite3
from typing import Any, Callable, Iterable

from .db import rows as db_rows
from .timeutil import (
    epoch_to_local,
    floor_epoch,
    format_local_from_epoch,
    local_day_start_epoch,
    local_tz,
    month_start,
    week_start,
    add_months,
)

TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "context_input_tokens",
    "total_tokens",
)


def _num(value: Any) -> float:
    return float(value or 0)


def _int(value: Any) -> int:
    return int(value or 0)


def _round(value: float | None, digits: int = 6) -> float | None:
    return round(value, digits) if value is not None else None


def _pct_change(current: int | float | None, previous: int | float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return (current - previous) / previous * 100.0


def percentile(values: Iterable[float], pct: float) -> float | None:
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    rank = (len(vals) - 1) * pct / 100.0
    low = int(rank)
    high = min(low + 1, len(vals) - 1)
    fraction = rank - low
    return vals[low] * (1 - fraction) + vals[high] * fraction


def aggregate_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate token usage using the accounting definitions documented in README.

    total_tokens means context_input_tokens + output_tokens. Since
    context_input_tokens already includes uncached input, cache reads and cache
    writes, this measures total model-side token processing without inventing a
    vendor billing weight.
    """
    sums = {field: sum(_int(row.get(field)) for row in events) for field in TOKEN_FIELDS}
    generation_seconds = sum(_num(row.get("total_time_ms")) / 1000.0 for row in events)
    epochs = [_int(row.get("finished_at_epoch")) for row in events]
    durations = [_num(row.get("total_time_ms")) for row in events if row.get("total_time_ms") is not None]
    ttfts = [_num(row.get("ttft_ms")) for row in events if row.get("ttft_ms") is not None]
    output_tps = [
        _int(row.get("output_tokens")) / (_num(row.get("total_time_ms")) / 1000.0)
        for row in events
        if _num(row.get("total_time_ms")) > 0
    ]
    context = sums["context_input_tokens"]
    total = sums["total_tokens"]
    result: dict[str, Any] = {
        "generations": len(events),
        "sessions": len({(row.get("device_id"), row.get("session_id")) for row in events}),
        "projects": len({row.get("project_name") for row in events}),
        "devices": len({row.get("device_id") for row in events}),
        "accounts": len({row.get("account_key") for row in events}),
        "input_reported_generations": sum(_int(row.get("input_reported")) for row in events),
        "output_reported_generations": sum(_int(row.get("output_reported")) for row in events),
        "cache_read_reported_generations": sum(_int(row.get("cache_read_reported")) for row in events),
        "cache_creation_reported_generations": sum(_int(row.get("cache_creation_reported")) for row in events),
        "context_input_reported_generations": sum(_int(row.get("context_input_reported")) for row in events),
        **sums,
        "cache_read_share": sums["cache_read_tokens"] / context if context else None,
        "cache_creation_share": sums["cache_creation_tokens"] / context if context else None,
        "uncached_input_share": sums["input_tokens"] / context if context else None,
        "output_share": sums["output_tokens"] / total if total else None,
        "generation_seconds": generation_seconds,
        "wall_span_seconds": max(epochs) - min(epochs) if epochs else 0,
        "avg_output_tps": sums["output_tokens"] / generation_seconds if generation_seconds else None,
        "median_output_tps": percentile(output_tps, 50),
        "p95_output_tps": percentile(output_tps, 95),
        "avg_total_time_ms": sum(durations) / len(durations) if durations else None,
        "p50_total_time_ms": percentile(durations, 50),
        "p95_total_time_ms": percentile(durations, 95),
        "avg_ttft_ms": sum(ttfts) / len(ttfts) if ttfts else None,
        "first_finished_at_local": format_local_from_epoch(min(epochs)) if epochs else None,
        "last_finished_at_local": format_local_from_epoch(max(epochs)) if epochs else None,
    }
    for key, value in list(result.items()):
        if isinstance(value, float):
            result[key] = _round(value)
    return result


def billing_category(generation_model: Any) -> str:
    """Classify the billing/limit system implied by the concrete generation model.

    Devin does not persist a server-side billing category in local metrics, so
    this is an explicit model-family heuristic. SWE generations are treated as
    free-model usage; Claude generations are treated as paid usage-quota
    consumption. Internal/unknown models are kept out of both limit analyses.
    """
    model = str(generation_model or "").lower()
    if model.startswith("swe-"):
        return "free"
    if model.startswith("claude-"):
        return "paid"
    if model == "compactor":
        return "internal"
    return "unknown"


def filter_events(
    events: list[dict[str, Any]],
    start_epoch: int | None = None,
    end_epoch: int | None = None,
    model_filter: str | None = None,
    account_key: str | None = None,
    device_id: str | None = None,
) -> list[dict[str, Any]]:
    def matches(row: dict[str, Any]) -> bool:
        epoch = _int(row.get("finished_at_epoch"))
        if start_epoch is not None and epoch < start_epoch:
            return False
        if end_epoch is not None and epoch >= end_epoch:
            return False
        if account_key is not None and (row.get("account_key") or "unknown-account") != account_key:
            return False
        if device_id is not None and (row.get("device_id") or "unknown-device") != device_id:
            return False
        if model_filter and model_filter.startswith("billing:"):
            return billing_category(row.get("generation_model")) == model_filter.removeprefix("billing:")
        if model_filter == "swe-2-family":
            return str(row.get("generation_model") or "").startswith("swe-2")
        if model_filter and row.get("generation_model") != model_filter:
            return False
        return True

    return [row for row in events if matches(row)]


def choose_target_episode(episodes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Choose the first limit episode on the most recent day that had a limit.

    Core "首次限额" scopes must remain anchored to the first hit of the day,
    even when a later post-reset hit exists on the same date.
    """
    if not episodes:
        return None
    latest = max(episodes, key=lambda row: _int(row.get("first_seen_epoch")))
    latest_day = epoch_to_local(_int(latest.get("first_seen_epoch"))).date()
    same_day = [
        row for row in episodes
        if epoch_to_local(_int(row.get("first_seen_epoch"))).date() == latest_day
    ]
    return min(same_day, key=lambda row: _int(row.get("first_seen_epoch")))


def build_scope_definitions(
    events: list[dict[str, Any]],
    episodes: list[dict[str, Any]],
    reference_epoch: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build current-day and limit-anchored analysis windows.

    Current-day scopes are anchored to the host's present local date. Limit
    scopes intentionally remain anchored to the most recent day that had a
    free-limit episode; when no limit happens today those are different dates.
    """
    target = choose_target_episode(episodes)
    if target:
        limit_epoch = _int(target["first_seen_epoch"])
    elif events:
        limit_epoch = max(_int(row.get("finished_at_epoch")) for row in events)
    else:
        limit_epoch = int(datetime.now().timestamp())

    current_epoch = int(reference_epoch if reference_epoch is not None else datetime.now().timestamp())
    current_day = epoch_to_local(current_epoch).date()
    current_day_start = local_day_start_epoch(current_day)
    current_next_day = local_day_start_epoch(current_day + timedelta(days=1))
    limit_day = epoch_to_local(limit_epoch).date()
    day_start = local_day_start_epoch(limit_day)
    next_day = local_day_start_epoch(limit_day + timedelta(days=1))
    trailing_start = limit_epoch - 24 * 3600
    # End is one second after the first logged limit because usage rows are
    # stored at integer-second resolution and the window is normally half-open.
    limit_end = limit_epoch + 1

    base = [
        (
            "current_day_all",
            "今天（自然日，全部模型）",
            None,
            current_day_start,
            current_next_day,
        ),
        (
            "current_day_free",
            "今天（自然日，免费 SWE 系列）",
            "billing:free",
            current_day_start,
            current_next_day,
        ),
        (
            "current_day_paid",
            "今天（自然日，付费 Claude 系列）",
            "billing:paid",
            current_day_start,
            current_next_day,
        ),
        (
            "current_day_swe_2_1_max",
            "今天（自然日，swe-2-1-max）",
            "swe-2-1-max",
            current_day_start,
            current_next_day,
        ),
        (
            "today_through_limit_all",
            "限额日截至首次免费限额（全部免费模型）",
            "billing:free",
            day_start,
            limit_end,
        ),
        (
            "today_through_limit_swe_2_1_max",
            "限额日截至首次免费限额（swe-2-1-max）",
            "swe-2-1-max",
            day_start,
            limit_end,
        ),
        (
            "trailing_24h_to_limit_all",
            "首次免费限额前最近 24 小时（全部免费模型）",
            "billing:free",
            trailing_start,
            limit_end,
        ),
        (
            "trailing_24h_to_limit_swe_2_1_max",
            "首次免费限额前最近 24 小时（swe-2-1-max）",
            "swe-2-1-max",
            trailing_start,
            limit_end,
        ),
        (
            "today_full_all",
            "限额日全量已导入（全部免费模型）",
            "billing:free",
            day_start,
            next_day,
        ),
        (
            "today_full_swe_2_1_max",
            "限额日全量已导入（swe-2-1-max）",
            "swe-2-1-max",
            day_start,
            next_day,
        ),
        ("all_history_all", "全部已导入历史（全部模型）", None, None, None),
        ("all_history_free", "全部已导入历史（免费 SWE 系列）", "billing:free", None, None),
        ("all_history_paid", "全部已导入历史（付费 Claude 系列）", "billing:paid", None, None),
        (
            "all_history_swe_2_1_max",
            "全部已导入历史（swe-2-1-max）",
            "swe-2-1-max",
            None,
            None,
        ),
    ]
    scopes = [
        {
            "scope": scope,
            "label": label,
            "model_filter": model_filter,
            "start_epoch": start,
            "end_epoch": end,
            "start_local": format_local_from_epoch(start),
            "end_local": format_local_from_epoch(end),
        }
        for scope, label, model_filter, start, end in base
    ]

    context: dict[str, Any] = {
        "target_episode": target,
        "limit_epoch": limit_epoch,
        "current_day": current_day.isoformat(),
        "current_day_start_epoch": current_day_start,
        "current_day_end_epoch": current_next_day,
    }
    if target:
        session_ids = set((target.get("session_ids") or "").split(","))
        target_account = target.get("account_key") or None
        before = [
            row
            for row in events
            if _int(row.get("finished_at_epoch")) <= limit_epoch
            and billing_category(row.get("generation_model")) == "free"
            and (target_account is None or (row.get("account_key") or "unknown-account") == target_account)
        ]
        same_session = [row for row in before if row.get("session_id") in session_ids]
        context["last_success_same_session"] = max(
            same_session, key=lambda row: _int(row.get("finished_at_epoch")), default=None
        )
        context["last_success_any_session"] = max(
            before, key=lambda row: _int(row.get("finished_at_epoch")), default=None
        )
    return scopes, context


def summarize_scopes(events: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for scope in scopes:
        selected = filter_events(events, scope["start_epoch"], scope["end_epoch"], scope["model_filter"])
        output.append({**scope, **aggregate_events(selected)})
    return output


def summarize_grouped(
    events: list[dict[str, Any]],
    scopes: list[dict[str, Any]],
    key_func: Callable[[dict[str, Any]], str],
    extra_func: Callable[[str, list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    output = []
    for scope in scopes:
        selected = filter_events(events, scope["start_epoch"], scope["end_epoch"], scope["model_filter"])
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in selected:
            groups[key_func(row)].append(row)
        for key, items in sorted(groups.items()):
            row = {"scope": scope["scope"], **aggregate_events(items)}
            if extra_func:
                row.update(extra_func(key, items))
            output.append(row)
    return output


def _project_peaks(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    buckets: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in events:
        buckets[(row.get("project_name") or "(unknown)", floor_epoch(_int(row.get("finished_at_epoch")), 60))].append(row)
    peaks: dict[str, dict[str, Any]] = {}
    for (project, bucket), items in buckets.items():
        total = sum(_int(row.get("total_tokens")) for row in items) / 60.0
        output = sum(_int(row.get("output_tokens")) for row in items) / 60.0
        current = peaks.get(project)
        if current is None or total > current["peak_minute_total_tps"]:
            peaks[project] = {
                "peak_minute_local": format_local_from_epoch(bucket),
                "peak_minute_total_tps": _round(total),
                "peak_minute_output_tps": _round(output),
            }
    return peaks


def summarize_projects(events: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for scope in scopes:
        selected = filter_events(events, scope["start_epoch"], scope["end_epoch"], scope["model_filter"])
        by_project: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in selected:
            by_project[row.get("project_name") or "(unknown)"].append(row)
        peaks = _project_peaks(selected)
        for project, items in sorted(by_project.items()):
            output.append(
                {
                    "scope": scope["scope"],
                    "project_name": project,
                    "working_directory": items[0].get("working_directory") or "",
                    **(peaks.get(project) or {}),
                    **aggregate_events(items),
                }
            )
    return output


def summarize_sessions(events: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def extra(composite: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        first = items[0]
        return {
            "session_id": first.get("session_id") or "(unknown)",
            "device_id": first.get("device_id") or "unknown-device",
            "account_key": first.get("account_key") or "unknown-account",
            "project_name": first.get("project_name") or "(unknown)",
            "working_directory": first.get("working_directory") or "",
            "models": ",".join(sorted({str(row.get("generation_model") or "(missing)") for row in items})),
        }

    return summarize_grouped(
        events,
        scopes,
        lambda row: f"{row.get('device_id') or 'unknown-device'}|{row.get('session_id') or '(unknown)'}",
        extra,
    )


def summarize_devices(
    events: list[dict[str, Any]],
    scopes: list[dict[str, Any]],
    device_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    labels = {row.get("device_id"): row for row in device_rows}

    def extra(device_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        meta = labels.get(device_id, {})
        return {
            "device_id": device_id,
            "device_label": meta.get("device_label") or device_id,
            "hostname": meta.get("hostname"),
        }

    return summarize_grouped(events, scopes, lambda row: row.get("device_id") or "unknown-device", extra)


def summarize_accounts(
    events: list[dict[str, Any]],
    scopes: list[dict[str, Any]],
    account_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    labels = {row.get("account_key"): row for row in account_rows}

    def extra(account_key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        meta = labels.get(account_key, {})
        return {
            "account_key": account_key,
            "account_label": meta.get("account_label") or account_key,
            "user_id": meta.get("user_id"),
            "org_id": meta.get("org_id"),
        }

    return summarize_grouped(events, scopes, lambda row: row.get("account_key") or "unknown-account", extra)


def summarize_device_accounts(
    events: list[dict[str, Any]],
    scopes: list[dict[str, Any]],
    device_rows: list[dict[str, Any]],
    account_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    devices = {row.get("device_id"): row for row in device_rows}
    accounts = {row.get("account_key"): row for row in account_rows}

    def extra(composite: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        first = items[0]
        device_id = first.get("device_id") or "unknown-device"
        account_key = first.get("account_key") or "unknown-account"
        return {
            "device_id": device_id,
            "device_label": devices.get(device_id, {}).get("device_label") or device_id,
            "account_key": account_key,
            "account_label": accounts.get(account_key, {}).get("account_label") or account_key,
        }

    return summarize_grouped(
        events,
        scopes,
        lambda row: f"{row.get('device_id') or 'unknown-device'}|{row.get('account_key') or 'unknown-account'}",
        extra,
    )


def summarize_models(events: list[dict[str, Any]], scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return summarize_grouped(
        events,
        scopes,
        lambda row: row.get("generation_model") or "(missing)",
        lambda model, items: {"generation_model": model},
    )


def _period_key(epoch: int, frequency: str) -> tuple[str, date]:
    local = epoch_to_local(epoch).date()
    if frequency == "daily":
        return local.isoformat(), local
    if frequency == "weekly":
        start = week_start(local)
        iso = start.isocalendar()
        return f"{iso.year}-W{iso.week:02d}", start
    if frequency == "monthly":
        start = month_start(local)
        return f"{start.year}-{start.month:02d}", start
    raise ValueError(f"unsupported frequency: {frequency}")


def _period_bounds(start_day: date, frequency: str) -> tuple[date, date]:
    if frequency == "daily":
        return start_day, start_day + timedelta(days=1)
    if frequency == "weekly":
        return start_day, start_day + timedelta(days=7)
    if frequency == "monthly":
        return start_day, add_months(start_day, 1)
    raise ValueError(f"unsupported frequency: {frequency}")


def _period_sequence(first: date, last: date, frequency: str) -> list[tuple[str, date]]:
    if frequency == "daily":
        start = first
        end = last
        step = timedelta(days=1)
    elif frequency == "weekly":
        start = week_start(first)
        end = week_start(last)
        step = timedelta(days=7)
    elif frequency == "monthly":
        start = month_start(first)
        end = month_start(last)
        step = None
    else:
        raise ValueError(f"unsupported frequency: {frequency}")

    result = []
    current = start
    while current <= end:
        key_day = current
        if frequency == "daily":
            key = key_day.isoformat()
        elif frequency == "weekly":
            iso = key_day.isocalendar()
            key = f"{iso.year}-W{iso.week:02d}"
        else:
            key = f"{key_day.year}-{key_day.month:02d}"
        result.append((key, key_day))
        if frequency == "monthly":
            current = add_months(current, 1)
        else:
            current = current + step
    return result


def build_period_usage(events: list[dict[str, Any]], frequency: str) -> list[dict[str, Any]]:
    if not events:
        return []
    first_day = epoch_to_local(min(_int(row.get("finished_at_epoch")) for row in events)).date()
    last_day = epoch_to_local(max(_int(row.get("finished_at_epoch")) for row in events)).date()
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    start_days: dict[str, date] = {}
    for row in events:
        key, start_day = _period_key(_int(row.get("finished_at_epoch")), frequency)
        grouped[key].append(row)
        start_days[key] = start_day

    output = []
    sequence = _period_sequence(first_day, last_day, frequency)
    for index, (key, start_day) in enumerate(sequence):
        end_day = start_day
        _, end_day = _period_bounds(start_day, frequency)
        start_epoch = local_day_start_epoch(start_day)
        end_epoch = local_day_start_epoch(end_day)
        metrics = aggregate_events(grouped.get(key, []))
        output.append(
            {
                "period_key": key,
                "period_start_local": start_day.isoformat(),
                "period_end_local": end_day.isoformat(),
                "period_start_epoch": start_epoch,
                "period_end_epoch": end_epoch,
                # Boundary periods are partially observable because imported
                # history starts mid-stream and the latest period is still open.
                "is_partial": int(index == 0 or index == len(sequence) - 1),
                **metrics,
            }
        )
    return output


def build_bucket_usage(events: list[dict[str, Any]], width_seconds: int, by_project: bool = False) -> list[dict[str, Any]]:
    groups: dict[tuple[str | None, int], list[dict[str, Any]]] = defaultdict(list)
    for row in events:
        bucket = floor_epoch(_int(row.get("finished_at_epoch")), width_seconds)
        project = (row.get("project_name") or "(unknown)") if by_project else None
        groups[(project, bucket)].append(row)

    output = []
    for (project, bucket), items in sorted(groups.items(), key=lambda item: (item[0][1], item[0][0] or "")):
        local = epoch_to_local(bucket)
        key_format = "%Y-%m-%d %H:%M" if width_seconds == 60 else "%Y-%m-%d %H:00"
        metrics = aggregate_events(items)
        rates = {
            "input_tokens_per_sec": metrics["input_tokens"] / width_seconds,
            "output_tokens_per_sec": metrics["output_tokens"] / width_seconds,
            "cache_read_tokens_per_sec": metrics["cache_read_tokens"] / width_seconds,
            "cache_creation_tokens_per_sec": metrics["cache_creation_tokens"] / width_seconds,
            "context_tokens_per_sec": metrics["context_input_tokens"] / width_seconds,
            "total_tokens_per_sec": metrics["total_tokens"] / width_seconds,
        }
        rates = {key: _round(value) for key, value in rates.items()}
        row = {
            "bucket_epoch": bucket,
            "bucket_local": local.isoformat(timespec="seconds"),
            **rates,
            **metrics,
        }
        if width_seconds == 60:
            row["minute_key"] = local.strftime(key_format)
        else:
            row["hour_key"] = local.strftime(key_format)
        if by_project:
            row["project_name"] = project
        output.append(row)
    return output


def _previous_day(day: date, years: int = 0, weeks: int = 0) -> date:
    if years:
        try:
            day = day.replace(year=day.year - years)
        except ValueError:
            # Feb 29 -> Feb 28 in non-leap years.
            day = day.replace(year=day.year - years, day=28)
    return day - timedelta(weeks=weeks)


def build_period_comparisons(
    daily: list[dict[str, Any]],
    weekly: list[dict[str, Any]],
    monthly: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []

    def base_row(period_type: str, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "period_type": period_type,
            "period_key": row["period_key"],
            "period_start_local": row["period_start_local"],
            "period_end_local": row["period_end_local"],
            "generations": row["generations"],
            "total_tokens": row["total_tokens"],
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "cache_read_tokens": row["cache_read_tokens"],
            "cache_creation_tokens": row["cache_creation_tokens"],
            "context_input_tokens": row["context_input_tokens"],
            "is_partial": row["is_partial"],
        }

    def add_lookup_fields(out: dict[str, Any], lookup: dict[str, dict[str, Any]], prev_key: str | None, week_key: str | None, year_key: str | None) -> None:
        for prefix, key in (("prev", prev_key), ("week_ago", week_key), ("year_ago", year_key)):
            reference = lookup.get(key) if key else None
            reference_total = reference.get("total_tokens") if reference else None
            out[f"{prefix}_period_key"] = key if reference else None
            out[f"{prefix}_total_tokens"] = reference_total
            out[f"{prefix}_change_pct"] = _round(_pct_change(out["total_tokens"], reference_total))

    daily_lookup = {row["period_key"]: row for row in daily}
    for row in daily:
        day = date.fromisoformat(row["period_key"])
        out = base_row("daily", row)
        prev = (day - timedelta(days=1)).isoformat()
        week = _previous_day(day, weeks=1).isoformat()
        year = _previous_day(day, years=1).isoformat()
        add_lookup_fields(out, daily_lookup, prev, week, year)
        output.append(out)

    weekly_lookup = {row["period_key"]: row for row in weekly}
    for index, row in enumerate(weekly):
        out = base_row("weekly", row)
        prev_key = weekly[index - 1]["period_key"] if index else None
        year = row["period_key"]
        try:
            year_part, week_part = year.split("-W")
            year = f"{int(year_part) - 1}-W{int(week_part):02d}"
        except (ValueError, AttributeError):
            year = None
        add_lookup_fields(out, weekly_lookup, prev_key, None, year)
        output.append(out)

    monthly_lookup = {row["period_key"]: row for row in monthly}
    for index, row in enumerate(monthly):
        out = base_row("monthly", row)
        prev_key = monthly[index - 1]["period_key"] if index else None
        try:
            year_part, month_part = row["period_key"].split("-")
            year = f"{int(year_part) - 1}-{int(month_part):02d}"
        except (ValueError, AttributeError):
            year = None
        add_lookup_fields(out, monthly_lookup, prev_key, None, year)
        output.append(out)

    return output


def _window_metric_fields(metrics: dict[str, Any], prefix: str) -> dict[str, Any]:
    return {
        f"{prefix}_generations": metrics.get("generations", 0),
        f"{prefix}_input_tokens": metrics.get("input_tokens", 0),
        f"{prefix}_output_tokens": metrics.get("output_tokens", 0),
        f"{prefix}_cache_read_tokens": metrics.get("cache_read_tokens", 0),
        f"{prefix}_cache_creation_tokens": metrics.get("cache_creation_tokens", 0),
        f"{prefix}_context_input_tokens": metrics.get("context_input_tokens", 0),
        f"{prefix}_total_tokens": metrics.get("total_tokens", 0),
        f"{prefix}_cache_creation_reported_generations": metrics.get("cache_creation_reported_generations", 0),
    }


def build_rate_limit_recovery(
    events: list[dict[str, Any]],
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compare consecutive limit episodes and estimate post-reset sustainable usage.

    The estimate assumes the reset time in the first error restored usable free
    capacity and that completed generation tokens between that reset and the
    next hit approximate the capacity consumed. It is an observed-equivalent
    rate, not a vendor-published quota recovery rate.
    """
    by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in episodes:
        by_account[episode.get("account_key") or "unknown-account"].append(episode)
    pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for account_key, account_episodes in sorted(by_account.items()):
        ordered = sorted(account_episodes, key=lambda row: _int(row.get("first_seen_epoch")))
        for index, first in enumerate(ordered[:-1]):
            pairs.append((account_key, first, ordered[index + 1]))

    output: list[dict[str, Any]] = []
    for account_key, first, second in pairs:
        first_hit = _int(first.get("first_seen_epoch"))
        second_hit = _int(second.get("first_seen_epoch"))
        reset_epoch = first.get("reset_at_epoch")
        reset_epoch = _int(reset_epoch) if reset_epoch is not None else None
        hit_minutes = (second_hit - first_hit) / 60.0 if second_hit >= first_hit else None
        recovery_minutes = (
            (second_hit - reset_epoch) / 60.0
            if reset_epoch is not None and second_hit >= reset_epoch
            else None
        )
        pair_key = f"{first.get('episode_id')}->{second.get('episode_id')}"
        for model_scope, model_filter in (("free_models", "billing:free"), ("swe-2-1-max", "swe-2-1-max")):
            hit_events = filter_events(events, first_hit, second_hit, model_filter, account_key=account_key)
            window_events = (
                filter_events(events, reset_epoch, second_hit, model_filter, account_key=account_key)
                if reset_epoch is not None
                else []
            )
            hit_metrics = aggregate_events(hit_events)
            window_metrics = aggregate_events(window_events)
            recovery_hours = recovery_minutes / 60.0 if recovery_minutes else None

            def per_hour(field: str) -> float | None:
                if not recovery_hours:
                    return None
                return _round(window_metrics.get(field, 0) / recovery_hours)

            output.append(
                {
                    "pair_model_key": f"{account_key}|{pair_key}|{model_scope}",
                    "pair_key": pair_key,
                    "account_key": account_key,
                    "model_scope": model_scope,
                    "first_episode_id": first.get("episode_id"),
                    "second_episode_id": second.get("episode_id"),
                    "first_hit_utc": first.get("first_seen_utc"),
                    "first_hit_epoch": first_hit,
                    "first_hit_local": first.get("first_seen_local"),
                    "first_reset_utc": first.get("reset_at_utc"),
                    "first_reset_epoch": reset_epoch,
                    "first_reset_local": first.get("reset_at_local"),
                    "second_hit_utc": second.get("first_seen_utc"),
                    "second_hit_epoch": second_hit,
                    "second_hit_local": second.get("first_seen_local"),
                    "hit_to_hit_minutes": _round(hit_minutes, 3) if hit_minutes is not None else None,
                    "reset_to_second_hit_minutes": _round(recovery_minutes, 3) if recovery_minutes is not None else None,
                    **_window_metric_fields(window_metrics, "window"),
                    **_window_metric_fields(hit_metrics, "hit_window"),
                    "estimated_recovery_input_tokens_per_hour": per_hour("input_tokens"),
                    "estimated_recovery_output_tokens_per_hour": per_hour("output_tokens"),
                    "estimated_recovery_cache_read_tokens_per_hour": per_hour("cache_read_tokens"),
                    "estimated_recovery_cache_creation_tokens_per_hour": per_hour("cache_creation_tokens"),
                    "estimated_recovery_context_input_tokens_per_hour": per_hour("context_input_tokens"),
                    "estimated_recovery_total_tokens_per_hour": per_hour("total_tokens"),
                }
            )

    # Sliding smoothing: aggregate up to the current and previous two recovery
    # pairs. Longer windows naturally receive more weight because token totals
    # and hours are summed before dividing, reducing noise from very short windows.
    by_scope: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in output:
        by_scope[(row.get("account_key") or "unknown-account", row["model_scope"])].append(row)
    for rows in by_scope.values():
        rows.sort(key=lambda row: _int(row.get("second_hit_epoch")))
        for index, row in enumerate(rows):
            window = rows[max(0, index - 2):index + 1]
            hours = sum(max(0.0, (_num(item.get("second_hit_epoch")) - _num(item.get("first_reset_epoch"))) / 3600.0) for item in window if item.get("first_reset_epoch") is not None)
            row["smoothing_pair_count"] = len(window)
            row["smoothing_hours"] = _round(hours)
            row["smoothing_method"] = "trailing_sum_max_3_pairs"
            row["smoothed_recovery_total_tokens_per_hour"] = (
                _round(sum(_num(item.get("window_total_tokens")) for item in window) / hours) if hours else None
            )
            row["smoothed_recovery_output_tokens_per_hour"] = (
                _round(sum(_num(item.get("window_output_tokens")) for item in window) / hours) if hours else None
            )
    return output


def build_rate_limit_windows(events: list[dict[str, Any]], episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Measure free-model usage at each free-rate-limit hit.

    Paid Claude usage is intentionally excluded because paid usage quota and
    free model rate limits are independent limit systems.
    """
    output=[]
    for ep in sorted(episodes, key=lambda row:_int(row.get('first_seen_epoch'))):
        hit=_int(ep.get('first_seen_epoch'))
        account_key=ep.get('account_key') or 'unknown-account'
        rolling=aggregate_events(filter_events(events,hit-86400,hit+1,"billing:free",account_key=account_key))
        day=epoch_to_local(hit).date()
        day_start=local_day_start_epoch(day)
        calendar=aggregate_events(filter_events(events,day_start,hit+1,"billing:free",account_key=account_key))
        reset_epoch=ep.get('reset_at_epoch')
        reset_minute=epoch_to_local(_int(reset_epoch)).minute if reset_epoch else None
        row={
            'episode_id':ep.get('episode_id'),'account_key':account_key,'hit_utc':ep.get('first_seen_utc'),
            'hit_epoch':hit,'hit_local':ep.get('first_seen_local'),
            'reset_minute_of_hour':reset_minute,
        }
        for prefix,metrics in (('rolling24',rolling),('calendar_day',calendar)):
            row.update({
                f'{prefix}_generations':metrics['generations'],
                f'{prefix}_input_tokens':metrics['input_tokens'],
                f'{prefix}_output_tokens':metrics['output_tokens'],
                f'{prefix}_cache_read_tokens':metrics['cache_read_tokens'],
                f'{prefix}_cache_creation_tokens':metrics['cache_creation_tokens'],
                f'{prefix}_context_input_tokens':metrics['context_input_tokens'],
                f'{prefix}_total_tokens':metrics['total_tokens'],
            })
        output.append(row)
    return output


def build_usage_quota_windows(events: list[dict[str, Any]], episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Measure paid-model usage around each paid usage-quota hit.

    The local logs do not expose official quota reset boundaries. Rolling and
    local-calendar windows are therefore evidence/comparison windows, not a
    claim about the server's exact daily or weekly quota boundary.
    """
    output: list[dict[str, Any]] = []
    metric_fields = (
        "generations",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "context_input_tokens",
        "total_tokens",
        "cache_creation_reported_generations",
    )
    for ep in sorted(episodes, key=lambda row: _int(row.get("first_seen_epoch"))):
        hit = _int(ep.get("first_seen_epoch"))
        hit_day = epoch_to_local(hit).date()
        day_start = local_day_start_epoch(hit_day)
        week_start_day = week_start(hit_day)
        week_start_epoch = local_day_start_epoch(week_start_day)
        specs = [
            ("rolling_24h", hit - 24 * 3600, hit + 1),
            ("rolling_7d", hit - 7 * 24 * 3600, hit + 1),
            ("calendar_day", day_start, hit + 1),
            ("calendar_week", week_start_epoch, hit + 1),
        ]
        account_key = ep.get("account_key") or "unknown-account"
        for window_type, start, end in specs:
            metrics = aggregate_events(filter_events(events, start, end, "billing:paid", account_key=account_key))
            row = {
                "row_key": f"{ep.get('episode_id')}|{window_type}",
                "episode_id": ep.get("episode_id"),
                "account_key": account_key,
                "quota_period": ep.get("quota_period") or "unknown",
                "hit_utc": ep.get("first_seen_utc"),
                "hit_epoch": hit,
                "hit_local": ep.get("first_seen_local"),
                "window_type": window_type,
                "window_start_epoch": start,
                "window_end_epoch": end,
                "window_start_local": format_local_from_epoch(start),
                "window_end_local": format_local_from_epoch(end),
            }
            for field in metric_fields:
                row[field] = metrics.get(field, 0)
            output.append(row)
    return output


def analyze_database(conn: sqlite3.Connection, reference_epoch: int | None = None) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    events = db_rows(conn, "SELECT * FROM usage_events ORDER BY finished_at_epoch, request_id")
    episodes = db_rows(conn, "SELECT * FROM rate_limit_episodes ORDER BY first_seen_epoch")
    usage_quota_episodes = db_rows(conn, "SELECT * FROM usage_quota_episodes ORDER BY first_seen_epoch")
    device_rows = db_rows(conn, "SELECT * FROM devices")
    account_rows = db_rows(conn, "SELECT * FROM accounts")
    scopes, context = build_scope_definitions(events, episodes, reference_epoch=reference_epoch)
    scope_summaries = summarize_scopes(events, scopes)

    daily = build_period_usage(events, "daily")
    weekly = build_period_usage(events, "weekly")
    monthly = build_period_usage(events, "monthly")
    analysis_tables = {
        "summary_scopes": scope_summaries,
        "summary_project": summarize_projects(events, scopes),
        "summary_model": summarize_models(events, scopes),
        "summary_session": summarize_sessions(events, scopes),
        "summary_device": summarize_devices(events, scopes, device_rows),
        "summary_account": summarize_accounts(events, scopes, account_rows),
        "summary_device_account": summarize_device_accounts(events, scopes, device_rows, account_rows),
        "usage_daily": daily,
        "usage_weekly": weekly,
        "usage_monthly": monthly,
        "usage_hourly": build_bucket_usage(events, 3600),
        "usage_minute": build_bucket_usage(events, 60),
        "usage_project_minute": build_bucket_usage(events, 60, by_project=True),
        "period_comparisons": build_period_comparisons(daily, weekly, monthly),
        "rate_limit_recovery": build_rate_limit_recovery(events, episodes),
        "rate_limit_windows": build_rate_limit_windows(events, episodes),
        "usage_quota_windows": build_usage_quota_windows(events, usage_quota_episodes),
    }
    context["scopes"] = scopes
    return analysis_tables, context

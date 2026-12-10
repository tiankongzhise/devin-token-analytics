"""Optimized hybrid analysis pipeline.

The reference implementation in ``analyze.py`` remains the correctness oracle.
This module keeps the same output contract while normalizing each event once,
using single-pass accumulators for dimensional summaries, and letting SQLite
preaggregate additive metrics for the large minute/hour bucket tables.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
import sqlite3
from typing import Any

from .analyze import (
    _int,
    _num,
    _period_bounds,
    _period_key,
    _period_sequence,
    _round,
    _window_metric_fields,
    billing_category,
    build_period_comparisons,
    build_scope_definitions,
    percentile,
)
from .db import rows as db_rows
from .timeutil import (
    epoch_to_local,
    floor_epoch,
    format_local_from_epoch,
    local_day_start_epoch,
    week_start,
)


class EventFact:
    __slots__ = (
        "row",
        "epoch",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "context_input_tokens",
        "total_tokens",
        "input_reported",
        "output_reported",
        "cache_read_reported",
        "cache_creation_reported",
        "context_input_reported",
        "total_time_present",
        "total_time_ms",
        "generation_seconds",
        "ttft_present",
        "ttft_ms",
        "output_tps",
        "device_id",
        "account_key",
        "session_id",
        "project_name",
        "generation_model",
        "working_directory",
        "billing",
        "device_key",
        "account_key_normalized",
        "session_key",
        "project_key",
        "model_key",
    )

    def __init__(self, row: dict[str, Any]):
        self.row = row
        self.epoch = _int(row.get("finished_at_epoch"))
        self.input_tokens = _int(row.get("input_tokens"))
        self.output_tokens = _int(row.get("output_tokens"))
        self.cache_read_tokens = _int(row.get("cache_read_tokens"))
        self.cache_creation_tokens = _int(row.get("cache_creation_tokens"))
        self.context_input_tokens = _int(row.get("context_input_tokens"))
        self.total_tokens = _int(row.get("total_tokens"))
        self.input_reported = _int(row.get("input_reported"))
        self.output_reported = _int(row.get("output_reported"))
        self.cache_read_reported = _int(row.get("cache_read_reported"))
        self.cache_creation_reported = _int(row.get("cache_creation_reported"))
        self.context_input_reported = _int(row.get("context_input_reported"))
        self.total_time_present = row.get("total_time_ms") is not None
        self.total_time_ms = _num(row.get("total_time_ms"))
        self.generation_seconds = self.total_time_ms / 1000.0
        self.ttft_present = row.get("ttft_ms") is not None
        self.ttft_ms = _num(row.get("ttft_ms"))
        self.output_tps = (
            self.output_tokens / (self.total_time_ms / 1000.0)
            if self.total_time_ms > 0
            else None
        )
        self.device_id = row.get("device_id")
        self.account_key = row.get("account_key")
        self.session_id = row.get("session_id")
        self.project_name = row.get("project_name")
        self.generation_model = row.get("generation_model")
        self.working_directory = row.get("working_directory")
        self.billing = billing_category(self.generation_model)
        self.device_key = self.device_id or "unknown-device"
        self.account_key_normalized = self.account_key or "unknown-account"
        self.session_key = self.session_id or "(unknown)"
        self.project_key = self.project_name or "(unknown)"
        self.model_key = self.generation_model or "(missing)"


class MetricsAccumulator:
    __slots__ = (
        "generations",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "context_input_tokens",
        "total_tokens",
        "input_reported",
        "output_reported",
        "cache_read_reported",
        "cache_creation_reported",
        "context_input_reported",
        "generation_seconds",
        "duration_sum",
        "ttft_sum",
        "durations",
        "ttfts",
        "output_tps",
        "min_epoch",
        "max_epoch",
        "sessions",
        "projects",
        "devices",
        "accounts",
    )

    def __init__(self) -> None:
        self.generations = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0
        self.cache_creation_tokens = 0
        self.context_input_tokens = 0
        self.total_tokens = 0
        self.input_reported = 0
        self.output_reported = 0
        self.cache_read_reported = 0
        self.cache_creation_reported = 0
        self.context_input_reported = 0
        self.generation_seconds = 0.0
        self.duration_sum = 0.0
        self.ttft_sum = 0.0
        self.durations = []
        self.ttfts = []
        self.output_tps = []
        self.min_epoch = None
        self.max_epoch = None
        self.sessions = set()
        self.projects = set()
        self.devices = set()
        self.accounts = set()

    def add(self, fact: EventFact) -> None:
        self.generations += 1
        self.input_tokens += fact.input_tokens
        self.output_tokens += fact.output_tokens
        self.cache_read_tokens += fact.cache_read_tokens
        self.cache_creation_tokens += fact.cache_creation_tokens
        self.context_input_tokens += fact.context_input_tokens
        self.total_tokens += fact.total_tokens
        self.input_reported += fact.input_reported
        self.output_reported += fact.output_reported
        self.cache_read_reported += fact.cache_read_reported
        self.cache_creation_reported += fact.cache_creation_reported
        self.context_input_reported += fact.context_input_reported
        self.generation_seconds += fact.generation_seconds
        if fact.total_time_present:
            self.durations.append(fact.total_time_ms)
            self.duration_sum += fact.total_time_ms
        if fact.ttft_present:
            self.ttfts.append(fact.ttft_ms)
            self.ttft_sum += fact.ttft_ms
        if fact.output_tps is not None:
            self.output_tps.append(fact.output_tps)
        if self.min_epoch is None or fact.epoch < self.min_epoch:
            self.min_epoch = fact.epoch
        if self.max_epoch is None or fact.epoch > self.max_epoch:
            self.max_epoch = fact.epoch
        self.sessions.add((fact.device_id, fact.session_id))
        self.projects.add(fact.project_name)
        self.devices.add(fact.device_id)
        self.accounts.add(fact.account_key)

    def result(self) -> dict[str, Any]:
        context = self.context_input_tokens
        total = self.total_tokens
        generation_seconds = self.generation_seconds if self.generations else 0
        result: dict[str, Any] = {
            "generations": self.generations,
            "sessions": len(self.sessions),
            "projects": len(self.projects),
            "devices": len(self.devices),
            "accounts": len(self.accounts),
            "input_reported_generations": self.input_reported,
            "output_reported_generations": self.output_reported,
            "cache_read_reported_generations": self.cache_read_reported,
            "cache_creation_reported_generations": self.cache_creation_reported,
            "context_input_reported_generations": self.context_input_reported,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "context_input_tokens": self.context_input_tokens,
            "total_tokens": self.total_tokens,
            "cache_read_share": self.cache_read_tokens / context if context else None,
            "cache_creation_share": self.cache_creation_tokens / context if context else None,
            "uncached_input_share": self.input_tokens / context if context else None,
            "output_share": self.output_tokens / total if total else None,
            "generation_seconds": generation_seconds,
            "wall_span_seconds": self.max_epoch - self.min_epoch if self.min_epoch is not None else 0,
            "avg_output_tps": self.output_tokens / generation_seconds if generation_seconds else None,
            "median_output_tps": percentile(self.output_tps, 50),
            "p95_output_tps": percentile(self.output_tps, 95),
            "avg_total_time_ms": self.duration_sum / len(self.durations) if self.durations else None,
            "p50_total_time_ms": percentile(self.durations, 50),
            "p95_total_time_ms": percentile(self.durations, 95),
            "avg_ttft_ms": self.ttft_sum / len(self.ttfts) if self.ttfts else None,
            "first_finished_at_local": format_local_from_epoch(self.min_epoch) if self.min_epoch is not None else None,
            "last_finished_at_local": format_local_from_epoch(self.max_epoch) if self.max_epoch is not None else None,
        }
        for key, value in list(result.items()):
            if isinstance(value, float):
                result[key] = _round(value)
        return result


class GroupState:
    __slots__ = ("acc", "first_fact", "models")

    def __init__(self, fact: EventFact) -> None:
        self.acc = MetricsAccumulator()
        self.first_fact = fact
        self.models = set()


def _model_matches(fact: EventFact, model_filter: str | None) -> bool:
    if model_filter and model_filter.startswith("billing:"):
        return fact.billing == model_filter.removeprefix("billing:")
    if model_filter == "swe-2-family":
        return str(fact.generation_model or "").startswith("swe-2")
    if model_filter and fact.generation_model != model_filter:
        return False
    return True


def _scope_matches(fact: EventFact, scope: dict[str, Any]) -> bool:
    start_epoch = scope.get("start_epoch")
    end_epoch = scope.get("end_epoch")
    if start_epoch is not None and fact.epoch < start_epoch:
        return False
    if end_epoch is not None and fact.epoch >= end_epoch:
        return False
    return _model_matches(fact, scope.get("model_filter"))


def _group_put(groups: dict[str, GroupState], key: str, fact: EventFact) -> GroupState:
    state = groups.get(key)
    if state is None:
        state = GroupState(fact)
        groups[key] = state
    state.acc.add(fact)
    return state


def _build_scope_tables(
    facts: list[EventFact],
    scopes: list[dict[str, Any]],
    device_rows: list[dict[str, Any]],
    account_rows: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    devices = {row.get("device_id"): row for row in device_rows}
    accounts = {row.get("account_key"): row for row in account_rows}
    output = {
        "summary_scopes": [],
        "summary_project": [],
        "summary_model": [],
        "summary_session": [],
        "summary_device": [],
        "summary_account": [],
        "summary_device_account": [],
    }

    for scope in scopes:
        selected = [fact for fact in facts if _scope_matches(fact, scope)]
        scope_acc = MetricsAccumulator()
        project_groups: dict[str, GroupState] = {}
        model_groups: dict[str, GroupState] = {}
        session_groups: dict[str, GroupState] = {}
        device_groups: dict[str, GroupState] = {}
        account_groups: dict[str, GroupState] = {}
        device_account_groups: dict[str, GroupState] = {}
        project_minutes: dict[tuple[str, int], list[int]] = {}

        for fact in selected:
            scope_acc.add(fact)
            project_key = fact.project_key
            device_key = fact.device_key
            account_key = fact.account_key_normalized
            session_composite = f"{device_key}|{fact.session_key}"
            device_account_composite = f"{device_key}|{account_key}"

            _group_put(project_groups, project_key, fact)
            _group_put(model_groups, fact.model_key, fact)
            session_state = _group_put(session_groups, session_composite, fact)
            session_state.models.add(str(fact.generation_model or "(missing)"))
            _group_put(device_groups, device_key, fact)
            _group_put(account_groups, account_key, fact)
            _group_put(device_account_groups, device_account_composite, fact)

            minute_key = (project_key, floor_epoch(fact.epoch, 60))
            minute = project_minutes.get(minute_key)
            if minute is None:
                project_minutes[minute_key] = [fact.total_tokens, fact.output_tokens]
            else:
                minute[0] += fact.total_tokens
                minute[1] += fact.output_tokens

        output["summary_scopes"].append({**scope, **scope_acc.result()})

        peaks: dict[str, dict[str, Any]] = {}
        for (project, bucket), totals in project_minutes.items():
            total = totals[0] / 60.0
            output_rate = totals[1] / 60.0
            current = peaks.get(project)
            if current is None or total > current["peak_minute_total_tps"]:
                peaks[project] = {
                    "peak_minute_local": format_local_from_epoch(bucket),
                    "peak_minute_total_tps": _round(total),
                    "peak_minute_output_tps": _round(output_rate),
                }

        scope_name = scope["scope"]
        for project, state in sorted(project_groups.items()):
            first = state.first_fact.row
            output["summary_project"].append(
                {
                    "scope": scope_name,
                    "project_name": project,
                    "working_directory": first.get("working_directory") or "",
                    **(peaks.get(project) or {}),
                    **state.acc.result(),
                }
            )
        for model, state in sorted(model_groups.items()):
            output["summary_model"].append(
                {"scope": scope_name, "generation_model": model, **state.acc.result()}
            )
        for composite, state in sorted(session_groups.items()):
            first = state.first_fact.row
            output["summary_session"].append(
                {
                    "scope": scope_name,
                    "session_id": first.get("session_id") or "(unknown)",
                    "device_id": first.get("device_id") or "unknown-device",
                    "account_key": first.get("account_key") or "unknown-account",
                    "project_name": first.get("project_name") or "(unknown)",
                    "working_directory": first.get("working_directory") or "",
                    "models": ",".join(sorted(state.models)),
                    **state.acc.result(),
                }
            )
        for device_id, state in sorted(device_groups.items()):
            meta = devices.get(device_id, {})
            output["summary_device"].append(
                {
                    "scope": scope_name,
                    "device_id": device_id,
                    "device_label": meta.get("device_label") or device_id,
                    "hostname": meta.get("hostname"),
                    **state.acc.result(),
                }
            )
        for account_key, state in sorted(account_groups.items()):
            meta = accounts.get(account_key, {})
            output["summary_account"].append(
                {
                    "scope": scope_name,
                    "account_key": account_key,
                    "account_label": meta.get("account_label") or account_key,
                    "user_id": meta.get("user_id"),
                    "org_id": meta.get("org_id"),
                    **state.acc.result(),
                }
            )
        for composite, state in sorted(device_account_groups.items()):
            first = state.first_fact.row
            device_id = first.get("device_id") or "unknown-device"
            account_key = first.get("account_key") or "unknown-account"
            output["summary_device_account"].append(
                {
                    "scope": scope_name,
                    "device_id": device_id,
                    "device_label": devices.get(device_id, {}).get("device_label") or device_id,
                    "account_key": account_key,
                    "account_label": accounts.get(account_key, {}).get("account_label") or account_key,
                    **state.acc.result(),
                }
            )
    return output


def _build_period_tables(facts: list[EventFact]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if not facts:
        return [], [], []
    grouped: dict[str, dict[str, MetricsAccumulator]] = {"daily": {}, "weekly": {}, "monthly": {}}
    for fact in facts:
        for frequency in ("daily", "weekly", "monthly"):
            key, _start_day = _period_key(fact.epoch, frequency)
            acc = grouped[frequency].get(key)
            if acc is None:
                acc = MetricsAccumulator()
                grouped[frequency][key] = acc
            acc.add(fact)

    first_day = epoch_to_local(min(fact.epoch for fact in facts)).date()
    last_day = epoch_to_local(max(fact.epoch for fact in facts)).date()
    outputs = []
    for frequency in ("daily", "weekly", "monthly"):
        sequence = _period_sequence(first_day, last_day, frequency)
        rows = []
        for index, (key, start_day) in enumerate(sequence):
            _, end_day = _period_bounds(start_day, frequency)
            start_epoch = local_day_start_epoch(start_day)
            end_epoch = local_day_start_epoch(end_day)
            acc = grouped[frequency].get(key) or MetricsAccumulator()
            rows.append(
                {
                    "period_key": key,
                    "period_start_local": start_day.isoformat(),
                    "period_end_local": end_day.isoformat(),
                    "period_start_epoch": start_epoch,
                    "period_end_epoch": end_epoch,
                    "is_partial": int(index == 0 or index == len(sequence) - 1),
                    **acc.result(),
                }
            )
        outputs.append(rows)
    return outputs[0], outputs[1], outputs[2]


def _bucket_sql(width_seconds: int, by_project: bool) -> tuple[str, str]:
    bucket_expr = f"(finished_at_epoch - (finished_at_epoch % {int(width_seconds)}))"
    if by_project:
        project_expr = "CASE WHEN project_name IS NULL OR project_name='' THEN '(unknown)' ELSE project_name END"
    else:
        project_expr = "NULL"
    session_key_expr = "length(device_id) || ':' || device_id || char(31) || length(session_id) || ':' || session_id"
    additive = f"""
        WITH bucketed AS (
          SELECT {bucket_expr} AS bucket_epoch,
                 {project_expr} AS project_key,
                 device_id, session_id, project_name, account_key,
                 input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,
                 context_input_tokens, total_tokens,
                 input_reported, output_reported, cache_read_reported,
                 cache_creation_reported, context_input_reported,
                 total_time_ms, ttft_ms, finished_at_epoch
          FROM usage_events
        )
        SELECT bucket_epoch, project_key, COUNT(*) AS generations,
          COUNT(DISTINCT {session_key_expr}) AS sessions,
          COUNT(DISTINCT project_name) AS projects,
          COUNT(DISTINCT device_id) AS devices,
          COUNT(DISTINCT account_key) AS accounts,
          SUM(input_tokens) AS input_tokens,
          SUM(output_tokens) AS output_tokens,
          SUM(cache_read_tokens) AS cache_read_tokens,
          SUM(cache_creation_tokens) AS cache_creation_tokens,
          SUM(context_input_tokens) AS context_input_tokens,
          SUM(total_tokens) AS total_tokens,
          SUM(input_reported) AS input_reported_generations,
          SUM(output_reported) AS output_reported_generations,
          SUM(cache_read_reported) AS cache_read_reported_generations,
          SUM(cache_creation_reported) AS cache_creation_reported_generations,
          SUM(context_input_reported) AS context_input_reported_generations,
          SUM(COALESCE(total_time_ms / 1000.0, 0.0)) AS generation_seconds,
          MIN(finished_at_epoch) AS min_epoch,
          MAX(finished_at_epoch) AS max_epoch,
          AVG(total_time_ms) AS avg_total_time_ms,
          AVG(ttft_ms) AS avg_ttft_ms
        FROM bucketed
        GROUP BY bucket_epoch, project_key
        ORDER BY bucket_epoch, project_key
    """
    distributions = f"""
        SELECT {bucket_expr} AS bucket_epoch,
               {project_expr} AS project_key,
               total_time_ms,
               ttft_ms,
               CASE WHEN total_time_ms > 0 THEN output_tokens / (total_time_ms / 1000.0) END AS output_tps
        FROM usage_events
    """
    return additive, distributions


def _metrics_from_sql_row(row: dict[str, Any], distributions: dict[tuple[int, bool, Any, int], dict[str, list[float]]], key: tuple[int, bool, Any, int]) -> dict[str, Any]:
    generation_seconds = float(row.get("generation_seconds") or 0.0)
    context = _int(row.get("context_input_tokens"))
    total = _int(row.get("total_tokens"))
    output_tokens = _int(row.get("output_tokens"))
    min_epoch = _int(row.get("min_epoch"))
    max_epoch = _int(row.get("max_epoch"))
    dist = distributions.get(key, {"durations": [], "ttfts": [], "output_tps": []})
    result: dict[str, Any] = {
        "generations": _int(row.get("generations")),
        "sessions": _int(row.get("sessions")),
        "projects": _int(row.get("projects")),
        "devices": _int(row.get("devices")),
        "accounts": _int(row.get("accounts")),
        "input_reported_generations": _int(row.get("input_reported_generations")),
        "output_reported_generations": _int(row.get("output_reported_generations")),
        "cache_read_reported_generations": _int(row.get("cache_read_reported_generations")),
        "cache_creation_reported_generations": _int(row.get("cache_creation_reported_generations")),
        "context_input_reported_generations": _int(row.get("context_input_reported_generations")),
        "input_tokens": _int(row.get("input_tokens")),
        "output_tokens": output_tokens,
        "cache_read_tokens": _int(row.get("cache_read_tokens")),
        "cache_creation_tokens": _int(row.get("cache_creation_tokens")),
        "context_input_tokens": context,
        "total_tokens": total,
        "cache_read_share": _int(row.get("cache_read_tokens")) / context if context else None,
        "cache_creation_share": _int(row.get("cache_creation_tokens")) / context if context else None,
        "uncached_input_share": _int(row.get("input_tokens")) / context if context else None,
        "output_share": output_tokens / total if total else None,
        "generation_seconds": generation_seconds,
        "wall_span_seconds": max_epoch - min_epoch,
        "avg_output_tps": output_tokens / generation_seconds if generation_seconds else None,
        "median_output_tps": percentile(dist["output_tps"], 50),
        "p95_output_tps": percentile(dist["output_tps"], 95),
        "avg_total_time_ms": row.get("avg_total_time_ms"),
        "p50_total_time_ms": percentile(dist["durations"], 50),
        "p95_total_time_ms": percentile(dist["durations"], 95),
        "avg_ttft_ms": row.get("avg_ttft_ms"),
        "first_finished_at_local": format_local_from_epoch(min_epoch),
        "last_finished_at_local": format_local_from_epoch(max_epoch),
    }
    for key_name, value in list(result.items()):
        if isinstance(value, float):
            result[key_name] = _round(value)
    return result


def _collect_bucket_distributions(facts: list[EventFact]) -> dict[tuple[int, bool, Any, int], dict[str, list[float]]]:
    distributions: dict[tuple[int, bool, Any, int], dict[str, list[float]]] = defaultdict(
        lambda: {"durations": [], "ttfts": [], "output_tps": []}
    )
    for fact in facts:
        for width_seconds, by_project in ((3600, False), (60, False), (60, True)):
            project = fact.project_key if by_project else None
            key = (width_seconds, by_project, project, floor_epoch(fact.epoch, width_seconds))
            target = distributions[key]
            if fact.total_time_present:
                target["durations"].append(fact.total_time_ms)
            if fact.ttft_present:
                target["ttfts"].append(fact.ttft_ms)
            if fact.output_tps is not None:
                target["output_tps"].append(fact.output_tps)
    return distributions


def _build_sql_bucket_usage(
    conn: sqlite3.Connection,
    width_seconds: int,
    by_project: bool = False,
    distributions: dict[tuple[int, bool, Any, int], dict[str, list[float]]] | None = None,
) -> list[dict[str, Any]]:
    additive_sql, distribution_sql = _bucket_sql(width_seconds, by_project)
    aggregate_rows = db_rows(conn, additive_sql)
    if not aggregate_rows:
        return []

    if distributions is None:
        distributions = defaultdict(
            lambda: {"durations": [], "ttfts": [], "output_tps": []}
        )
        for row in db_rows(conn, distribution_sql):
            key = (width_seconds, by_project, row.get("project_key"), _int(row.get("bucket_epoch")))
            target = distributions[key]
            if row.get("total_time_ms") is not None:
                target["durations"].append(_num(row.get("total_time_ms")))
            if row.get("ttft_ms") is not None:
                target["ttfts"].append(_num(row.get("ttft_ms")))
            if row.get("output_tps") is not None:
                target["output_tps"].append(_num(row.get("output_tps")))

    output = []
    for row in aggregate_rows:
        bucket = _int(row.get("bucket_epoch"))
        project = row.get("project_key")
        key = (width_seconds, by_project, project, bucket)
        metrics = _metrics_from_sql_row(row, distributions, key)
        rates = {
            "input_tokens_per_sec": metrics["input_tokens"] / width_seconds,
            "output_tokens_per_sec": metrics["output_tokens"] / width_seconds,
            "cache_read_tokens_per_sec": metrics["cache_read_tokens"] / width_seconds,
            "cache_creation_tokens_per_sec": metrics["cache_creation_tokens"] / width_seconds,
            "context_tokens_per_sec": metrics["context_input_tokens"] / width_seconds,
            "total_tokens_per_sec": metrics["total_tokens"] / width_seconds,
        }
        rates = {rate_key: _round(value) for rate_key, value in rates.items()}
        local = epoch_to_local(bucket)
        output_row = {
            "bucket_epoch": bucket,
            "bucket_local": local.isoformat(timespec="seconds"),
            **rates,
            **metrics,
        }
        if width_seconds == 60:
            output_row["minute_key"] = local.strftime("%Y-%m-%d %H:%M")
        else:
            output_row["hour_key"] = local.strftime("%Y-%m-%d %H:00")
        if by_project:
            output_row["project_name"] = project
        output.append(output_row)
    return output


def _filter_window(facts: list[EventFact], start_epoch: int | None, end_epoch: int | None) -> list[EventFact]:
    if start_epoch is None and end_epoch is None:
        return list(facts)
    lower = 0 if start_epoch is None else bisect_left(facts, start_epoch, key=lambda fact: fact.epoch)
    upper = len(facts) if end_epoch is None else bisect_left(facts, end_epoch, key=lambda fact: fact.epoch)
    return facts[lower:upper]


def _index_model_account_facts(facts: list[EventFact]) -> dict[tuple[str, str], list[EventFact]]:
    indexed: dict[tuple[str, str], list[EventFact]] = defaultdict(list)
    for fact in facts:
        account_key = fact.account_key_normalized
        for model_filter in ("billing:free", "billing:paid", "swe-2-1-max"):
            if _model_matches(fact, model_filter):
                indexed[(account_key, model_filter)].append(fact)
    return indexed


def build_rate_limit_recovery_fast(facts: list[EventFact], episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed = _index_model_account_facts(facts)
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
            source = indexed.get((account_key, model_filter), [])
            hit_facts = _filter_window(source, first_hit, second_hit)
            window_facts = _filter_window(source, reset_epoch, second_hit) if reset_epoch is not None else []
            hit_acc = MetricsAccumulator()
            window_acc = MetricsAccumulator()
            for fact in hit_facts:
                hit_acc.add(fact)
            for fact in window_facts:
                window_acc.add(fact)
            hit_metrics = hit_acc.result()
            window_metrics = window_acc.result()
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


def build_rate_limit_windows_fast(facts: list[EventFact], episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed = _index_model_account_facts(facts)
    output = []
    for ep in sorted(episodes, key=lambda row: _int(row.get("first_seen_epoch"))):
        hit = _int(ep.get("first_seen_epoch"))
        account_key = ep.get("account_key") or "unknown-account"
        source = indexed.get((account_key, "billing:free"), [])
        rolling_acc = MetricsAccumulator()
        calendar_acc = MetricsAccumulator()
        day = epoch_to_local(hit).date()
        day_start = local_day_start_epoch(day)
        for fact in _filter_window(source, hit - 86400, hit + 1):
            rolling_acc.add(fact)
        for fact in _filter_window(source, day_start, hit + 1):
            calendar_acc.add(fact)
        rolling = rolling_acc.result()
        calendar = calendar_acc.result()
        reset_epoch = ep.get("reset_at_epoch")
        reset_minute = epoch_to_local(_int(reset_epoch)).minute if reset_epoch else None
        row = {
            "episode_id": ep.get("episode_id"), "account_key": account_key, "hit_utc": ep.get("first_seen_utc"),
            "hit_epoch": hit, "hit_local": ep.get("first_seen_local"),
            "reset_minute_of_hour": reset_minute,
        }
        for prefix, metrics in (("rolling24", rolling), ("calendar_day", calendar)):
            row.update({
                f"{prefix}_generations": metrics["generations"],
                f"{prefix}_input_tokens": metrics["input_tokens"],
                f"{prefix}_output_tokens": metrics["output_tokens"],
                f"{prefix}_cache_read_tokens": metrics["cache_read_tokens"],
                f"{prefix}_cache_creation_tokens": metrics["cache_creation_tokens"],
                f"{prefix}_context_input_tokens": metrics["context_input_tokens"],
                f"{prefix}_total_tokens": metrics["total_tokens"],
            })
        output.append(row)
    return output


def build_usage_quota_windows_fast(facts: list[EventFact], episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed = _index_model_account_facts(facts)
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
        source = indexed.get((account_key, "billing:paid"), [])
        for window_type, start, end in specs:
            acc = MetricsAccumulator()
            for fact in _filter_window(source, start, end):
                acc.add(fact)
            metrics = acc.result()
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


def analyze_database_fast(conn: sqlite3.Connection, reference_epoch: int | None = None) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    events = db_rows(conn, "SELECT * FROM usage_events ORDER BY finished_at_epoch, request_id")
    episodes = db_rows(conn, "SELECT * FROM rate_limit_episodes ORDER BY first_seen_epoch")
    usage_quota_episodes = db_rows(conn, "SELECT * FROM usage_quota_episodes ORDER BY first_seen_epoch")
    device_rows = db_rows(conn, "SELECT * FROM devices")
    account_rows = db_rows(conn, "SELECT * FROM accounts")
    facts = [EventFact(row) for row in events]
    scopes, context = build_scope_definitions(events, episodes, reference_epoch=reference_epoch)

    scope_tables = _build_scope_tables(facts, scopes, device_rows, account_rows)
    daily, weekly, monthly = _build_period_tables(facts)
    bucket_distributions = _collect_bucket_distributions(facts)
    analysis_tables = {
        "summary_scopes": scope_tables["summary_scopes"],
        "summary_project": scope_tables["summary_project"],
        "summary_model": scope_tables["summary_model"],
        "summary_session": scope_tables["summary_session"],
        "summary_device": scope_tables["summary_device"],
        "summary_account": scope_tables["summary_account"],
        "summary_device_account": scope_tables["summary_device_account"],
        "usage_daily": daily,
        "usage_weekly": weekly,
        "usage_monthly": monthly,
        "usage_hourly": _build_sql_bucket_usage(conn, 3600, distributions=bucket_distributions),
        "usage_minute": _build_sql_bucket_usage(conn, 60, distributions=bucket_distributions),
        "usage_project_minute": _build_sql_bucket_usage(conn, 60, by_project=True, distributions=bucket_distributions),
        "period_comparisons": build_period_comparisons(daily, weekly, monthly),
        "rate_limit_recovery": build_rate_limit_recovery_fast(facts, episodes),
        "rate_limit_windows": build_rate_limit_windows_fast(facts, episodes),
        "usage_quota_windows": build_usage_quota_windows_fast(facts, usage_quota_episodes),
    }
    context["scopes"] = scopes
    return analysis_tables, context

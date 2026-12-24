"""Markdown report generation for Devin token analytics."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any

from .db import rows as db_rows
from .timeutil import format_local_from_epoch, iso_utc


def fmt_int(value: Any) -> str:
    if value is None:
        return "—"
    return f"{int(value or 0):,}"


def fmt_float(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value):,.{digits}f}"


def fmt_share(value: Any) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.2f}%"


def fmt_change(value: Any, reference: Any = 1) -> str:
    if value is None:
        if reference in (None, 0):
            return "不可比"
        return "—"
    return f"{float(value):+.2f}%"


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        return str(value).replace("|", "\\|").replace("\n", "<br>")

    lines = ["| " + " | ".join(cell(h) for h in headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    return "\n".join(lines)


def _scope_map(scope_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["scope"]: row for row in scope_rows}


def _top(rows: list[dict[str, Any]], key: str = "total_tokens", count: int = 10) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: row.get(key) or 0, reverse=True)[:count]


def write_markdown_report(
    conn: sqlite3.Connection,
    report_path: str | Path,
    context: dict[str, Any],
    import_stats: dict[str, Any],
) -> Path:
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    scopes = db_rows(conn, "SELECT * FROM summary_scopes")
    smap = _scope_map(scopes)
    projects = db_rows(conn, "SELECT * FROM summary_project")
    models = db_rows(conn, "SELECT * FROM summary_model")
    sessions = db_rows(conn, "SELECT * FROM summary_session")
    devices = db_rows(conn, "SELECT * FROM summary_device")
    accounts = db_rows(conn, "SELECT * FROM summary_account")
    device_accounts = db_rows(conn, "SELECT * FROM summary_device_account")
    daily = db_rows(conn, "SELECT * FROM usage_daily ORDER BY period_key DESC")
    weekly = db_rows(conn, "SELECT * FROM usage_weekly ORDER BY period_key DESC")
    monthly = db_rows(conn, "SELECT * FROM usage_monthly ORDER BY period_key DESC")
    hourly = db_rows(conn, "SELECT * FROM usage_hourly ORDER BY bucket_epoch")
    project_minute = db_rows(conn, "SELECT * FROM usage_project_minute ORDER BY bucket_epoch")
    comparisons = db_rows(conn, "SELECT * FROM period_comparisons ORDER BY period_type, period_key")
    episodes = db_rows(conn, "SELECT * FROM rate_limit_episodes ORDER BY first_seen_epoch")
    recovery = db_rows(conn, "SELECT * FROM rate_limit_recovery ORDER BY first_hit_epoch, model_scope")
    limit_windows = db_rows(conn, "SELECT * FROM rate_limit_windows ORDER BY hit_epoch")
    usage_quota_episodes = db_rows(conn, "SELECT * FROM usage_quota_episodes ORDER BY first_seen_epoch")
    usage_quota_windows = db_rows(conn, "SELECT * FROM usage_quota_windows ORDER BY hit_epoch, window_type")

    target = episodes[-1] if episodes else None
    first_of_day = None
    if target:
        latest_day = str(target.get("first_seen_local") or "")[:10]
        same_day = [row for row in episodes if str(row.get("first_seen_local") or "")[:10] == latest_day]
        first_of_day = same_day[0] if same_day else target
    limit_epoch = context.get("limit_epoch")
    trailing_scope = smap.get("trailing_24h_to_limit_all", {})
    trailing_start = trailing_scope.get("start_epoch")
    trailing_end = trailing_scope.get("end_epoch")

    lines: list[str] = []
    lines.append("# Devin Token 用量分析报告")
    lines.append("")
    lines.append(f"生成时间（UTC）：{iso_utc(datetime.now().astimezone())}")
    lines.append("")

    lines.append("## 1. 数据口径")
    lines.append("")
    lines.append("- 数据源：Devin 本地 `sessions.db` 的 assistant generation metrics，以及 `cli/logs` 中的 free model rate limit 日志与付费 usage quota 日志。")
    lines.append("- 隐私处理：SQLite 与本报告不写入用户 prompt、assistant 正文、工具输入/输出、会话标题或仓库文件内容；会话标题只在 localhost WebUI 当次响应中临时映射，SQLite 中仅保留 token、时间、模型、会话 id 与项目路径。")
    lines.append("- 去重与多设备：同一次 API generation 在 Devin 消息树中可能被复制多次；本报告先在单设备内按 `request_id` 去重，再用 `device_id + request_id` 生成全局事实 key。配置 PostgreSQL 后，各设备只上行/下行这些隐私安全事实，本地 SQLite 最终汇聚全部设备。")
    lines.append("- 口径：`context_input_tokens = input_tokens + cache_read_tokens + cache_creation_tokens`；`total_tokens = context_input_tokens + output_tokens`。")
    lines.append("- 时间：报告表格使用本机本地时间；SQLite 同时保存 UTC ISO 时间与 Unix epoch。")
    lines.append("- `input_tokens` 在表中称为“普通输入/写入”；`cache_creation_tokens` 单独称为“缓存写入”。二者不是同一列。SWE 系列目前该字段基本为 `null`，因此表中的缓存写入只是“已上报部分”，不能证明实际缓存写入为零。")
    lines.append("")
    lines.append(
        md_table(
            ["导入指标", "值"],
            [
                ["扫描到的含 metrics assistant 行", fmt_int(import_stats.get("assistant_metric_rows"))],
                ["唯一 generation（按 request_id）", fmt_int(import_stats.get("unique_generations"))],
                ["去重移除的复制行", fmt_int(import_stats.get("duplicate_rows_removed"))],
                ["usage 数值冲突的 generation", fmt_int(import_stats.get("usage_conflicts"))],
                ["context 公式不一致行", fmt_int(import_stats.get("formula_mismatches"))],
                ["付费 usage quota 日志事件", fmt_int(import_stats.get("usage_quota_rows"))],
                ["源数据库大小", f"{import_stats.get('source_db_size', 0) / 1024 / 1024:.1f} MiB"],
            ],
        )
    )
    lines.append("")

    lines.append("## 2. 两类相互独立的限额：free rate limit 与付费 usage quota")
    lines.append("")
    lines.append("这两类限额不能混算：free model rate limit 只按免费 SWE 系列 generation 做窗口/恢复分析；付费 usage quota 只按付费 Claude 系列 generation 做用量窗口分析。`compactor` 和未知模型不归因到任一限额系统。")
    lines.append("")
    lines.append("### Free model rate limit")
    lines.append("")
    lines.append("限额形态说明：自 Devin CLI ~3000.18 起，免费模型限额不再在 agent 控制循环内重试，而是以 `ACP: agent error (FreeModelLimit)` 直接投递到对话内部展示（对话内提示带 \"Switch to Free + Paid\" 计费尾巴，该尾巴只存在于 UI，不进日志）。此类日志行不带会话标识，且限额是账号/设备级——所有正在使用免费模型的会话会同时收到提示。因此“关联 session”不再是日志行就近猜测，而是按限额命中前后有免费模型 generation 活动的会话推断；只有完全无 usage 证据（例如新会话首条 prompt 即命中）时才回退到日志就近证据。")
    lines.append("")
    if target:
        headline_rows = [
            ["最近命中限额（本地）", target.get("first_seen_local")],
            ["最近命中限额（UTC）", target.get("first_seen_utc")],
            ["服务端提示的重置时间（本地）", target.get("reset_at_local") or "—"],
            ["服务端提示的重置时间（UTC）", target.get("reset_at_utc") or "—"],
        ]
        if first_of_day and first_of_day.get("first_seen_epoch") != target.get("first_seen_epoch"):
            headline_rows.append(["当日首次命中（本地，限额日分析锚点）", first_of_day.get("first_seen_local")])
        headline_rows.extend([
            ["限额日志事件数", fmt_int(target.get("event_count"))],
            ["关联 session", target.get("session_ids") or "—"],
            ["原始错误", target.get("message") or "—"],
        ])
        lines.append(
            md_table(
                ["项目", "值"],
                headline_rows,
            )
        )
        evidence = db_rows(
            conn,
            "SELECT * FROM rate_limit_events WHERE timestamp_epoch=? ORDER BY timestamp_epoch, line_number LIMIT 1",
            (target.get("first_seen_epoch"),),
        )
        if evidence:
            ev = evidence[0]
            lines.append("")
            lines.append(f"证据：`{ev['source_file']}:{ev['line_number']}`。")
        same = context.get("last_success_same_session")
        any_success = context.get("last_success_any_session")
        inference_rows = []
        if same:
            inference_rows.append(
                [
                    "同 session 最后一次成功 generation",
                    same.get("finished_at_local"),
                    same.get("project_name"),
                    same.get("generation_model"),
                    fmt_int(same.get("total_tokens")),
                ]
            )
        if any_success:
            inference_rows.append(
                [
                    "全机最后一次成功 generation",
                    any_success.get("finished_at_local"),
                    any_success.get("project_name"),
                    any_success.get("generation_model"),
                    fmt_int(any_success.get("total_tokens")),
                ]
            )
        if inference_rows:
            lines.append("")
            lines.append("限额日志本身不写明模型名；以下是最接近限额前的成功 generation，用于推断触发上下文：")
            lines.append("")
            lines.append(md_table(["口径", "完成时间", "项目", "generation_model", "total_tokens"], inference_rows))
        lines.append("")
        lines.append("注意：用户关注的是 swe-2.1；本地 metrics 中同时存在 `swe-2-1-max`、`swe-2-max`、`swe-2-high`。限额错误没有包含模型字段，因此报告同时给出全部模型与 `swe-2-1-max` 精确口径。")
        if episodes:
            lines.append("")
            lines.append("全部限额 episode（按时间倒序，同一 episode 内的多次命中已按 reset 折叠）：")
            lines.append("")
            episode_rows = [
                [
                    row.get("first_seen_local"),
                    row.get("reset_at_local") or "—",
                    fmt_int(row.get("event_count")),
                    row.get("session_ids") or "—",
                ]
                for row in reversed(episodes)
            ]
            lines.append(md_table(["首次命中（本地）", "reset（本地）", "日志事件数", "关联 session"], episode_rows))
    else:
        lines.append("未在已扫描日志中发现 `Reached free model rate limit` 事件；以下窗口以最新 usage event 代替限额点。")
    lines.append("")

    lines.append("### 付费 usage quota")
    lines.append("")
    if usage_quota_episodes:
        quota_rows = [
            [
                row["first_seen_local"],
                row["quota_period"],
                fmt_int(row["event_count"]),
                row.get("session_ids") or "—",
                row.get("message") or "—",
            ]
            for row in usage_quota_episodes
        ]
        lines.append(md_table(["首次命中（本地）", "quota 类型", "日志事件数", "关联 session", "原始错误"], quota_rows))
        lines.append("")
        window_rows = []
        for row in usage_quota_windows:
            wanted = (
                (row["quota_period"] == "daily" and row["window_type"] in {"rolling_24h", "calendar_day"})
                or (row["quota_period"] == "weekly" and row["window_type"] in {"rolling_7d", "calendar_week"})
            )
            if not wanted:
                continue
            window_rows.append([
                row["hit_local"],
                row["quota_period"],
                row["window_type"],
                fmt_int(row["generations"]),
                fmt_int(row["context_input_tokens"]),
                fmt_int(row["output_tokens"]),
                fmt_int(row["total_tokens"]),
            ])
        lines.append(md_table(["命中时间", "quota", "对照窗口", "gen", "上下文输入", "输出", "paid total"], window_rows))
        lines.append("")
        lines.append("注意：付费 quota 日志没有提供 reset 时间或官方周期边界；上表只统计 paid Claude generation 在滚动/本地日历对照窗口内的用量，不能视为厂商账单或官方配额口径。")
    else:
        lines.append("未在已扫描日志中发现 `usage quota has been exhausted` 事件。")
    lines.append("")

    lines.append("## 3. 两次免费限额间隔与恢复速率估算")
    lines.append("")
    if recovery:
        interval_rows = []
        seen_pairs = set()
        for row in recovery:
            if row["pair_key"] in seen_pairs:
                continue
            seen_pairs.add(row["pair_key"])
            interval_rows.append(
                [
                    row["first_hit_local"],
                    row.get("first_reset_local") or "—",
                    row["second_hit_local"],
                    fmt_float(row.get("hit_to_hit_minutes"), 2),
                    fmt_float(row.get("reset_to_second_hit_minutes"), 2),
                ]
            )
        lines.append("### 限额命中与恢复窗口")
        lines.append("")
        lines.append(md_table(["首次命中", "首次 reset", "第二次命中", "两次命中间隔（分钟）", "reset 后可运行时长（分钟）"], interval_rows))
        lines.append("")

        token_rows = []
        for row in recovery:
            token_rows.append(
                [
                    "全部免费模型" if row["model_scope"] == "free_models" else row["model_scope"],
                    fmt_int(row["window_generations"]),
                    fmt_int(row["window_input_tokens"]),
                    fmt_int(row["window_output_tokens"]),
                    fmt_int(row["window_cache_read_tokens"]),
                    fmt_int(row["window_cache_creation_tokens"]),
                    fmt_int(row["window_context_input_tokens"]),
                    fmt_int(row["window_total_tokens"]),
                    fmt_int(row["hit_window_total_tokens"]),
                    fmt_float(row.get("estimated_recovery_total_tokens_per_hour"), 0),
                    fmt_float(row.get("smoothed_recovery_total_tokens_per_hour"), 0),
                    fmt_int(row.get("smoothing_pair_count")),
                    fmt_float(row.get("estimated_recovery_output_tokens_per_hour"), 0),
                ]
            )
        lines.append("### reset → 第二次限额的消耗与等效恢复速率")
        lines.append("")
        lines.append(
            md_table(
                ["模型口径", "gen", "输入", "输出", "缓存读", "缓存写(已报)", "上下文输入", "reset后 total", "两次命中窗口 total", "单窗口 total/h", "平滑 total/h", "平滑窗口数", "输出/h"],
                token_rows,
            )
        )
        lines.append("")
        lines.append("解释：`reset后 total` 统计 `[首次 reset, 第二次命中)` 内完成的 generation；`两次命中窗口 total` 统计 `[首次命中, 第二次命中)`，便于回答“两次限额之间消耗多少”。`单窗口 total/h = reset后 total ÷ reset后可运行小时数`；`平滑 total/h` 最多合并当前及前两个恢复窗口，用总 tokens ÷ 总可运行小时，降低单个短窗口噪声。它们都是观察折算值，不是厂商公布的真实配额恢复速率。")
        if limit_windows:
            lines.append("")
            lines.append("### 限额命中时的 24h 滑动窗口与自然日对照")
            lines.append("")
            window_rows=[]
            for row in limit_windows:
                window_rows.append([
                    row['hit_local'],fmt_int(row['rolling24_total_tokens']),fmt_int(row['rolling24_context_input_tokens']),fmt_int(row['rolling24_output_tokens']),fmt_int(row['calendar_day_total_tokens']),fmt_int(row['calendar_day_context_input_tokens']),fmt_int(row['calendar_day_output_tokens'])
                ])
            lines.append(md_table(['命中时间','滚动24h total','滚动24h上下文','滚动24h输出','自然日 total','自然日上下文','自然日输出'],window_rows))
            if len(limit_windows)>=2 and limit_windows[-1]['rolling24_total_tokens'] < limit_windows[0]['rolling24_total_tokens']:
                lines.append("")
                lines.append("观察：第二次命中时的滚动 24h total 低于第一次命中时，却仍触发限额。因此“固定按原始 total tokens 的 24h 滑动上限”与现有证据不一致；服务端可能使用隐藏权重、请求数或更短窗口。reset 时间未对齐自然日午夜，也不支持纯自然日零点重置假设。")
    else:
        lines.append("当前只发现一个限额 episode，尚不能计算两次限额间隔与恢复速率。")
    lines.append("")

    lines.append("## 4. 核心结果：今天（自然日）、限额日、最近 24 小时")
    lines.append("")
    lines.append("说明：“今天”指生成报告时的本机自然日；“限额日”指最近一次 free model rate limit 所在自然日。若今天没有触发限额，二者是不同日期。")
    lines.append("")
    scope_order = [
        "current_day_all",
        "current_day_free",
        "current_day_paid",
        "today_through_limit_all",
        "trailing_24h_to_limit_all",
        "today_full_all",
        "all_history_all",
        "all_history_free",
        "all_history_paid",
    ]
    scope_table_rows = []
    for scope in scope_order:
        row = smap.get(scope)
        if not row:
            continue
        scope_table_rows.append(
            [
                row["label"],
                fmt_int(row["generations"]),
                fmt_int(row["input_tokens"]),
                fmt_int(row["output_tokens"]),
                fmt_int(row["cache_read_tokens"]),
                fmt_int(row["cache_creation_tokens"]),
                fmt_share((row.get("cache_creation_reported_generations") or 0) / row["generations"]) if row.get("generations") else "—",
                fmt_int(row["context_input_tokens"]),
                fmt_int(row["total_tokens"]),
                fmt_share(row["cache_read_share"]),
            ]
        )
    lines.append(
        md_table(
            ["口径", "generation", "普通输入/写入", "输出", "缓存读取", "缓存写入(已上报)", "缓存写入覆盖率", "上下文输入合计", "总处理 tokens", "缓存读占比"],
            scope_table_rows,
        )
    )
    lines.append("")
    if trailing_scope:
        lines.append("### 首次免费限额前 24 小时的分布（全部免费 SWE）")
        lines.append("")
        lines.append(
            md_table(
                ["类别", "tokens", "说明"],
                [
                    ["普通输入/写入", fmt_int(trailing_scope["input_tokens"]), f"占上下文输入 {fmt_share(trailing_scope['uncached_input_share'])}"],
                    ["缓存读取", fmt_int(trailing_scope["cache_read_tokens"]), f"占上下文输入 {fmt_share(trailing_scope['cache_read_share'])}"],
                    ["缓存写入（仅已上报部分）", fmt_int(trailing_scope["cache_creation_tokens"]), f"占上下文输入 {fmt_share(trailing_scope['cache_creation_share'])}；字段覆盖率 {fmt_share((trailing_scope.get('cache_creation_reported_generations') or 0) / trailing_scope['generations']) if trailing_scope.get('generations') else '—'}"],
                    ["输出", fmt_int(trailing_scope["output_tokens"]), f"占总处理 tokens {fmt_share(trailing_scope['output_share'])}"],
                    ["上下文输入合计", fmt_int(trailing_scope["context_input_tokens"]), "input + cache read + cache creation"],
                    ["总处理 tokens", fmt_int(trailing_scope["total_tokens"]), "context input + output"],
                ],
            )
        )
        lines.append("")

    def append_distribution(title: str, scope_name: str) -> None:
        selected_projects = [row for row in projects if row["scope"] == scope_name]
        selected_models = [row for row in models if row["scope"] == scope_name]
        selected_sessions = [row for row in sessions if row["scope"] == scope_name]
        scope_summary = smap.get(scope_name, {})
        denominator = scope_summary.get("total_tokens") or 0

        lines.append(f"### {title}")
        lines.append("")
        if scope_summary.get("start_local") and scope_summary.get("end_local"):
            lines.append(f"窗口：`{scope_summary['start_local']}` → `{scope_summary['end_local']}`。")
            lines.append("")

        project_rows = []
        for row in _top(selected_projects, count=12):
            share = row["total_tokens"] / denominator if denominator else None
            project_rows.append(
                [
                    row["project_name"],
                    fmt_int(row["total_tokens"]),
                    fmt_share(share),
                    fmt_int(row["generations"]),
                    fmt_int(row["input_tokens"]),
                    fmt_int(row["output_tokens"]),
                    fmt_int(row["cache_read_tokens"]),
                    fmt_int(row["cache_creation_tokens"]),
                    fmt_share(row["cache_read_share"]),
                    fmt_float(row["avg_output_tps"]),
                    fmt_float(row.get("peak_minute_total_tps")),
                    row.get("peak_minute_local") or "—",
                ]
            )
        lines.append("#### 按项目")
        lines.append("")
        lines.append(
            md_table(
                ["项目", "total", "占比", "gen", "输入", "输出", "缓存读", "缓存写(已报)", "缓存读率", "平均输出 tok/s", "峰值分钟 total tok/s", "峰值分钟"],
                project_rows,
            )
        )
        lines.append("")

        model_rows = []
        for row in _top(selected_models, count=10):
            share = row["total_tokens"] / denominator if denominator else None
            model_rows.append(
                [
                    row["generation_model"],
                    fmt_int(row["total_tokens"]),
                    fmt_share(share),
                    fmt_int(row["generations"]),
                    fmt_int(row["input_tokens"]),
                    fmt_int(row["output_tokens"]),
                    fmt_int(row["cache_read_tokens"]),
                    fmt_int(row["cache_creation_tokens"]),
                    fmt_share(row["cache_read_share"]),
                    fmt_float(row["avg_output_tps"]),
                    fmt_float(row["p95_total_time_ms"], 0),
                ]
            )
        lines.append("#### 按 generation_model")
        lines.append("")
        lines.append(
            md_table(
                ["模型", "total", "占比", "gen", "输入", "输出", "缓存读", "缓存写(已报)", "缓存读率", "平均输出 tok/s", "p95 时长 ms"],
                model_rows,
            )
        )
        lines.append("")

        session_rows = []
        for row in _top(selected_sessions, count=10):
            share = row["total_tokens"] / denominator if denominator else None
            session_rows.append(
                [
                    row["session_id"],
                    row["project_name"],
                    row.get("models") or "—",
                    fmt_int(row["total_tokens"]),
                    fmt_share(share),
                    fmt_int(row["generations"]),
                    fmt_share(row["cache_read_share"]),
                    fmt_float(row["avg_output_tps"]),
                ]
            )
        lines.append("#### 按 session（Top 10）")
        lines.append("")
        lines.append(md_table(["session", "项目", "模型", "total", "占比", "gen", "缓存读率", "平均输出 tok/s"], session_rows))
        lines.append("")

    lines.append("## 5. 设备、账号、项目、模型与会话分布")
    lines.append("")
    lines.append("Markdown 报告为避免持久化会话标题，session 列保留内部 id；localhost WebUI 的 Session Top 会在运行时映射为用户可见标题。账号显示为 opaque id/团队名，不写入登录邮箱。")
    lines.append("")

    def append_dimension_tables() -> None:
        for scope_name, title in (("current_day_all", "今天（自然日）"), ("all_history_all", "全部已导入历史")):
            device_rows = [row for row in devices if row.get("scope") == scope_name]
            account_rows = [row for row in accounts if row.get("scope") == scope_name]
            cross_rows = [row for row in device_accounts if row.get("scope") == scope_name]
            lines.append(f"### 设备 / 账号聚合：{title}")
            lines.append("")
            lines.append("#### 按设备")
            lines.append("")
            lines.append(
                md_table(
                    ["设备", "设备 id", "total", "gen", "session", "账号数", "输入", "输出", "缓存读", "最近 generation"],
                    [
                        [
                            row.get("device_label") or row.get("device_id"),
                            row.get("device_id"),
                            fmt_int(row.get("total_tokens")),
                            fmt_int(row.get("generations")),
                            fmt_int(row.get("sessions")),
                            fmt_int(row.get("accounts")),
                            fmt_int(row.get("input_tokens")),
                            fmt_int(row.get("output_tokens")),
                            fmt_int(row.get("cache_read_tokens")),
                            row.get("last_finished_at_local") or "—",
                        ]
                        for row in _top(device_rows, count=20)
                    ],
                )
            )
            lines.append("")
            lines.append("#### 按账号")
            lines.append("")
            lines.append(
                md_table(
                    ["账号", "账号 key", "total", "gen", "session", "设备数", "输入", "输出", "缓存读", "最近 generation"],
                    [
                        [
                            row.get("account_label") or row.get("account_key"),
                            row.get("account_key"),
                            fmt_int(row.get("total_tokens")),
                            fmt_int(row.get("generations")),
                            fmt_int(row.get("sessions")),
                            fmt_int(row.get("devices")),
                            fmt_int(row.get("input_tokens")),
                            fmt_int(row.get("output_tokens")),
                            fmt_int(row.get("cache_read_tokens")),
                            row.get("last_finished_at_local") or "—",
                        ]
                        for row in _top(account_rows, count=20)
                    ],
                )
            )
            lines.append("")
            lines.append("#### 设备 × 账号")
            lines.append("")
            lines.append(
                md_table(
                    ["设备", "账号", "total", "gen", "session", "输入", "输出", "缓存读"],
                    [
                        [
                            row.get("device_label") or row.get("device_id"),
                            row.get("account_label") or row.get("account_key"),
                            fmt_int(row.get("total_tokens")),
                            fmt_int(row.get("generations")),
                            fmt_int(row.get("sessions")),
                            fmt_int(row.get("input_tokens")),
                            fmt_int(row.get("output_tokens")),
                            fmt_int(row.get("cache_read_tokens")),
                        ]
                        for row in _top(cross_rows, count=20)
                    ],
                )
            )
            lines.append("")

    append_dimension_tables()
    append_distribution("今天（自然日）", "current_day_all")
    append_distribution("首次限额前 24 小时", "trailing_24h_to_limit_all")

    lines.append("## 6. 速率分析")
    lines.append("")
    if trailing_start is not None and trailing_end is not None:
        scoped_hours = [
            row for row in hourly if trailing_start <= int(row["bucket_epoch"]) < trailing_end and row.get("generations")
        ]
        hour_rows = []
        for row in _top(scoped_hours, count=10):
            hour_rows.append(
                [
                    row["hour_key"],
                    fmt_int(row["total_tokens"]),
                    fmt_float(row["total_tokens"] / 3600.0),
                    fmt_int(row["output_tokens"]),
                    fmt_float(row["output_tokens"] / 3600.0),
                    fmt_int(row["generations"]),
                ]
            )
        lines.append("### 限额前 24 小时：最高 token 用量小时（按 total tokens 排序）")
        lines.append("")
        lines.append(md_table(["小时", "total", "total tok/s", "输出", "输出 tok/s", "generation"], hour_rows))
        lines.append("")

        scoped_minutes = [
            row for row in project_minute if trailing_start <= int(row["bucket_epoch"]) < trailing_end and row.get("generations")
        ]
        minute_rows = []
        for row in _top(scoped_minutes, count=15):
            minute_rows.append(
                [
                    row["minute_key"],
                    row["project_name"],
                    fmt_int(row["total_tokens"]),
                    fmt_float(row.get("total_tokens_per_sec")),
                    fmt_int(row["input_tokens"]),
                    fmt_int(row["output_tokens"]),
                    fmt_float(row.get("output_tokens_per_sec")),
                    fmt_int(row["cache_read_tokens"]),
                    fmt_int(row["cache_creation_tokens"]),
                    fmt_int(row["generations"]),
                ]
            )
        lines.append("### 限额前 24 小时：最高 token 用量分钟（按项目分钟聚合）")
        lines.append("")
        lines.append(
            md_table(
                ["分钟", "项目", "total", "total tok/s", "输入", "输出", "输出 tok/s", "缓存读", "缓存写", "gen"],
                minute_rows,
            )
        )
        lines.append("")
    lines.append("说明：分钟/小时 `tok/s` 是归因到 generation 完成时间后的桶内平均速率（桶 token 数 ÷ 桶秒数），适合观察负载峰值；`平均输出 tok/s` 则是按每次 generation 的实际生成时长加权。")
    lines.append("")

    lines.append("## 7. 日 / 周 / 月汇总")
    lines.append("")

    def period_rows(rows: list[dict[str, Any]], key: str = "period_key") -> list[list[Any]]:
        return [
            [
                row[key],
                fmt_int(row["generations"]),
                fmt_int(row["input_tokens"]),
                fmt_int(row["output_tokens"]),
                fmt_int(row["cache_read_tokens"]),
                fmt_int(row["cache_creation_tokens"]),
                fmt_share((row.get("cache_creation_reported_generations") or 0) / row["generations"]) if row.get("generations") else "—",
                fmt_int(row["context_input_tokens"]),
                fmt_int(row["total_tokens"]),
                fmt_share(row["cache_read_share"]),
                "是" if row.get("is_partial") else "否",
            ]
            for row in rows
        ]

    lines.append("### 按日")
    lines.append("")
    lines.append(md_table(["日期", "gen", "输入", "输出", "缓存读", "缓存写", "上下文输入", "total", "缓存读率", "边界/进行中"], period_rows(daily)))
    lines.append("")
    lines.append("### 按 ISO 周")
    lines.append("")
    lines.append(md_table(["周", "gen", "输入", "输出", "缓存读", "缓存写", "上下文输入", "total", "缓存读率", "边界/进行中"], period_rows(weekly)))
    lines.append("")
    lines.append("### 按月")
    lines.append("")
    lines.append(md_table(["月", "gen", "输入", "输出", "缓存读", "缓存写", "上下文输入", "total", "缓存读率", "边界/进行中"], period_rows(monthly)))
    lines.append("")

    lines.append("## 8. 同环比分析")
    lines.append("")
    lines.append("- 环比：相邻上一统计周期（日←前一日、周←前一周、月←前一月）。")
    lines.append("- 周同比（仅日表）：同一星期几的前一周，适合观测星期周期。")
    lines.append("- 同比：上一年同一日期/周/月。当前本地记录从 2026-11-17 才开始，尚无上年对照，所以同比目前不可比。")
    lines.append("- 百分比基数为 `total_tokens = context_input_tokens + output_tokens`；上一周期为 0 或缺失时不强行计算。")
    lines.append("")

    def compare_rows(period_type: str, count: int | None = None) -> list[list[Any]]:
        rows = [row for row in comparisons if row["period_type"] == period_type]
        rows.sort(key=lambda row: row["period_key"])
        if count is not None:
            rows = rows[-count:]
        return [
            [
                row["period_key"],
                fmt_int(row["total_tokens"]),
                fmt_int(row["generations"]),
                row.get("prev_period_key") or "—",
                fmt_change(row.get("prev_change_pct"), row.get("prev_total_tokens")),
                row.get("week_ago_period_key") or "—",
                fmt_change(row.get("week_ago_change_pct"), row.get("week_ago_total_tokens")),
                row.get("year_ago_period_key") or "—",
                fmt_change(row.get("year_ago_change_pct"), row.get("year_ago_total_tokens")),
                "是" if row.get("is_partial") else "否",
            ]
            for row in rows
        ]

    lines.append("### 日环比 / 周同比 / 年同比")
    lines.append("")
    lines.append(md_table(["日期", "total", "gen", "环比基期", "环比", "周同比基期", "周同比", "年同比基期", "年同比", "边界/进行中"], compare_rows("daily")))
    lines.append("")
    lines.append("### 周环比 / 年同比")
    lines.append("")
    weekly_compare = [row[:5] + row[7:] for row in compare_rows("weekly")]
    lines.append(md_table(["周", "total", "gen", "环比基期", "环比", "年同比基期", "年同比", "边界/进行中"], weekly_compare))
    lines.append("")
    lines.append("### 月环比 / 年同比")
    lines.append("")
    monthly_compare = [row[:5] + row[7:] for row in compare_rows("monthly")]
    lines.append(md_table(["月", "total", "gen", "环比基期", "环比", "年同比基期", "年同比", "边界/进行中"], monthly_compare))
    lines.append("")

    lines.append("## 9. SQLite 数据表")
    lines.append("")
    lines.append("所有明细与聚合结果均写入 `data/devin_tokens.sqlite`，不写 CSV。常用表：")
    lines.append("")
    lines.append(
        md_table(
            ["表", "内容"],
            [
                ["usage_events", "单设备按 request_id 去重后的 generation 明细；event_key 绑定 device_id，含账号归因；无 prompt/正文/工具内容"],
                ["devices / accounts", "设备与账号维度元数据；账号标签默认去除邮箱"],
                ["summary_device / summary_account / summary_device_account", "各口径下按设备、按账号、按设备×账号聚合"],
                ["rate_limit_events", "逐条 rate limit 日志证据"],
                ["rate_limit_episodes", "按 reset 时间折叠后的限额事件"],
                ["summary_scopes", "今天（自然日）、限额日截至限额、限额前 24h、限额日全量、全部历史等核心口径"],
                ["summary_project / summary_model / summary_session", "各口径下项目、模型、会话分布"],
                ["usage_daily / usage_weekly / usage_monthly", "零填充的日/周/月汇总"],
                ["usage_hourly / usage_minute / usage_project_minute", "小时、分钟、项目分钟速率序列"],
                ["period_comparisons", "日/周/月环比、周同比与年同比字段"],
                ["rate_limit_recovery", "相邻两次限额的间隔、reset后消耗、单窗口/滑动平滑恢复速率"],
                ["rate_limit_windows", "每次免费限额命中时的滚动24h与自然日累计对照（仅免费 SWE）"],
                ["usage_quota_events / usage_quota_episodes / usage_quota_windows", "付费 usage quota 日志、折叠事件与付费 Claude 用量对照窗口"],
                ["import_runs", "每次导入的行数、去重、数据质量与源文件元数据"],
            ],
        )
    )
    lines.append("")
    lines.append("## 10. 重要限制")
    lines.append("")
    lines.append("1. 这里的 token 是 Devin 客户端落盘的 generation metrics，不等同于账单；免费额度可能使用服务端未暴露的权重、窗口或模型分组。尤其是 `cache_creation_tokens` 在 SWE 系列 generation 中不上报（`null`），本报告把它按 0 汇总但同时给出字段覆盖率；不要把该 0 解读为服务端一定没有缓存写入。")
    lines.append("2. 限额日志没有模型名，也不能直接证明限额阈值；只能用错误时间和限额前成功 generation 推断触发点。两次限额恢复速率是按“reset后完成的 generation 恰好耗尽恢复额度”这一近似假设折算的等效速率；服务端可能按模型、请求数或隐藏权重计费，因此它不是官方配额恢复速率。")
    lines.append("3. Devin 消息树存在复制行；已经按 `request_id` 去重。若同一请求在服务端重试但客户端未落 metrics，则本地数据无法观测。")
    lines.append("4. 速率桶按 generation 完成时间归因，不会把长 generation 跨分钟摊分；因此分钟峰值适合比较负载热点，不是严格实时流量曲线。")
    lines.append("5. 账号归因是本地证据的 best-effort：优先使用 Devin desktopShell 的 session→org 注解；没有注解的新 session 使用导入时 active account fallback。Devin 本地数据不能可靠区分同一 org 下不同登录用户的历史切换。跨设备周期表按生成报告设备的本机时区重算 epoch；各设备的 `finished_at_local` 仍是原始观察时区。")
    lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path

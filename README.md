# Devin Token Analytics

本仓库从本机 Devin Desktop/CLI 的本地记录中提取 token 用量，写入 SQLite，并生成中文 Markdown 分析报告。当前重点问题是：

- Devin free model rate limit 的首次命中时间与服务端提示重置时间；
- 当天截至 limit、limit 前最近 24 小时、当天全量、全部已导入历史的 token 分布；
- 普通输入/写入、输出、缓存读取、缓存写入（已上报部分）；
- 项目、模型、session、小时、分钟与项目分钟速率分布；
- 日/周/月汇总及环比、周同比、年同比字段；
- 相邻两次 free model 限额之间的时间间隔、reset 后 token 消耗、单窗口与滑动平滑等效恢复速率；
- 限额命中时的 24h 滑动窗口与自然日累计对照，用于评估可能的上限口径；
- WebUI 中按日/周/月选择具体周期，并查看对应环比、上周/上月/去年同期；
- WebUI token 精确/示意显示切换（示意：K/m/b）与 UTC / UTC+8 时间显示切换。

## 隐私边界

本工具**不会**导出 prompt、assistant 正文、工具输入/输出、会话标题或代码内容。`usage_events` 只保留 request/session 标识、时间、模型、项目路径与 token/延迟指标。

`cache_creation_tokens` 对 SWE 系列 generation 当前基本为 `null`。SQLite 和报告中的“缓存写入”只是已上报部分；不能把 SWE 行中的 0 理解为服务端一定没有发生缓存写入。报告同时给出字段覆盖率。

## 环境要求

- Windows 本机已安装 Devin，并存在 `%APPDATA%\Devin\cli\sessions.db`；
- Python 运行与测试必须通过 [uv](https://docs.astral.sh/uv/) 管理的本项目虚拟环境，不依赖、不污染全局 Python；
- 无第三方运行时 Python 依赖，仅使用标准库。

## 初始化与运行

在仓库根目录执行：

```bash
uv sync
uv run devin-tokens all
```

也可以使用仓库脚本入口（效果相同）：

```bash
uv run python scripts/devin_tokens.py all
```

输出：

- SQLite：`data/devin_tokens.sqlite`
- 中文报告：`reports/devin_token_report.md`

重复执行会重新扫描 Devin 当前本地记录，重建明细与聚合表；`import_runs` 会保留每次导入审计记录。

## WebUI

生成数据后启动本地 WebUI：

```bash
uv run devin-tokens serve
```

默认地址是 <http://127.0.0.1:8765/>。界面分为“总览 / 周期分析 / 限流分析”三个页面；“同步数据”按钮会增量合并源数据库中截至上一完整分钟的 generation，并重算聚合与报告。WebUI 使用原生 HTML/CSS/JavaScript，后端仅使用 Python 标准库；接口直接查询 `data/devin_tokens.sqlite`，不需要 CSV 或额外前端依赖。可用 `--host` / `--port` 修改监听地址，默认只绑定 localhost。

## 测试与验证

```bash
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
```

不要在项目外直接使用全局 `python` 运行本项目；统一使用 `uv run`，确保解释器和包来自 `.venv`。`.venv/` 已加入 `.gitignore`，不得提交。

## 自定义数据源或输出位置

```bash
uv run devin-tokens all \
  --db-path "$USERPROFILE/AppData/Roaming/Devin/cli/sessions.db" \
  --log-dir "$USERPROFILE/AppData/Roaming/Devin/cli/logs" \
  --sqlite-path data/devin_tokens.sqlite \
  --report-path reports/devin_token_report.md
```

## SQLite 主要表

| 表 | 内容 |
|---|---|
| `usage_events` | 按 `request_id` 去重后的 generation 明细 |
| `rate_limit_events` | 逐条 free model rate limit 日志证据 |
| `rate_limit_episodes` | 按 reset 时间折叠后的限额事件 |
| `summary_scopes` | 今天截至 limit、limit 前 24h、今天全量、全部历史等口径 |
| `summary_project` / `summary_model` / `summary_session` | 各口径下项目/模型/session 汇总 |
| `usage_daily` / `usage_weekly` / `usage_monthly` | 零填充日/周/月汇总 |
| `usage_hourly` / `usage_minute` / `usage_project_minute` | 小时、分钟、项目分钟速率序列 |
| `period_comparisons` | 日/周/月环比、周同比、年同比字段 |
| `rate_limit_recovery` | 相邻限额间隔、reset 后消耗、单窗口/平滑恢复速率 |
| `rate_limit_windows` | 每次限额命中时的滚动24h与自然日累计对照 |
| `import_runs` | 导入审计与数据质量统计 |

## Token 口径

```text
context_input_tokens = input_tokens + cache_read_tokens + cache_creation_tokens
total_tokens         = context_input_tokens + output_tokens
```

`total_tokens` 是模型侧总处理量，不是厂商账单口径；免费限额可能使用服务端未暴露的权重、窗口或模型分组。速率桶按 generation 完成时间归因，分钟/小时 `tok/s` 是桶内 token 数除以桶秒数。`rate_limit_recovery` 的“估算恢复 total/h”是 reset 后完成 generation 消耗除以实际可运行小时数的观察折算值，不是官方配额恢复速率。周期分析中的“上月同期”对不存在日数会回退到上月最后一日并明确备注；超出本地导入范围的参考周期不会按 0 计算。

# ARCHITECTURE

## 模块边界

| 模块 | 职责 |
|---|---|
| `extract.py` | 只读扫描 Devin `sessions.db` 与 CLI logs；抽取隐私安全的最小事实；不写对话内容 |
| `db.py` | SQLite schema、索引、导入替换、聚合表替换 |
| `analyze.py` | token 汇总、scope、项目/模型/session、period、bucket、同环比 |
| `report.py` | 中文 Markdown 报告 |
| `cli.py` | `import` / `analyze` / `report` / `all` / `serve` 编排 |
| `webserver.py` + `web/` | localhost WebUI；JSON API 直接查询 SQLite，前端为原生 HTML/CSS/JS |
| `scripts/devin_tokens.py` | 源码树开发入口 |
| `notebooks/` | 可选交互式查看，不作为唯一真相 |

## 数据流

```text
Devin sessions.db + cli/logs
        │
        ▼
extract.py（去 content，request_id 去重）
        │
        ▼
usage_events / rate_limit_events / rate_limit_episodes
        │
        ▼
analyze.py
        │
        ▼
summary_* / usage_* / period_comparisons / rate_limit_recovery
        │
        ▼
reports/devin_token_report.md
```

## 核心 schema 设计

`usage_events.request_id` 是主键。每行保留：

- session/project/model/finish_reason；
- started/finished UTC、finished local、epoch、local date；
- input/output/cache read/cache creation/context/total tokens；
- 每个 token 字段是否被源数据上报；
- ttft/total time/tpot/reported tps 与派生速率；
- rows_seen 与 usage_conflict 用于数据质量。

聚合表采用可重建 derived data。每次 `all` 会全量替换明细和聚合表；`import_runs` 追加审计记录。

## 时间设计

源数据库 `created_at` 为 Unix 秒；generation metadata 使用 UTC ISO 字符串且可能含纳秒。系统统一裁到微秒并转 UTC epoch。报告按本机时区显示。

速率序列按 generation 完成时间落入分钟/小时桶，不把长时间 generation 跨桶摊分。这是明确口径，避免伪精确。

## WebUI

`serve` 默认只绑定 `127.0.0.1`。`/api/dashboard` 每次请求直接查询 SQLite，因此 WebUI 不需要复制一份 JSON 数据，也不会引入 CSV。静态前端无外部 CDN 依赖。

## 安全与隐私

- 只读源数据库；如只读连接失败则复制到临时 snapshot 再读。
- 不复制源库到仓库。
- 不导出 message content、thinking、tool_calls、session title。
- SQLite 输出在仓库内，因为它不含对话正文；如未来要发布远端，应重新审查项目路径和 session id 是否可公开。

## 错误处理与恢复

- 源库缺失：CLI 退出码 2 并提示路径。
- 坏 gzip/不可读日志：跳过该文件，不阻断 usage 导入。
- usage metrics 冲突：保留最早行并在 `usage_conflict`/import stats 中计数。
- schema additive 变化：用 `ALTER TABLE ADD COLUMN` 补充非主键列。

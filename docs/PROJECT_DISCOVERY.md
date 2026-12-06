# PROJECT_DISCOVERY

## 事实

- 用户要求在 `E:\github` 新建 git 仓库，统计 Devin token 用量。
- 本机 Devin 数据源位于 `%APPDATA%\Devin\cli\sessions.db`，其中 `message_nodes.chat_message` 的 assistant metadata 含 `request_id`、`generation_model`、`metrics.input_tokens/output_tokens/cache_read_tokens/cache_creation_tokens/context_input_tokens`、延迟与 tokens/sec。
- 同一 generation 会在消息树中复制多行；实测按全局 `request_id` 去重后才是唯一 generation 数。
- free model rate limit 证据位于 `%APPDATA%\Devin\cli\logs\devin_*.log`：`Reached free model rate limit...`。
- 用户明确要求数据写 SQLite，不写 CSV；Python 项目使用 uv 管理虚拟环境，运行环境不提交。

## 用户目标

1. 查明 2026-11-27 swe-2.1/free model 限额首次命中时间，不能只知道“8点半左右”。
2. 统计当天以及截至 limit 最近 24 小时的 token 用量和分布。
3. 分布至少覆盖普通输入/写入、输出、缓存读取、缓存写入。
4. 做项目、速率、日/周/月、同环比等常用分析。
5. 先跑通今天，再导入最近全部有记录的数据。

## 技术判断

| 项 | 判断 | 置信度 |
|---|---|---|
| 语言 | Python，原因是 SQLite/JSON/gzip 标准库即可完整处理 | 高 |
| 包管理 | uv + `.venv`，不用全局 Python | 高（用户明确指定） |
| 持久化 | SQLite，单一文件、事务、本地查询和聚合都合适 | 高（用户明确指定） |
| 原始内容 | 不导出 prompt/正文/工具负载/标题，降低隐私风险 | 高 |
| 前端 | 初始判断无 UI；后续已按用户需求扩展为 localhost WebUI + Markdown + SQLite，WebUI 不引入外部 CDN | 高 |

## 关键不确定性与处理

- 限额日志不写模型名：报告保留这一事实，并用限额前最后一次成功 generation 推断上下文，但不把推断写成服务端事实。
- `cache_creation_tokens` 对 SWE 系列为 `null`：按已上报值汇总，同时输出覆盖率；不能声称为真实零值。
- 免费限额阈值/窗口未在本地暴露：只报告观测用量，不编造阈值。

## 当前结论

首次观察到的 free model rate limit 为 2026-11-27 20:19:24（本地 UTC+8），不是约 20:30；服务端提示 22:01:00（本地）重置。详细结果见 `reports/devin_token_report.md`。

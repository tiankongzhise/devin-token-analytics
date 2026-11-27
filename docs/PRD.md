# PRD

## 用户与场景

用户是本机 Devin 使用者，希望在 free model rate limit 后回答“到底用了多少 token、用在哪些项目、什么时候触发限额”。使用场景是本地单机分析，不需要服务端、多用户或实时后台服务。

## 范围

### 必须做

- 从 Devin `sessions.db` 提取 assistant generation metrics；
- 按 `request_id` 去重；
- 扫描 Devin CLI 日志中的 free model rate limit；
- 数据写 SQLite；
- 输出今天截至 limit、limit 前 24h、今天全量、全部历史；
- 输出输入/输出/缓存读/缓存写、项目、模型、session、小时/分钟速率；
- 输出日/周/月和同环比；
- 生成中文 Markdown 报告和 localhost WebUI；
- 对相邻限额计算命中间隔、reset 后消耗、等效每小时恢复速率；
- 使用 uv 虚拟环境运行与测试。

### 不做 / 非目标

- 不上传数据、不访问 Devin 云端账单 API；
- 不导出对话正文、prompt、工具负载或会话标题；
- 不假装知道服务端未暴露的限额阈值和计费权重；
- 不写 CSV 作为数据存储格式；
- 无产品 UI、无数据库服务、无多用户权限系统。

## 验收标准

1. `uv run devin-tokens all` 能从本机数据重建 `data/devin_tokens.sqlite` 和 `reports/devin_token_report.md`。
2. 报告显示首次 limit 的本地/UTC 时间、reset 时间、证据文件和行号。
3. 报告包含当天截至 limit、limit 前 24h、今天全量、全部历史的输入/输出/缓存读/缓存写/上下文输入/总处理 tokens。
4. SQLite 中存在明细、limit、scope、项目、模型、session、日/周/月、小时/分钟、同环比、限额恢复分析表。
5. `uv run devin-tokens serve` 能提供 WebUI。
6. 测试通过，且不依赖全局 Python。

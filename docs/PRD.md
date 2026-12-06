# PRD

## 用户与场景

用户是本机/多设备 Devin 使用者，希望在 free model rate limit 后回答“到底用了多少 token、用在哪些设备/账号/项目、什么时候触发限额”。每台设备仍以本地 SQLite 为主存储；可选 PostgreSQL 仅作为异步最终一致交换层，不要求实时同步，也不能让远端故障阻断本地分析。WebUI 可以作为本机后台静默进程运行，避免前台终端窗口被误关闭。

## 范围

### 必须做

- 从 Devin `sessions.db` 提取 assistant generation metrics；
- 按 `request_id` 去重；
- 扫描 Devin CLI 日志中的 free model rate limit 和付费 daily/weekly usage quota，并作为两类独立机制展示；
- 数据写 SQLite；
- 输出今天（本机自然日）全量、限额日截至 limit、limit 前 24h、限额日全量、全部历史；
- 输出输入/输出/缓存读/缓存写、项目、模型、session、小时/分钟速率；
- 输出日/周/月和同环比；
- 生成中文 Markdown 报告和 localhost WebUI；
- 提供 Windows 一键后台静默启动入口，并在 WebUI 内提供显式关闭服务按钮；
- 在 WebUI 提供便携迁移包生成入口，按用户选择的文件夹输出可复制到第二台 Windows 设备的二进制、非秘密配置、安装脚本和可选加密凭据迁移包；
- 对相邻免费限额计算命中间隔、reset 后免费 SWE 消耗、等效每小时恢复速率；
- 对付费 quota 命中计算 paid Claude 的 rolling/本地日历对照窗口，但不估算官方 reset；
- 增加设备与账号维度，支持按设备、按账号、按设备×账号聚合；
- 可选 PostgreSQL 双向最终一致同步：本机事实先落 SQLite/outbox，异步推送并拉取其他设备事实，失败可重试且不阻断本地功能；
- 使用 uv 虚拟环境运行与测试。

### 不做 / 非目标

- 不访问 Devin 云端账单 API；除用户显式配置的 PostgreSQL 交换层外不上传数据；
- 不把对话正文、prompt、工具负载、会话标题、登录邮箱或认证秘密写入 SQLite、PostgreSQL、报告或其他可提交产物；session 标题只允许作为 localhost WebUI 的运行时显示注释；
- 不假装知道服务端未暴露的限额阈值和计费权重；
- 不写 CSV 作为数据存储格式；
- 不代为部署或运维 PostgreSQL，也不做面向生产多用户系统的动态权限管理；只提供管理员手动执行的建库/建角色/正向授权 SQL 资产，应用不自动执行这些 SQL。严格跨库连接级隔离属于数据库管理员的集群或 `pg_hba.conf` 边界。不做开机自启或系统服务注册。

## 验收标准

1. `uv run devin-tokens all` 能从本机数据重建 `data/devin_tokens.sqlite` 和 `reports/devin_token_report.md`。
2. 报告显示首次 limit 的本地/UTC 时间、reset 时间、证据文件和行号。
3. 报告包含今天（本机自然日）全量、限额日截至 limit、limit 前 24h、限额日全量、全部历史的输入/输出/缓存读/缓存写/上下文输入/总处理 tokens。
4. SQLite 中存在明细、limit、scope、项目、模型、session、日/周/月、小时/分钟、同环比、限额恢复分析表。
5. `uv run devin-tokens serve` 能提供 WebUI，并分区展示 free rate limit 与付费 usage quota。
6. WebUI Session Top 以用户在 Devin 侧栏可见的 session 标题显示，内部 session id 仅作 tooltip/API 信息；标题不写入 SQLite 或 Markdown 报告。
7. 桌面 `Devin Token WebUI.lnk` 启动的 WebUI 不留下常驻前台 cmd/PowerShell 窗口，重复启动不产生多份服务，WebUI“关闭服务”按钮能终止后台进程；`scripts/install-webui-shortcut.ps1` 可自动生成该桌面快捷方式。
8. free-limit 恢复/窗口统计不混入 Claude；paid-quota 窗口统计不混入 SWE。
9. 报告/WebUI 能按设备、账号、设备×账号展示聚合；账号标签不暴露邮箱，并明确 best-effort 归因边界。
10. 配置 PostgreSQL 后本机 outbox 可幂等推送，其他设备事实可拉回本地；未配置或连接失败时本地 pipeline 仍完整可用。
11. `scripts/pgsql/` SQL 能由管理员手动完成项目库/schema/角色/正向授权；日常同步账号不执行 DDL，只有显式 `--pg-manage-schema` 的管理员/迁移 DSN 能执行 additive migration。
12. WebUI 迁移包入口能在指定文件夹生成完整便携迁移包，manifest 与文件 hash 一致，且不包含 `data/`、`reports/`、SQLite/WAL/SHM、明文数据库密码或迁移口令。
13. 测试通过，且不依赖全局 Python。

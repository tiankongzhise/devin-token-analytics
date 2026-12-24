# ARCHITECTURE

## 模块边界

| 模块 | 职责 |
|---|---|
| `extract.py` | 只读扫描 Devin `sessions.db` 与 CLI logs；抽取隐私安全的最小事实；不写对话内容 |
| `identity.py` | 解析 Devin installation id、account/org opaque id、session→org 注解；生成设备命名空间 event key 与 best-effort 账号归因 |
| `config.py` | CLI/环境变量/本地忽略配置文件解析；PostgreSQL DSN 不进入仓库 |
| `db.py` | SQLite schema、additive migration、设备作用域导入替换、outbox 队列、聚合表替换 |
| `pgsql_sync.py` | PostgreSQL 只读 schema readiness 检查、显式 opt-in DDL migration、幂等 upsert 推送、水位/overlap 拉取、周期全 key 对账、后台 worker |
| `analyze.py` | 原 Python 聚合参考实现：token 汇总、scope、设备/账号/项目/模型/session、period、bucket、同环比；限额窗口按服务端账号维度分组（同一账号跨设备共享）；保留为人工校对基准 |
| `analyze_fast.py` | 生产分析实现：事件一次性规范化、维度汇总单遍聚合、分钟/小时/项目分钟 bucket 由 SQLite 预聚合 additive metrics 后在 Python 内补齐分位数；输出契约与 `analyze.py` 保持一致 |
| `analysis_check.py` | 手动一致性校对：同一 reference time 下运行原 Python 聚合与优化实现，递归比较全部分析表/context，返回“一致通过”或“不一致异常”及差异路径 |
| `pricing.py` + `pricing_data.py` + `pricing_snapshot.py` | 标准 API 成本折算：Devin 官方定价快照（`scripts/generate_pricing_snapshot.py` 是生成器入口，核心获取/合并/校验/原子写入逻辑在 `pricing_snapshot.py`，含费率与 cost_tier 计费类别）、模型费率解析（精确/fusion lead/家族回退，类别随解析继承）、按日×模型查询时成本聚合并按 free/usage/unpriced 拆分；不写派生表 |
| `report.py` | 中文 Markdown 报告 |
| `cli.py` | `import` / `analyze` / `report` / `sync` / `all` / `serve` 编排 |
| `webserver.py` + `web/` | localhost WebUI；JSON API 直接查询 SQLite，前端为原生 HTML/CSS/JS；session 标题仅作运行时显示注释 |
| `portable_bundle.py` + `templates/portable/` | 生成跨设备便携迁移包；复制构建二进制、非秘密配置、图标和安装模板，写 SHA256 manifest，不复制分析数据 |
| `tools/pg-cred-migrate/` | 独立零依赖 Go 凭据迁移工具；从 Windows 凭据管理器读取三个分级凭据，生成/导入一次性 AES-256-GCM 加密迁移包 |
| `scripts/webui_service.py` + `scripts/start-webui.ps1` + `scripts/install-webui-shortcut.ps1` | Windows 后台静默 WebUI 启动、桌面一键快捷方式、状态检查与停止；不产生常驻前台 cmd/PowerShell 窗口 |
| `scripts/devin_tokens.py` | 源码树开发入口 |
| `scripts/pgsql/*.sql` | 由管理员手动执行的 PostgreSQL 建库、建角色与正向授权资产；应用不读取或自动执行 |
| `notebooks/` | 可选交互式查看，不作为唯一真相 |

## 数据流

```text
Devin sessions.db + cli/logs + Devin local account metadata
        │
        ▼
extract.py（去 content，单设备 request_id 去重）
        │
        ▼
identity.py（device namespace + best-effort account attribution）
        │
        ▼
SQLite facts + sync_outbox ──push/pull──▶ PostgreSQL exchange schema
        │                                     │
        ▼                                     ▼
usage/rate/quota facts ◀────other devices' immutable replicated facts
        │
        ▼
analyze_fast.py（设备/账号维度纳入所有聚合；限额窗口按 account 分组以匹配共享限额；analyze.py 保留为校对基准）
        │
        ▼
summary_* / usage_* / period_comparisons / rate_limit_recovery / usage_quota_windows
        │
        ▼
reports/devin_token_report.md + localhost WebUI
```

## 核心 schema 设计

`usage_events.event_key` 是主键，格式为 `usage:<sha256(device_id + request_id)>`。`request_id` 只在单设备内去重；全局唯一性由设备 namespace 保证。每行保留：

- device/account opaque dimension 与账号归因方式；
- session/project/model/finish_reason；
- started/finished UTC、finished local、epoch、local date；
- input/output/cache read/cache creation/context/total tokens；
- 每个 token 字段是否被源数据上报；
- ttft/total time/tpot/reported tps 与派生速率；
- rows_seen 与 usage_conflict 用于数据质量。

日志证据表同样使用设备 namespace 后的 `event_key`；episode 派生键还包含设备与账号，避免多设备/多账号 reset 时间相同造成冲突。`devices`/`accounts` 是可复制元数据，不包含邮箱或 auth token。

免费限额日志有两种形态：旧形态在 agent 控制循环内重试（`Transient inference error`/`Exhausted inference retries` 级联行）；新形态（CLI ~3000.18 起）以 `ACP: agent error (FreeModelLimit)` 投递到对话内展示，事件类型记为 `acp_free_model_limit`，同一投递常被 translator 镜像记录两次。新形态日志行无会话标识且限额为账号/设备级，因此 `rate_limit_episodes.session_ids` 由 `attribute_episode_sessions` 按命中前后免费模型 generation 活动证据推断（命中前 300s 至后 120s 内完成、或生成横跨命中点），无 usage 证据时回退到日志就近证据；日志归因只认 session_db 持久化行的 `for session <slug>`，toolbox exec 的 `session_id=` 行不参与。reset 时间是分钟精度 `(at HH:MM UTC)`；当 reset 分钟与命中同分钟（日志竞争）时不做 +1 天滚动，只有 reset 分钟明确早于命中 2 分钟以上才滚到次日。

全量 `import` 只替换 `device_id` 等于本机设备的事实；已经从 PostgreSQL 拉取的其他设备事实保持不动。新写入的本机事实在同一 SQLite transaction 内进入 `sync_outbox`。聚合表仍是可重建 derived data；`import_runs` 追加审计记录。

WebUI `/api/sync` 与全量 `import` 不同：usage extraction 从本机已导入的最大 `first_row_id` 回退固定 overlap 后扫描，只合并截至上一完整分钟的缺失 `event_key`；日志扫描状态保存在本地 `sync_meta.log_scan_state`，未变化的 `.log`/`.log.gz` 按 size/mtime 跳过，活跃普通日志从 byte offset+line number checkpoint 附近带少量 overlap 续扫，压缩轮换日志视为不可变且签名变化时才重扫。`sync_meta` 还记录 `analysis_dirty` 与 `analysis_local_date`：只有新事实、维度/episode 变化、PostgreSQL 拉入真实变化、首次/缺失聚合或跨过本机自然日边界时才重建分析表和报告；否则同步只追加 `import_runs` 审计并跳过 derived rebuild。分析重建使用 `analyze_fast.py`；原 `analyze.py` 不参与常态路径，专供 `/api/verify-analysis` 人工校对。

## PostgreSQL 双向最终一致

PostgreSQL 不是同步写入依赖；本机 SQLite 永远先成功落盘。同步协议只包含不可变事实与维度元数据的 upsert，不传播删除：

1. 本机事实写入 `sync_outbox`，`sync`/`all`/WebUI worker 批量读取；
2. 推送端在中心 schema 中执行 `INSERT ... ON CONFLICT DO UPDATE`，中心 `sync_seq` 来自共享 sequence；PostgreSQL 连接必须启用 autocommit，只有每个 upsert batch 的 `conn.transaction()` 是显式事务，避免 readiness SELECT 留下隐式外层事务而把推送降级成不会提交的 savepoint；只有连接在 batch 结束后回到 idle 才允许删除对应 outbox，否则保留并重试；
3. 拉取端保存 `pg_last_pull_seq`，按表拉取大于水位的行，并回退 `pull_overlap_seq` 条作为 overlap，缓解 sequence 分配顺序与事务可见性不完全一致的问题；
4. 首次拉取或显式 `--full-pg-sync` 会全 key 对账；默认按 `DEVIN_TOKENS_PG_SYNC_FULL_RECONCILE_SECONDS` 周期对账。对账只补缺/重发，不删除任何一侧数据；
5. 被拉取的远端行不会重新进入 outbox，避免复制风暴；只有本机新观察到的事实才会上行。拉取端按候选 key 精确比对现有行，完全相同的 overlap 行不会重写 SQLite、不会触发 episode rebuild，也不会把分析标脏；只有新增或真实变化的行才 upsert 并标记 `analysis_dirty`；
6. 网络、权限或 PostgreSQL 故障会把脱敏错误写入 `sync_meta` 并保留 outbox，本地 import/analyze/report/WebUI 继续可用。

PostgreSQL 权限分为人工初始化和运行时同步两层。`scripts/pgsql/01_cluster_init.sql` 与 `scripts/pgsql/02_project_privileges.sql` 只由管理员手动执行，采用正向授权，不做批量权限撤销，也不打开或修改其他数据库；应用代码不读取这些 SQL。日常 DSN 应对应运行时账号，只需要复制表 `SELECT/INSERT/UPDATE` 与 sequence `USAGE`，没有 DDL 或 `DELETE` 授权。`sync` 默认只做只读 schema readiness 检查；只有显式传入 `--pg-manage-schema` 时，才会用 migration/admin DSN 执行 additive DDL。详细操作步骤和严格跨库隔离边界见 `docs/POSTGRESQL_SETUP.md`。

账号归因规则：`session→org` 注解最优先；若注解 org 与当前 active org 相同，则使用当前 active account；否则构造 org-scoped `org-only:<org>` 账号 key。无注解 session 使用导入时 active account fallback，因为这比全局 unknown 更适合当前 Devin 本地数据的证据质量。`localSessionAnnotations.no-devin-account` 显式映射到 `no-devin-account`。这些 key 是本地聚合维度，不是服务端账单主体证明。

## 时间设计

源数据库 `created_at` 为 Unix 秒；generation metadata 使用 UTC ISO 字符串且可能含纳秒。系统统一裁到微秒并转 UTC epoch。报告和跨设备日/周/月聚合按执行分析的本机时区从 epoch 重算；事实行中的 `finished_at_local`/`finished_at_date_local` 是产生该事实的设备观察值。若设备处于不同时区，跨设备“本地日”边界由分析设备决定，这是当前明确的近似口径。

`current_day_*` scope 始终按生成分析时的本机自然日计算，并额外拆出 `current_day_free`（`swe-*`）与 `current_day_paid`（`claude-*`）；`today_through_limit_*`、`today_full_*` 是为兼容既有 key 保留的限额日口径，用户界面标签明确写作“限额日”。因此今天没有触发限额时，今日分布不会错误地沿用昨天/最近限额日窗口。

速率序列按 generation 完成时间落入分钟/小时桶，不把长时间 generation 跨桶摊分。这是明确口径，避免伪精确。

## WebUI

`serve` 默认只绑定 `127.0.0.1`。`/api/dashboard` 每次请求直接查询 SQLite，因此 WebUI 不需要复制一份 JSON 数据，也不会引入 CSV。静态前端无外部 CDN 依赖。配置 PostgreSQL 时，`serve` 同时启动 daemon sync worker；`/api/sync` 在完成本机增量合并后唤醒该 worker，而不是在 HTTP 请求内长时间等待远端数据库。设备/账号页展示聚合、pending outbox、最近同步错误和拉取水位。

`POST /api/verify-analysis` 是顶部「校对」按钮使用的手动验证接口，仅接受 loopback 客户端，并要求 `X-Devin-Token-Analytics-Verify-Analysis: confirmed` 自定义头，避免被浏览器跨站请求误触发成 CPU 密集型任务。它在同一固定 reference epoch 下完整运行 `analyze.py` 原 Python 参考聚合和 `analyze_fast.py` 优化聚合，递归比较全部 17 张分析表及 scope/context；响应 `consistent/status/message`、两种实现耗时、行数和最多前 30 条差异路径/值。前端把结果显式渲染为「一致通过」或「不一致异常」。该接口只读 SQLite，不更新分析表、报告或同步状态，因此执行较慢但不会影响常态增量同步路径。

`/api/costs` 支撑「成本折算」页：它在查询时从 `usage_events` 按 `finished_at_epoch`（分析设备本地时区换算的自然日，与 `usage_daily` 同口径）× `generation_model` 聚合 token 量，再用 `pricing.py` 当前激活的官方定价快照折算美元成本。离线基线快照是嵌入仓库的生成产物（来源：`devin models list --format json` 账号级实时价与 cost_tier + docs.devin.ai/desktop/models 文档表缓存写价），常态成本查询不依赖运行时网络或 Devin CLI 可用性；长期免费的 swe-2/swe-2.1 标准速度变体固定按官方折扣价折算，缓存写按短时长档计费，无官方定价的模型（如 compactor）标记为未定价且其 token 不计入成本。成本同时按计费类别拆成 free / usage / unpriced 三桶：分类依据快照内嵌的 `MODEL_COST_TIERS`（账号目录 cost_tier，Free 变体归入 free，其余计费模型归入 usage），按日、按模型和总计三个维度都给出分列合计；fusion 与家族回退变体随费率解析一并继承类别，带速度档标记的变体永不继承 Free。由于成本是查询时现算，刷新定价快照会 retroactively 作用于全部历史，无需 schema migration 或重建。该折算是标准成本参考，不是账号实际账单。

`POST /api/refresh-pricing` 是「成本折算 → 定价依据」页「更新模型定价」按钮使用的显式维护接口，仅接受 loopback 客户端，并要求 `X-Devin-Token-Analytics-Refresh-Pricing: confirmed` 自定义头，避免浏览器跨站请求误触发网络获取、CLI 执行和快照写入。后端用非阻塞锁拒绝并发刷新，调用 `pricing_snapshot.py` 执行 `devin models list --format json`、抓取 docs 页面、合并并校验快照（包括 SWE 固定价只应用于标准速度变体、speed/priority 不得误用固定价），再原子写入快照制品并立即把不可变 `PricingView` 热替换进当前进程。源码检出环境会更新 `src/devin_token_analytics/pricing_data.py` 供维护者审查和提交；所有环境都会把同一公开定价快照写到 SQLite 旁的 `pricing_snapshot.json` 作为运行时覆盖，使 PyInstaller/便携二进制不必修改自身嵌入代码。`serve` 启动时读取有效覆盖；若覆盖日期早于更新的内嵌基线则忽略覆盖而不删除文件。接口响应包含新增/移除模型、老模型费率修正、cost tier 与来源变化的 JSON-safe audit，前端据此明确展示“老模型费率核对通过”或具体修正明细。刷新失败不会改写当前激活视图；单个制品采用临时文件原子替换，源码制品写入失败在便携/只读环境中降级为警告，不影响运行时覆盖生效。

Session Top 需要与 Devin 侧栏的用户可见标题一致。后端仅在 loopback 客户端请求 `/api/dashboard` 时调用 `read_session_titles()` 从源 `sessions.db` 读取 `sessions.id → sessions.title` 映射，并把它作为 `session_title` 附加到当次 JSON 响应；前端以标题显示、内部 session id 为 tooltip/API 信息。该映射不写入 `usage_events`、`summary_session`、Markdown 报告或任何可提交产物；缺失标题、旧 schema、源库不可读或非 loopback 客户端都回退为内部 id。

Windows 一键入口由两个 PowerShell 脚本组成：用户先运行一次 `scripts/install-webui-shortcut.ps1`，它通过 `WScript.Shell` COM 在当前用户桌面生成 `Devin Token WebUI.lnk`；该 `.lnk` 指向系统 PowerShell，并使用 `-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File .../scripts/start-webui.ps1` 启动。`.ps1` 本身不作为双击入口，因为 Windows 默认不将 `.ps1` 关联为双击执行。

`scripts/start-webui.ps1` 在隐藏 PowerShell 中运行：`.venv` 缺失时它先隐藏执行 `uv sync`，随后使用 `.venv` 中的 `pythonw.exe`（缺失时退回 `python.exe`）执行 `scripts/webui_service.py start`，并用直接子进程的 `WaitForExit()` 获取启动结果；不能使用会等待整个后代进程树的 `Start-Process -Wait`，否则长期运行的 WebUI 服务会让启动脚本无法退出。启动失败时脚本通过 Windows MessageBox 显示错误。服务管理器先探测 `/api/server-info`，已运行则复用；未运行则用分离进程启动 `devin-tokens serve`，stdout/stderr 写入 `data/webui-service.log`，就绪后把服务端实际 PID 写入 `data/webui-service.json` 并打开浏览器；服务正常退出时会在 PID 匹配的情况下清理该元数据。

`POST /api/shutdown` 是 WebUI“关闭服务”按钮和服务管理器共用的优雅停机接口。接口只接受 loopback 客户端，并要求 `X-Devin-Token-Analytics-Shutdown: confirmed` 自定义头；后端先返回响应，再在后台线程调用 `shutdown()`，避免请求处理线程与 `serve_forever()` 死锁。服务使用非 daemon 请求线程，退出前会等待进行中的查询/同步请求结束，降低半途写 SQLite 或报告的风险。该设计保证浏览器标签页关闭与否都不再决定服务生命周期。

`POST /api/portable-bundle` 是「迁移包」页生成便携迁移包的接口。接口只接受 loopback 客户端，并要求 `X-Devin-Token-Analytics-Portable-Bundle: confirmed` 自定义头，降低浏览器跨站表单或脚本误触发风险。请求只包含输出目录、覆盖选项、是否导出凭据和迁移口令；后端校验输出路径、config 无嵌入式秘密、模板和二进制存在，然后调用 `portable_bundle.create_portable_bundle()`。生成器先在输出目录同级的临时目录完成复制、凭据导出和 manifest，再发布已知生成文件，避免生成阶段失败留下半套包。启用凭据导出时，口令不作为进程命令行参数，而是经 stdin 传给 `pg-cred-migrate.exe export --passphrase-stdin`；接口和生成器不得把口令写入日志、SQLite、报告或 manifest。生成输出不包含 `data/`、`reports/` 或 SQLite 分析产物。

## 安全与隐私

- 只读源数据库；如只读连接失败则复制到临时 snapshot 再读。
- 不复制源库到仓库。
- 不把 message content、thinking、tool_calls、session title、登录邮箱、auth token/API key 写入 SQLite、PostgreSQL、报告或其他可提交产物；session title 只允许在 loopback WebUI 响应中临时出现。
- `devin.unleash.launchFlags`、plan cache 和 desktopShell annotation 中只提取 opaque account/org/user id 与团队显示名；`windsurfAuthStatus` 等认证材料永远不导入。
- PostgreSQL DSN 只允许来自 CLI、环境变量或被 gitignore 的本地配置；同步错误会脱敏 password/URL credential。数据库密码优先只存 Windows 凭据管理器：`pg_password_credential` 配置凭据 target 标识，`win_cred.read_generic_credential` 在连接时于内存读取用户名/密码并由 `inject_dsn_credentials` percent-encode 注入 `postgresql://` URI；密码不进入配置文件、命令行参数或日志。跨设备迁移的唯一例外是用户显式生成的一次性口令加密迁移包，包内只存 AES-256-GCM 密文；便携生成器复制 config 前会拒绝带 userinfo/password 或 token 形状的配置。
- SQLite 数据产物、Markdown 报告和原始快照**不得提交进 git**：虽然不含对话正文，但包含项目路径、session id、设备名和 opaque account id，发布公开仓库前已从历史中清除并由 `test_no_privacy_data_or_secrets_tracked_in_git` 机器强制；`data/`、`reports/` 整体 gitignore。

## 错误处理与恢复

- 源库缺失：CLI 退出码 2 并提示路径。
- 坏 gzip/不可读日志：跳过该文件，不阻断 usage 导入。
- usage metrics 冲突：保留最早行并在 `usage_conflict`/import stats 中计数。
- SQLite schema additive 变化：用 `ALTER TABLE ADD COLUMN` 补充非主键列；主键结构变化使用版本化 rebuild migration 并保留 legacy 表直到迁移事务结束。PostgreSQL additive DDL 只在显式 `--pg-manage-schema` 的 migration/admin 连接中执行。
- PostgreSQL 连接/权限/SQL 故障：脱敏后写入 `sync_meta`，outbox 不丢；后台 worker 按配置间隔重试。
- 拉取水位异常：overlap 与周期 full key reconciliation 只补不删，保证最终一致。

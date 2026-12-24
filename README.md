# Devin Token Analytics

本仓库从本机 Devin Desktop/CLI 的本地记录中提取 token 用量，写入 SQLite，并生成中文 Markdown 分析报告。当前重点问题是：

- Devin free model rate limit 的首次命中时间与服务端提示重置时间，以及付费 daily/weekly usage quota 命中时间（两类限额严格分开）；
- 今天（本机自然日）、限额日截至 limit、limit 前最近 24 小时、限额日全量、全部已导入历史的 token 分布；
- 普通输入/写入、输出、缓存读取、缓存写入（已上报部分）；
- 项目、模型、session、小时、分钟与项目分钟速率分布；
- 日/周/月汇总及环比、周同比、年同比字段；
- 相邻两次 free model 限额之间的时间间隔、reset 后免费 SWE token 消耗、单窗口与滑动平滑等效恢复速率；
- 付费 usage quota 命中前后的付费 Claude 用量滚动/日历对照窗口；
- 限额命中时的 24h 滑动窗口与自然日累计对照，用于评估可能的上限口径；
- WebUI 中按日/周/月选择具体周期，并查看对应环比、上周/上月/去年同期；
- 每日模型用量按 Devin 官方定价折算的标准 API 成本（成本折算页），含日×模型明细与定价依据；
- 多设备、多账号 token 聚合：按设备、按账号、按设备×账号查看全部已汇聚事实；
- 可选 PostgreSQL 双向最终一致同步：本地 SQLite 先写入，设备间异步交换不可变事实；
- WebUI token 精确/示意显示切换（示意：K/m/b）与 UTC / UTC+8 时间显示切换；
- Windows WebUI 后台静默一键启动、重复启动复用，以及界面内显式关闭服务。

## 隐私边界

本工具**不会**把 prompt、assistant 正文、工具输入/输出、会话标题、登录邮箱、API key 或代码内容写入 SQLite、PostgreSQL、Markdown 报告或其他可提交产物。`usage_events` 只保留 request/session 标识、设备/账号 opaque id、时间、模型、项目路径与 token/延迟指标。账号显示默认是团队名加 opaque user id 前缀，不使用邮箱。为了让 WebUI 的 Session Top 与 Devin 侧栏一致，localhost `/api/dashboard` 会在每次响应时从源 `sessions.db` 只读查询 session id → title 映射；标题只存在于本次 loopback API 响应和浏览器页面中，不落盘，也不会返回给非 loopback 客户端。

`cache_creation_tokens` 对 SWE 系列 generation 当前基本为 `null`。SQLite 和报告中的“缓存写入”只是已上报部分；不能把 SWE 行中的 0 理解为服务端一定没有发生缓存写入。报告同时给出字段覆盖率。

`data/` 下的 SQLite 数据产物和 `reports/` 下的 Markdown 报告虽然不含对话正文，但包含项目路径、session id、设备与账号 opaque id，属于**本机隐私数据**：它们被 `.gitignore` 整体排除，不得提交，且有单元测试机器强制（扫描 git 跟踪文件中的数据文件、带密码 DSN 和 provisioning token 形态字符串）。

## 二进制分发

不提供源码环境时，可以从 GitHub Releases 下载单文件 `devin-tokens.exe`：本地分析与 WebUI 零配置可用，多设备同步只需用户级配置加由人保障的 Windows 凭据。新设备接入与 maintainer 发版流程见 [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md)。

## 环境要求

- Windows 本机已安装 Devin，并存在 `%APPDATA%\Devin\cli\sessions.db`；
- Python 运行与测试必须通过 [uv](https://docs.astral.sh/uv/) 管理的本项目虚拟环境，不依赖、不污染全局 Python；
- 本地单设备模式不需要数据库服务；启用多设备汇聚时需要一台可访问的 PostgreSQL，以及已安装的 `psycopg` 依赖（由 `uv sync` 管理）。数据库、角色和正向授权初始化见 [docs/POSTGRESQL_SETUP.md](docs/POSTGRESQL_SETUP.md)。PostgreSQL 连接串只通过参数/环境变量/本地配置文件提供，不写入仓库。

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

重复执行会重新扫描 Devin 当前本地记录，并按**本机设备**替换本地事实；已经从 PostgreSQL 拉取的其他设备事实会被保留。`import_runs` 会保留每次导入审计记录。配置 PostgreSQL 后，`all` 会先推送本机 outbox、再拉取其他设备事实，然后重建聚合与报告；PostgreSQL 临时不可用不会阻断本地导入/分析。

## WebUI

生成数据后，Windows 下推荐先在仓库根目录执行一次快捷方式安装脚本：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-webui-shortcut.ps1
```

它会在当前用户桌面生成 `Devin Token WebUI.lnk`。之后双击该快捷方式即可启动后台静默 WebUI 并自动打开浏览器，不会留下可误关闭的前台 cmd/PowerShell 窗口；重复双击不会启动多份服务，只会复用已运行实例。快捷方式使用 `powershell.exe -WindowStyle Hidden` 调用 `scripts/start-webui.ps1`；由于 Windows 默认不把 `.ps1` 配置成可直接双击执行，日常入口应是生成的 `.lnk` 而不是直接双击 `.ps1`。

运行时日志和 PID 元数据分别写入 `data/webui-service.log` 与 `data/webui-service.json`（均为本地忽略文件）。首次使用至少需先执行 `uv run devin-tokens all` 生成数据库；如果 `.venv` 尚不存在，启动脚本会先尝试隐藏执行 `uv sync`。启动失败且没有可见控制台时，`scripts/start-webui.ps1` 会弹出错误对话框。

也可以在终端手动管理后台服务：

```bash
uv run python scripts/webui_service.py start --no-browser
uv run python scripts/webui_service.py status
uv run python scripts/webui_service.py stop
```

调试时仍可前台启动：

```bash
uv run devin-tokens serve
```

默认地址是 <http://127.0.0.1:8765/>。界面分为“总览 / 设备/账号 / 周期分析 / 成本折算 / 限流分析 / 迁移包”六个页面；“同步数据”按钮会增量合并源数据库中截至上一完整分钟的 generation，日志按文件大小/mtime/offset 增量扫描，且在没有新增事实、也没有跨天或 PostgreSQL 新事实导致聚合过期时会跳过聚合与报告重建；需要重建时使用 SQL 预聚合 + 单遍聚合的优化实现。顶部的“校对”按钮会手动同时运行保留的原 Python 聚合与优化实现，逐项比较后输出“一致通过”或“不一致异常”及差异位置。“关闭服务”按钮会请求 localhost 后端优雅退出，适用于后台静默服务和前台服务，避免关闭浏览器标签页后遗留不可见进程。启用 PostgreSQL 后，前台 `serve` 或后台服务会同时运行异步同步 worker；“设备/账号”页展示待推送数、最近错误与拉取水位。WebUI 使用原生 HTML/CSS/JavaScript，后端仅使用 Python 标准库；接口直接查询 `data/devin_tokens.sqlite`，不需要 CSV 或额外前端依赖。Session Top 以用户可见标题显示，内部 session id 仅保留在 tooltip 与 API 字段中；标题映射是 loopback 请求下的运行时只读注释，不进入 SQLite 或报告。可用 `--host` / `--port` 修改监听地址，默认只绑定 localhost。停机和校对接口仅接受 loopback 客户端且要求内部确认头，降低被浏览器跨站请求误触发的风险。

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

## 多设备 / PostgreSQL 最终一致同步

本地 SQLite 仍是每台设备的主存储与离线可用副本；PostgreSQL 只作为设备间异步交换中心。同步模型是双向 store-and-forward：

1. 本机导入把事实写入 SQLite，同时写入 `sync_outbox`；
2. `all` 或 `sync` 尝试把 outbox 幂等 upsert 到 PostgreSQL；
3. 同一事务周期再按中心 `sync_seq` 水位拉取其他设备事实，写入本地并重建聚合；
4. PostgreSQL 失败只记录状态并保留 outbox，之后自动重试；`serve` 会按间隔后台重试；
5. 拉取带有小 overlap 并周期性 full reconciliation，以缓解序列提交顺序导致的漏拉。

配置优先级：CLI 参数 > 环境变量 > 用户级本地配置文件（Windows 默认 `%APPDATA%\\devin-token-analytics\\config.json`；也可用 `DEVIN_TOKENS_CONFIG` 指定路径）。该文件在仓库外，不要把真实 DSN 提交到仓库。

PostgreSQL 数据库、角色和权限有两种初始化路径：pgacl-preset provisioning 服务（当前部署，一次性 token 签发项目库与分级账号）或管理员手动执行 `scripts/pgsql/` 中的 SQL（自托管后备）。本项目不会自动执行这些 SQL。分级角色是管理员/迁移账号、运行时同步账号（`SELECT/INSERT/UPDATE` + sequence `USAGE`，无 `DELETE`、无 DDL）和只读账号；初始化只包含项目对象的正向授权，不做批量撤销权限，也不触碰其他数据库；严格跨库连接级隔离属于数据库管理员的集群/pg_hba 配置边界。完整步骤见 [docs/POSTGRESQL_SETUP.md](docs/POSTGRESQL_SETUP.md)。

数据库密码只存 Windows 凭据管理器，配置与命令行只出现凭据标识（target 名）；应用连接时在内存读取用户名/密码并注入 DSN。跨设备迁移时推荐使用 WebUI「迁移包」页生成便携迁移包：填写输出目录和迁移口令后，会生成包含 `devin-tokens.exe`、`pg-cred-migrate.exe`、非秘密 config、安装脚本、图标、manifest 和 AES-256-GCM 加密凭据迁移包的可复制文件夹；口令不作为命令行参数，只经 localhost POST 到本机服务并通过 stdin 传给迁移工具。第二台设备不需要 Python、uv 或项目源码，导入验证后应删除迁移包。完整步骤见 [docs/POSTGRESQL_SETUP.md](docs/POSTGRESQL_SETUP.md)。日常同步使用运行时账号凭据标识，写入用户级配置后无需额外参数：

```bash
uv run devin-tokens all
```

项目默认**不会**在同步时执行 PostgreSQL DDL。DDL migration 只能通过 CLI 单次显式传入 `--pg-manage-schema` 开启，不能通过长期 config/env 开启。首次初始化或 schema 升级时，才用管理员/迁移账号凭据显式执行一次：

```bash
uv run devin-tokens sync \
  --pg-dsn "postgresql://host:5432/devin_token_analytics" \
  --pg-schema devin_tokens \
  --pg-manage-schema \
  --pg-password-credential "<管理员凭据 target>"
```

普通同步配置示例：

```bash
# 等价环境变量（DSN 不含密码，密码经凭据标识注入）
export DEVIN_TOKENS_PG_DSN="postgresql://host:5432/devin_token_analytics"
export DEVIN_TOKENS_PG_SCHEMA="devin_tokens"
export DEVIN_TOKENS_PG_PASSWORD_CREDENTIAL="<运行时账号 Windows 凭据 target>"

# 显式触发一次同步；--full-pg-sync 可强制全 key 对账
uv run devin-tokens sync --full-pg-sync

# 单设备离线运行或临时禁用同步
uv run devin-tokens all --no-pg-sync
```

用户级 `config.json` 示例（实际键名带 `pg_` 前缀）：

```json
{
  "pg_dsn": "postgresql://host:5432/devin_token_analytics",
  "pg_schema": "devin_tokens",
  "pg_password_credential": "<运行时账号 Windows 凭据 target>",
  "pg_sync_interval_seconds": 60
}
```

`pg_dsn` 使用 `postgresql://` URI 形式且不含用户名/密码；数据库密码只允许存 Windows 凭据管理器并通过 `pg_password_credential` 注入，不要在用户级配置、命令行或文档中直接放带密码的完整 DSN。

设备身份优先使用 `--device-id` / `DEVIN_TOKENS_DEVICE_ID` 覆盖；默认使用 Devin 的 `%APPDATA%/Devin/cli/installation_id`。可选 `--device-label` / `DEVIN_TOKENS_DEVICE_LABEL` 用于显示名。账号归因是本地证据的 best-effort：优先使用 Devin desktopShell 的 session→org 注解；无注解时使用导入时 active account fallback。它用于本地聚合，不应被解读为服务端精确账单归因。多设备日期/周聚合按生成分析设备的本机时区从 epoch 重算；各事实的原始 `finished_at_local` 仅作导入设备观察值保留。

## SQLite 主要表

| 表 | 内容 |
|---|---|
| `usage_events` | 单设备内按 `request_id` 去重后的 generation 明细；`event_key=device+request`，含设备与 best-effort 账号维度 |
| `rate_limit_events` | 逐条 free model rate limit 日志证据；`event_key` 按设备 namespace |
| `rate_limit_episodes` | 按设备/账号分组后按 reset 时间折叠的免费限额事件；`session_ids` 按 usage 活动证据推断（见「免费限额形态与归因」） |
| `usage_quota_events` / `usage_quota_episodes` | 逐条付费 usage quota 日志证据及按设备/账号短时间间隔折叠的命中事件 |
| `devices` / `accounts` | 已复制设备与账号元数据；账号标签不含邮箱 |
| `sync_outbox` / `sync_meta` | PostgreSQL store-and-forward 待推送队列与同步水位/状态 |
| `summary_scopes` | 今天（自然日）、限额日截至 limit、limit 前 24h、限额日全量、全部历史等口径 |
| `summary_project` / `summary_model` / `summary_session` | 各口径下项目/模型/session 汇总 |
| `summary_device` / `summary_account` / `summary_device_account` | 各口径下设备/账号/设备×账号汇总 |
| `usage_daily` / `usage_weekly` / `usage_monthly` | 零填充日/周/月汇总 |
| `usage_hourly` / `usage_minute` / `usage_project_minute` | 小时、分钟、项目分钟速率序列 |
| `period_comparisons` | 日/周/月环比、周同比、年同比字段 |
| `rate_limit_recovery` | 相邻免费限额间隔、reset 后免费 SWE 消耗、单窗口/平滑恢复速率 |
| `rate_limit_windows` | 每次免费限额命中时的滚动24h与自然日累计对照（仅免费 SWE） |
| `usage_quota_windows` | 每次付费 quota 命中时的 paid Claude rolling/日历对照窗口 |
| `import_runs` | 导入审计与数据质量统计 |

## 免费限额形态与归因

Devin 免费模型限额的本地可观测形态发生过一次变化。旧形态（约 2026-12 中旬之前）在 agent 控制循环内重试，日志出现 `Transient inference error` / `Exhausted inference retries` 等级联行；新形态（Devin CLI ~3000.18 起）不再控制循环重试，限额以 `ACP: agent error (FreeModelLimit)` 直接投递到会话，IDE 在对话内部展示提示（结尾带 "Switch to Free + Paid" 计费说明，该尾巴只存在于 UI，不写入日志）。两种形态的日志行都含 `Reached free model rate limit` 与分钟精度 reset 时间 `(at HH:MM UTC)`，提取两种形态都支持；新形态事件类型记为 `acp_free_model_limit`。同一次投递通常被 translator 镜像记录两次（毫秒级间隔），`event_count` 是原始日志证据行数，不等于受影响会话数。

新形态日志行不带会话标识，限额本身是账号/设备级（所有正在使用免费模型的会话会同时收到对话内提示），且会话持久化日志在多会话并发下交错，因此逐条日志的就近 session 归因只是弱证据：episode 的 `session_ids` 优先按「命中前 5 分钟至后 2 分钟内有免费模型 generation 完成、或 generation 横跨命中点」的 usage 证据推断；只有完全无 usage 证据（例如新会话首条 prompt 即命中）时才保留日志就近证据。日志中 toolbox exec 的 `session_id=` 行（如 `session_id=e98d4b`、`session_id=baseline-tests`）不是对话会话，不参与归因。

## Token 口径

```text
context_input_tokens = input_tokens + cache_read_tokens + cache_creation_tokens
total_tokens         = context_input_tokens + output_tokens
```

`total_tokens` 是模型侧总处理量，不是厂商账单口径；免费限额可能使用服务端未暴露的权重、窗口或模型分组。速率桶按 generation 完成时间归因，分钟/小时 `tok/s` 是桶内 token 数除以桶秒数。`rate_limit_recovery` 的“估算恢复 total/h”是 reset 后完成的免费 SWE generation 消耗除以实际可运行小时数的观察折算值，不是官方配额恢复速率。当前按启发式把 `swe-*` 归为免费限额相关、`claude-*` 归为付费 quota 相关、`compactor`/未知不归因；这是本地观测映射，不是官方计费文档。周期分析中的“上月同期”对不存在日数会回退到上月最后一日并明确备注；超出本地导入范围的参考周期不会按 0 计算。

## 标准 API 成本折算

WebUI「成本折算」页把每日模型用量折算成标准 API 成本（美元）。成本在 `/api/costs` 查询时从 `usage_events` 事实表现算，不写 SQLite 派生表，因此定价快照更新会 retroactively 生效，也不需要 schema migration。计费分量与厂商账单口径一致：未缓存输入按输入价、缓存读按缓存读价、已上报缓存写按缓存写价、输出按输出价，均为每 1M token 美元价。

定价来源是 **Devin 官方定价**（不是厂商 API 标价），离线基线快照嵌入 `src/devin_token_analytics/pricing_data.py`，由 `scripts/generate_pricing_snapshot.py` 生成：

1. `devin models list --format json`：账号级实时官方价格（输入/缓存读/输出），也是 Devin 文档推荐的程序化定价来源；
2. `docs.devin.ai/desktop/models` 页面嵌入的定价表（2026-11-09 快照）：唯一带缓存写价格的公开来源，其缓存写列本来就是短时长档（如 Anthropic 5 分钟写入 = 1.25×输入价）；
3. 项目固定规则：长期免费的 **swe-2 / swe-2.1 标准速度变体**按官方折扣价 `$0.50 输入 / $2.50 输出 / $0.05 缓存读` 折算——它们在 Devin Desktop/CLI 长期免费且官方公布过该折扣价，用 list price（$2~3/$10~15）会高估标准成本；**SWE-2 Flash 标准速度变体**按其官方标准价 `$0.10/$0.50/$0.01/$0.125`（文档表内还是已过期的首发 75 折促销价，CLI 对付费计划显示免费，因此显式固定）。lightning/fast/priority 速度档不属于这些固定规则，必须使用 CLI/文档中的官方实时费率和 cost tier。

**Free / Usage 拆分**：页面把折算成本按计费类别分成三桶——**Free**（账号级 `devin models list` 目录中 `cost_tier` 标记为 Free 的变体，快照生成时为 swe-2 / swe-2.1 / swe-2-flash 的标准速度变体）、**Usage**（其余计费模型，含 lightning/fast/priority 速度档——即使在 swe 家族内也始终计费）、**未定价**（无官方定价的内部模型，不参与折算）。顶部 hero 区给出两类的全部历史折算总额与 token/generation 量，KPI 卡片、每日表、日×模型明细与模型汇总全部按类分列或标注。分类依据是快照生成时账号目录的 cost_tier（随定价快照一同嵌入 `MODEL_COST_TIERS`）；历史期间免费状态的变化（如促销开始/截止）无法在本地数据中还原，极端情况下可能与消费当时的计费状态不一致。

重要口径说明：

- 这是**标准成本折算**，不是账号实际账单：quota 抵扣、免费推广、ACU 合同价、按任务计价在本地数据中不可见；
- `compactor` 等内部模型无官方定价，其 token **不计入成本**并单独标记为未定价，绝不按 0 成本 silently 处理；
- 官方未公布缓存写价格的模型（如 gemini-4-carbon、gemini-helium 与 gpt-6-3-astra），其缓存写 token 不计价并在 API 中单独计数；实践中只有 Claude 系列上报 cache_creation，且 Claude 全家族都有官方缓存写价；
- fusion 变体按 lead 模型费率与计费类别整体折算（sidekick token 在本地指标中无法区分），属于高估方向的近似；
- 快照后新出现的未知变体按家族标准费率与类别近似（不跨越版本边界，快速变体优先匹配同速档；带速度档标记的变体永不继承 Free 类别）；完全未知的模型保持未定价；
- lightning/fast/priority 变体按官方实时费率和 cost tier 计费，不适用 SWE 免费变体固定价。

定价快照刷新流程（模型或价格更新后）：

- WebUI「成本折算 → 定价依据」页的 **更新模型定价** 按钮会运行同一套获取逻辑：执行 `devin models list --format json`、抓取 docs 页面、合并并校验快照，然后热加载，无需重启服务或重建 SQLite。接口仅接受 loopback 客户端并要求确认头；
- 刷新会同时审计旧快照：响应和页面会列出新增/移除模型、老模型费率修正、cost tier 变化和定价来源变化；老模型费率没有变化时会明确显示核对通过；
- 源码检出环境中，刷新会原子更新 `src/devin_token_analytics/pricing_data.py`（维护者应审查 diff 后提交）；同时把同一快照写到 SQLite 旁的 `data/pricing_snapshot.json` 作为本地运行时覆盖。二进制/便携环境没有可写源码树，只写该 JSON 覆盖；启动时若覆盖快照日期不早于内嵌基线则自动使用它。该文件只含公开模型定价，不含隐私数据，也不会提交进 git；
- 也可以手动执行 `uv run python scripts/generate_pricing_snapshot.py` 只刷新源码快照。无论用哪种方式，定价都在 `/api/costs` 查询时现算并 retroactively 作用于全部历史。

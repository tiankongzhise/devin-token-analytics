# AGENTS.md

> ⚠️ **AI 署名约定**（AI Signature Policy）：2026-12-06 首次 push 前扫描全部历史，未检出 AI 署名。
> 记录于 2026-12-06，触发场景：首次 push 至公开 GitHub 仓库，检出 0 条署名。
> 约定：每次单独询问。
> 修改约定请直接编辑本行。

> ⚠️ **贡献者身份约定**（Author Identity Policy）：2026-12-06 首次 push 前扫描全部历史，未检出名单外作者。
> 记录于 2026-12-06，触发场景：首次 push 至公开 GitHub 仓库，检出 0 个名单外作者。
> 约定：每次单独询问。
> 允许身份：notebook <tiankongzhise@163.com>
> 修改约定请直接编辑本行。

## 项目状态

| 项 | 状态 |
|---|---|
| 项目类型 | 本地数据分析 pipeline + localhost WebUI（核心 Python；凭据迁移辅助工具为独立 Go 二进制） |
| 当前阶段 | 初始实现已按用户明确要求端到端交付；后续进入增量维护 |
| 数据产物 | `data/devin_tokens.sqlite`（本机隐私数据，gitignore，不得提交） |
| 报告产物 | `reports/devin_token_report.md`（本机隐私数据，gitignore，不得提交） |
| 人工审核门 | 无 UI 粗图/高保真/Demo 门；后续若改变 token 口径、隐私边界或输出 schema，需先向用户确认 |

## 不可违反的约束

1. 本项目核心 pipeline 是 Python 项目，必须使用 `uv` 管理 `.venv`；Python 测试和运行必须通过本项目虚拟环境，不得污染或依赖全局 Python 环境。`tools/pg-cred-migrate/` 是独立 Go 凭据迁移辅助工具，其测试和编译使用 Go 工具链，产物为不依赖 Python/uv/源码的单文件 Windows 二进制。
2. `.venv/`、原始 Devin `sessions.db` 副本、WAL/SHM sidecar、prompt、assistant 正文、工具输入/输出、会话标题、登录邮箱、API key/认证材料和 PostgreSQL 连接串不得提交。`data/`（含 SQLite 数据产物）、`reports/`（含 Markdown 报告）同样不得提交——它们含项目路径/session id/opaque id，已由 `test_no_privacy_data_or_secrets_tracked_in_git` 机器强制，发布公开仓库前已从 git 历史清除。
3. 数据只写 SQLite，不写 CSV 作为数据存储格式。
4. 不要默认推送到远端；只有用户明确要求时才 push。
5. 本仓库本地 git 提交身份：`notebook <tiankongzhise@163.com>`。
6. PostgreSQL 建库、建角色、授权 SQL 只能操作本项目数据库/schema/角色，必须使用正向授权，不得批量撤销权限或触碰其他数据库；这些 SQL 只由管理员手动执行，项目代码不得自动执行。
7. PostgreSQL 日常同步账号按最小权限运行；默认同步不得执行 DDL，只有用户显式使用 `--pg-manage-schema` 并配置管理员/迁移账号时才允许 additive migration。
8. 数据库密码只允许以明文存于 Windows 凭据管理器，不得回显、不得写入仓库/文档/用户级配置文件/命令行参数；唯一例外是用户显式运行 `pg-cred-migrate` 或 WebUI「迁移包」生成的一次性口令加密迁移包，该包只存密文且导入验证后必须删除；迁移口令不得作为命令行参数，WebUI/本地自动化只能经 stdin 传给 `pg-cred-migrate --passphrase-stdin`，不得写日志/SQLite/报告/manifest。配置与文档只记录凭据标识（target 名），应用连接时经 `pg_password_credential` 在内存注入。当前部署由 pgacl-preset 服务 provisioning，凭据标识为 `devin-token-analytics/pgsql/devin_token_analytics/{admin,app,readonly}`，schema 固定为 `public`。
9. GitHub HTTPS 认证统一使用 Windows 凭据管理器中的 `github-tk`（满权限 token）：git push/pull 经 `scripts/git_credential_wincred.py` 凭据助手读取，REST API 调用在内存中读取使用；token 不得回显、不得写入远端 URL、`.git/config`、文档或命令行参数。不要使用 `gh` CLI（本机未安装且交互授权易出错）。git 不走 Windows 系统代理：本机网络访问 github.com 需要显式 `HTTPS_PROXY=http://127.0.0.1:10808`（逐命令环境变量，不写 git config）；Python urllib/curl 自动用系统代理无需配置。远端仓库：`https://github.com/tiankongzhise/devin-token-analytics`（公开）。

## 常用命令（仓库根目录）

```bash
uv sync
uv run devin-tokens all
uv run devin-tokens serve
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
cd tools/pg-cred-migrate && go test ./...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-pg-cred-migrate.ps1
```

重启 WebUI 后台服务的注意事项：从 agent shell（或其他会用进程树/Job object 清理子进程的环境）直接执行 `webui_service.py start` 启动的服务，即使以 detach 方式启动也会在 10–20 分钟内被连带杀死（2026-12-24 实测两次）。从这类环境启动时改用 WMI 方式，进程挂在系统 WMI 宿主下、脱离发起进程树：

```powershell
powershell.exe -NoProfile -Command "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = '<仓库根目录绝对路径>\.venv\Scripts\pythonw.exe <仓库根目录绝对路径>\scripts\webui_service.py start --no-browser'; CurrentDirectory = '<仓库根目录绝对路径>' }"
```

用户手工操作（桌面快捷方式或直接运行 `scripts/start-webui.ps1`）无此问题。

## 修改规则

- 修改便携迁移包生成逻辑时同步更新 `templates/portable/`、`docs/CR-001-portable-migration-bundle.md`、`docs/DISTRIBUTION.md`、`docs/POSTGRESQL_SETUP.md` 和测试；输出目录中的脚本是生成产物，不作为权威来源手工维护。
- 修改 token 口径时同步更新 `README.md`、报告说明和测试。
- `pricing_data.py` 是 `scripts/generate_pricing_snapshot.py` 的生成产物，不得手工编辑；刷新定价快照后必须审查 diff（尤其是 SWE 固定折扣价 `swe-promo-pinned`/`swe-flash-standard-pinned` 条目不被上游促销或免费标价覆盖），并同步更新测试中硬编码的费率断言与 `README.md` 的口径说明。成本折算是标准成本参考，不得在文档或 UI 中宣传成账号实际账单。
- 修改 SQLite schema 时同步更新 `db.py`、`pgsql_sync.py` 的中心表映射、分析表生成逻辑和 `docs/ARCHITECTURE.md`；优先考虑 additive migration。
- PostgreSQL 只能作为异步最终一致交换层；本机 SQLite 写入、分析和 WebUI 不得因 PostgreSQL 不可用而失败。复制协议只 upsert 隐私安全事实，不传播删除。
- 设备维度默认使用 Devin `installation_id`；账号归因是 best-effort，不得在文档或 UI 中宣传为服务端精确账单归因。
- `cache_creation_tokens` 对 SWE 系列通常为 `null`：必须保留“已上报”和“未上报/覆盖率”的区别，不能把它宣传成真实零值。
- Devin 消息树复制同一 generation；必须按 `request_id` 去重，除非未来发现服务端对同一 `request_id` 会产生多个独立计费响应。
- Session 标题只允许作为 localhost WebUI 的运行时显示注释；不得写入 SQLite、Markdown 报告或其他可提交产物，也不得返回给非 loopback 客户端。

## Definition of Done

- `uv run python -m unittest discover -s tests -v` 通过；
- `uv run devin-tokens all` 能完整重建 SQLite 和报告；
- `uv run devin-tokens serve` 能在 localhost 提供 WebUI 与 `/api/dashboard`；
- 报告中的 limit 时间、核心 scope、设备/账号分布和对比表与 SQLite 查询一致；
- 配置 PostgreSQL 时 `uv run devin-tokens sync` 能完成或把脱敏错误写入本地状态且不阻塞本地 pipeline；未显式 `--pg-manage-schema` 的运行时同步不得发出 DDL；
- 修改凭据迁移工具时 `cd tools/pg-cred-migrate && go test ./...` 与 `scripts/build-pg-cred-migrate.ps1` 通过，且二进制不依赖 Python/uv/源码；
- 修改便携迁移包功能时，WebUI/API 能在指定目录生成完整文件夹，manifest hash 与实际一致，输出不含 `data/`、`reports/`、SQLite/WAL/SHM 或明文秘密；
- 无隐私文本、无 `.venv`、无 CSV 数据文件、无 PostgreSQL DSN 进入 git。

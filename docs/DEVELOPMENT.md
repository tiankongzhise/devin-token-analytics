# DEVELOPMENT

## 环境

必须使用 uv 管理项目虚拟环境：

```bash
uv sync
```

不要激活或依赖全局 Python；所有命令用 `uv run` 前缀。`.venv/` 是本地运行环境，不得提交。

## 运行

```bash
uv run devin-tokens all
```

分步运行：

```bash
uv run devin-tokens import
uv run devin-tokens analyze
uv run devin-tokens report
uv run devin-tokens sync       # 可选：配置 PostgreSQL 后手动推送/拉取；默认不执行 DDL
uv run devin-tokens serve
```

Windows 后台静默 WebUI：

```bash
uv run python scripts/webui_service.py start --no-browser
uv run python scripts/webui_service.py status
uv run python scripts/webui_service.py stop
```

日常双击入口是桌面 `Devin Token WebUI.lnk`。首次使用前运行一次 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-webui-shortcut.ps1` 生成该快捷方式；快捷方式调用 `scripts/start-webui.ps1`。上述 `webui_service.py` 命令主要用于调试或脚本化验证。

## 测试

```bash
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
cd tools/pg-cred-migrate && go test ./... && go vet ./...
```

构建 Windows 二进制：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-pg-cred-migrate.ps1
```

## 代码约定

- Python 标准库优先；新增依赖必须有明确收益并通过 `uv add` 管理。
- 不写 CSV；表格数据写 SQLite。
- 时间内部用 UTC epoch，展示层才转本地时间。
- 聚合函数保持纯 Python、可单元测试。
- 修改 schema 时更新 `db.py`、`pgsql_sync.py`、`docs/ARCHITECTURE.md`、README 数据字典和测试。
- PostgreSQL DSN 只走 CLI/环境变量/用户级配置，不写仓库；多设备事实只可 upsert，不可用中心数据库替代本地 SQLite 写入路径。
- PostgreSQL 建库/建角色/授权 SQL 只能作为 `scripts/pgsql/` 中的人工执行资产，应用不得自动执行；日常同步默认不执行 DDL，只有显式 `--pg-manage-schema` 的管理员/迁移 DSN 可做 additive migration。操作步骤见 `docs/POSTGRESQL_SETUP.md`。
- 便携迁移包的权威模板在 `templates/portable/`；不要手工维护输出目录中的脚本来反向代表源码。修改生成契约时同步更新 `src/devin_token_analytics/portable_bundle.py`、`docs/CR-001-portable-migration-bundle.md`、分发/PostgreSQL 文档和测试。

## Git 约定

- 本地提交身份：`notebook <tiankongzhise@163.com>`。
- 提交前检查 `git status`，确保没有 `.venv`、源数据库副本、WAL/SHM sidecar、CSV 数据或隐私文本。
- 不主动 push；用户明确要求时再 push。

## 当前验证基线

已在 2026-12-03 跑通：

- `uv run devin-tokens all`（未配置 DSN 时 PostgreSQL sync 降级为 deferred，不阻断本地 pipeline）
- `uv run devin-tokens sync --pg-dsn <不可达测试 DSN>`（连接失败按预期返回 2，错误脱敏写入 `sync_meta`，outbox 保留）
- `uv run devin-tokens serve --host 127.0.0.1 --port 8877 --no-pg-sync`，验证 `/api/dashboard` 含设备/账号/sync_status、`POST /api/sync` 增量合并、确认头停机
- `uv run python -m unittest discover -s tests -v`（24 tests OK）
- `uv run python -m compileall -q src scripts tests`
- `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-webui.ps1 -NoBrowser` / `uv run python scripts/webui_service.py stop`，并验证 `/api/server-info`、重复 start 复用、启动脚本退出且不等待后台服务、停机后元数据清理
- `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-webui-shortcut.ps1`，并验证桌面 `Devin Token WebUI.lnk` 的 Target/Arguments/WorkingDirectory

已在 2026-12-04 跑通：

- `uv run devin-tokens all`（未配置 DSN 时 PostgreSQL sync 降级为 deferred，不阻断本地 pipeline）
- `uv run devin-tokens serve --host 127.0.0.1 --port 8877 --no-pg-sync`，验证 `/api/server-info`、`/api/dashboard` 含 `device_accounts`/`sync_status`，确认头停机成功
- `uv run python -m unittest discover -s tests -v`（29 tests OK）
- `uv run python -m compileall -q src scripts tests`
- 使用临时 `pglast` 对 `scripts/pgsql/*.sql` 中替换默认变量后的 SQL 语句做 parser 语法检查（01: 6 statements，02: 13 statements）；本机仍无 PostgreSQL/Docker，未做真实服务端权限集成测试

已在 2026-12-06 跑通（pgacl-preset 真实 PostgreSQL 端到端）：

- pgacl-preset provisioning 一次性 token 签发项目库与 admin/app/readonly 三账号；密码只写 Windows 凭据管理器（未回显、未落盘），文档与配置只记录凭据标识
- `uv run devin-tokens sync --pg-manage-schema --pg-schema public --pg-password-credential <admin target>`：admin 账号 migration 建表成功并完成首轮同步
- `uv run devin-tokens sync`（用户级配置 app 凭据标识，`pg_schema=public`）：最小权限运行时账号 readiness 检查通过，反复运行直至 outbox backlog 清零（pending=0）
- 实测权限矩阵：admin 全权限+schema CREATE；app 复制表 SELECT/INSERT/UPDATE、无 DELETE、sequence USAGE 有、无 schema CREATE；readonly 仅 SELECT——与最小权限设计一致
- 注意：pgacl-preset contract 只承诺 custom 账号对 admin 之后新建表的 default privileges，sequence USAGE 实测有效但未在 contract 显式承诺；重新 provisioning 后必须重新验证
- 2026-12-06 事务回归修复：psycopg 默认非 autocommit 时，readiness SELECT 会留下隐式外层事务，使 upsert batch 实际只是 savepoint，连接关闭后中心表 rollback 但 sequence 与本地水位仍前进；已改为连接级 `autocommit=True`，并用真实库复核本地/远端 key set 完全一致后重启 WebUI worker

已在 2026-12-06 完成公开发版（v0.1.0）：

- git 历史经 filter-repo 清除 `data/devin_tokens.sqlite` 与 `reports/devin_token_report.md`（本地 `../devin-token-analytics-pre-filter-backup.bundle` 留有重写前备份，确认无误后可删）；远端 tree 复核 0 敏感文件
- 隐私门禁测试 `test_no_privacy_data_or_secrets_tracked_in_git` 机器强制（数据文件/带密码 DSN/provisioning token 形态扫描）
- PyInstaller 单文件二进制（`devin-tokens.spec`，约 13.9MB）实测：`all` 全流程含真实 pg 同步、`serve` 打包资产字节级一致、确认头停机正常；frozen 模式数据产物落在 exe 旁（便携模式）
- GitHub 认证走 Windows 凭据 `github-tk` + 仓库本地凭据助手；git 需显式 `HTTPS_PROXY` 环境变量；release v0.1.0 已上传 exe 资产
- `uv run python -m unittest discover -s tests`（34 tests OK）、`uv run python -m compileall -q src scripts tests`

已在 2026-12-07 跑通（CR-001 便携迁移包）：

- `uv run python -m unittest discover -s tests -v`（43 tests OK）、`uv run python -m compileall -q src scripts tests`
- `cd tools/pg-cred-migrate && go test -count=1 ./... && go vet ./...`；`scripts/build-pg-cred-migrate.ps1` 与 `scripts/build-binary.ps1` 均通过，`dist\devin-tokens.exe --help` / `dist\pg-cred-migrate.exe --help` smoke 通过
- frozen `dist\devin-tokens.exe serve` 在隔离目录/高端口验证 WebUI 迁移包 API：loopback + 确认头生成完整包，真实 Go `--passphrase-stdin` 加密导出成功；13 个输出文件、manifest 12 项 SHA256 全部匹配，迁移包无明文凭据字段/口令，输出无 `data/`、`reports/` 或 SQLite 产物，确认头停机成功
- 生成器单元测试覆盖：overwrite 冲突、无凭据包文件清单、凭据导出失败不留半套生成文件、口令只经 stdin 不进 argv、嵌入式秘密 config 拒绝且不泄漏秘密值、API 类型/确认头失败不调用生成器
- `uv run devin-tokens all` 正常 pipeline 通过：import 16,639 generations，analyze 10,289 rows，报告生成，PostgreSQL sync ok（push/pull 正常，outbox 按批次继续待推）
- `C:\Users\tiank\Desktop\temp\temp-sec` 已由生成器重写为规范产物；用户已生成的加密迁移包保留，模板/二进制/manifest hash 复核一致且无隐私运行产物

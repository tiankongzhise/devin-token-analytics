# TEST_PLAN

## 单元测试

当前 `tests/test_pipeline.py` 覆盖：

1. assistant metrics 按 `request_id` 去重；
2. token 字段、缓存写入上报标记、total 口径；
3. rate limit 时间、reset、session 提取；
4. aggregate token/速率计算；
5. 日汇总零填充与前一日环比；
6. 纳秒 ISO 时间解析；
7. 相邻限额 pair 的命中间隔、reset 后消耗和等效恢复速率；
8. 月末同日数缺失时回退到上月最后一日并备注；
9. 增量提取的 `since_row_id` 与上一完整分钟 cutoff；
10. 今日自然日模型分布不沿用最近限额日窗口；
11. paid usage quota 日志的 daily/weekly 类型、session 与事件类型提取；
12. paid quota 对照窗口只计入 Claude，free-limit recovery/window 只计入 SWE；
13. WebUI 静态关闭按钮、`/api/server-info` 与 `/api/shutdown` 的确认头校验、loopback 停机路径和 `serve_forever` 退出；
14. PowerShell 隐藏启动脚本、桌面快捷方式生成脚本的关键参数，以及 VBScript 入口已移除；
15. Session Top 的 loopback 标题注释：从源 `sessions.db` 读取用户可见标题、缺失标题时保留内部 id fallback，且不向 analytics schema 写入标题；
16. Devin 本地 account/org/session 注解解析、账号标签邮箱去除、active fallback 与 no-account 归因；
17. 设备 namespace 后的稳定 event key，避免不同设备 request/log 证据冲突；
18. 设备/账号/设备×账号聚合；
19. 全量导入只替换本机设备事实并保留远端复制行，且只有本机新事实进入 outbox；
20. PostgreSQL schema identifier 校验、同步错误脱敏，以及 fake PostgreSQL pull：远端行落本地、不重新入队、限流 episode 自动重建；
21. PostgreSQL DDL migration opt-in：配置解析只允许 CLI 显式启用、schema readiness 只读检查、`sync_once` 默认不调用 `ensure_pg_schema`、显式 `manage_schema` 才迁移；
22. `scripts/pgsql/` 手动初始化 SQL 保持正向授权，可创建项目库/角色并授予 runtime/readonly 所需权限，且不包含撤销、删除或清理其他对象的操作；
23. Windows 凭据注入：`inject_dsn_credentials` percent-encode 用户名/密码、替换已有 userinfo、拒绝 keyword 形式 DSN；`pg_password_credential` 解析优先级 CLI > env > 用户配置；凭据缺失时连接在发起网络请求前失败且错误不含秘密；
24. 便携迁移包：生成器覆盖冲突/overwrite 语义、只复制合同内文件、config 嵌入式秘密拒绝且错误不泄漏秘密值、`pg-cred-migrate` 口令只经 stdin 不传 argv、WebUI 静态入口存在、`POST /api/portable-bundle` 确认头与失败时不写输出。

## 集成验证

每次交付前运行：

```bash
uv run devin-tokens all
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
cd tools/pg-cred-migrate && go test ./... && go vet ./...
```

修改二进制或便携迁移包时还应运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-pg-cred-migrate.ps1
```

人工抽查：

- `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-webui.ps1 -NoBrowser` 后 `/api/server-info` 可访问、脚本进程会退出而不等待后台 WebUI、重复 start 不产生第二份服务、`uv run python scripts/webui_service.py stop` 后端口释放且 `data/webui-service.json` 被清理；
- `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-webui-shortcut.ps1` 能在桌面生成 `Devin Token WebUI.lnk`，其 Target/Arguments/WorkingDirectory 指向本仓库启动脚本；
- `summary_scopes` 中 `current_day_all` 与 `today_through_limit_all` 的日期边界符合“今天 / 限额日”定义，并与报告核心表一致；
- `rate_limit_episodes.first_seen_local` 与日志证据一致；
- `usage_quota_episodes` 中 daily/weekly 命中时间与日志证据一致，且 free/paid 两套窗口的模型构成互不混入；
- `usage_events` 行数等于各设备唯一 generation 合并数；同一设备内不存在重复 `(device_id, request_id)`；
- `summary_device` / `summary_account` / `summary_device_account` 与 `usage_events` 手工 SQL 汇总一致；
- 未配置 PostgreSQL 时 `all`/`serve` 不失败；配置不可达测试 DSN 时 `sync` 返回失败但 outbox 保留且错误不含密码；运行时 DSN 未带 `--pg-manage-schema` 时不发出 DDL，schema 未初始化/不可见时错误提示迁移路径；
- WebUI「迁移包」页能在临时绝对路径生成完整便携包，`bundle-manifest.json` hash/大小与实际文件一致，加密迁移包结构为预期 PBKDF2 + AES-GCM 格式，输出不含 `data/`、`reports/`、SQLite/WAL/SHM、明文数据库密码或迁移口令；
- 报表和 SQLite 没有 prompt/正文/工具内容、会话标题、登录邮箱或认证秘密。

## 后续应补测试

- 跨月、跨 ISO 周和闰年日期；
- 缺失/中断 generation 的 null metrics；
- 多个 rate-limit episode；
- source DB WAL snapshot fallback；
- schema v5→v6 fixture migration；
- 真实 PostgreSQL 服务的端到端 push/pull/reconcile 集成测试已在 2026-12-06 通过 pgacl-preset 部署跑通（admin migration、app 最小权限同步至 pending=0、三账号权限矩阵实测符合设计）；尚未覆盖的是手动执行 `scripts/pgsql/` 自托管路径的真实服务端验证（本机无 PostgreSQL/Docker，仅覆盖离线降级、fake pull 与 SQL parser 语法检查）；
- WebUI 前端浏览器端渲染 smoke test（当前已覆盖 `/api/dashboard` 标题字段注入和静态元素）。

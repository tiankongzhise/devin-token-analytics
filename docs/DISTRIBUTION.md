# 二进制分发与多设备接入

本文档描述 GitHub Releases 二进制版本的使用方法（接入新设备）和 maintainer 的发版流程。

## 新设备接入（使用二进制）

### 前提

- Windows 设备，已安装并使用 Devin CLI/Desktop（`%APPDATA%\Devin\cli\sessions.db` 与 `cli/logs` 存在）；工具本身不依赖 uv/Python/源码。
- 从 GitHub Releases 下载 `devin-tokens.exe`，放入一个专用目录（例如 `D:\tools\devin-tokens\`）。SQLite 数据产物和 Markdown 报告默认生成在 **exe 所在目录**下的 `data/`、`reports/` 子目录（便携模式），可用 `--sqlite-path` / `--report-path` 覆盖。

### 本地单设备使用（无需任何配置）

```powershell
devin-tokens.exe all       # 导入 + 分析 + 报告
devin-tokens.exe serve     # http://127.0.0.1:8765/ WebUI
```

设备 id 自动使用该机的 Devin `installation_id`，多设备间不会冲突。

### 启用多设备 PostgreSQL 同步

同步是可选的；不配置时一切本地功能不受影响。启用需要两类信息，**都由管理员/人提供，项目不保管、不分发**：

1. 非秘密连接信息：PostgreSQL host、port、数据库名；
2. 数据库账号凭据：由人预先存入本机 Windows 凭据管理器（target 的 UserName 字段为数据库用户名，blob 为密码）。项目只假设凭据已存在；缺失时同步报错并提示需要账号，本地导入/分析/报告不受影响。

创建 `%APPDATA%\devin-token-analytics\config.json`：

```json
{
  "pg_dsn": "postgresql://<pg-host>:<port>/<db-name>?sslmode=prefer",
  "pg_schema": "public",
  "pg_password_credential": "<管理员提供的凭据 target>",
  "pg_sync_interval_seconds": 60
}
```

注意：

- `pg_dsn` 中**不写用户名和密码**；连接时应用从 Windows 凭据读取并在内存注入。
- 当前 pgacl-preset 部署的 schema 固定为 `public`。
- 凭据缺失/错误时，`sync` 输出和 WebUI「设备/账号」页会显示脱敏错误（包含缺失的 target 名）；本地 pipeline 不中断，outbox 保留，凭据补齐后自动续传。
- 管理员账号只用于一次性 migration，**不要**把管理员凭据配置到日常设备；日常设备只使用运行时账号（无 DELETE、无 DDL）。

### 升级

下载新版 exe 直接替换即可；`data/`、`reports/` 和用户级配置不受影响。

## Maintainer 发版流程

1. 确认 Definition of Done：测试、compileall、`all`、serve smoke（见 `AGENTS.md`）。
2. 确认隐私门禁：`test_no_privacy_data_or_secrets_tracked_in_git` 通过，`git status` 无 `data/`、`reports/`。
3. 构建二进制：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
   ```

4. 本地 smoke：`dist\devin-tokens.exe --help`；在临时目录运行一次 `all` 与 `serve`（验证打包的 web 资产与 psycopg/凭据读取）。
5. `git tag v<x.y.z>` 并 push tag；在 GitHub Releases 创建对应 release，上传 `dist/devin-tokens.exe`（二进制是发布构件，不进 git）。
6. release notes 写明：schema 兼容性（是否需要重新 migration）、设备接入注意事项。

## 边界

- `scripts/start-webui.ps1` / `scripts/webui_service.py` / 桌面快捷方式安装器是**源码检出**环境的后台服务工具，不属于二进制分发的一部分；二进制用户直接运行 `devin-tokens.exe serve`。
- 二进制不包含任何凭据、DSN、设备数据；数据产物只在使用设备上本地生成。

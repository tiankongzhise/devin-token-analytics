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

### 生成便携迁移包（推荐的多设备复制方式）

如果第一台设备已经配置好 PostgreSQL 同步，推荐通过 WebUI「迁移包」页生成一个可直接复制的便携文件夹，而不是手工拼凑二进制、配置和脚本：

1. 在第一台设备构建或使用最新 `devin-tokens.exe`，启动 WebUI；
2. 打开「迁移包」页，填写一个绝对输出路径；
3. 默认启用“包含加密凭据迁移包”，输入至少 12 个字符的迁移口令；
4. 生成后把整个输出文件夹复制到第二台 Windows 设备的最终长期使用位置；
5. 在第二台设备依次运行 `import-pg-credentials.cmd` 和 `install-webui-shortcut.cmd`。

输出文件夹包含 `devin-tokens.exe`、`pg-cred-migrate.exe`、非秘密 `config.json`、加密凭据迁移包、图标、安装/启动脚本、`PORTABLE_README.md` 和 `bundle-manifest.json`。它不包含 `data/`、`reports/`、SQLite/WAL/SHM、会话标题或明文数据库密码。详细安全约束见 [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md) 与 [CR-001](CR-001-portable-migration-bundle.md)。

### 启用多设备 PostgreSQL 同步

同步是可选的；不配置时一切本地功能不受影响。启用需要两类信息，**都由管理员/人提供，项目不保管、不分发**：

1. 非秘密连接信息：PostgreSQL host、port、数据库名；
2. 数据库账号凭据：由人预先存入本机 Windows 凭据管理器（target 的 UserName 字段为数据库用户名，blob 为密码）。项目只假设凭据已存在；缺失时同步报错并提示需要账号，本地导入/分析/报告不受影响。

如果需要在设备间迁移三个分级凭据，优先使用上节 WebUI 生成的便携迁移包；只有需要手工底层流程时才直接使用独立的 Go 二进制 `pg-cred-migrate.exe`。步骤见 [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md) 的「跨设备迁移凭据与便携迁移包」。也可以仍由管理员按原有安全流程直接写入凭据管理器。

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

下载新版 exe 直接替换即可；`data/`、`reports/` 和用户级配置不受影响。WebUI「更新模型定价」生成的 `data/pricing_snapshot.json` 只是公开模型定价的本地运行时覆盖，也会保留；若新版 exe 内嵌更新的定价基线，启动时会自动忽略日期更旧的覆盖文件（不会删除它）。

## Maintainer 发版流程

1. 确认 Definition of Done：测试、compileall、`all`、serve smoke（见 `AGENTS.md`）。
2. 确认隐私门禁：`test_no_privacy_data_or_secrets_tracked_in_git` 通过，`git status` 无 `data/`、`reports/`。
3. 构建二进制：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-binary.ps1
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-pg-cred-migrate.ps1
   ```

4. 本地 smoke：`dist\devin-tokens.exe --help` 与 `dist\pg-cred-migrate.exe --help`；在临时目录运行一次 `all` 与 `serve`（验证打包的 web 资产与 psycopg/凭据读取），并通过 WebUI「迁移包」页或便携生成 API 在临时目录生成一次迁移包。
5. `git tag v<x.y.z>` 并 push tag；在 GitHub Releases 创建对应 release，上传 `dist/devin-tokens.exe` 和 `dist/pg-cred-migrate.exe`（二进制是发布构件，不进 git）。
6. release notes 写明：schema 兼容性（是否需要重新 migration）、设备接入注意事项。

## 边界

- `scripts/start-webui.ps1` / `scripts/webui_service.py` / `scripts/install-webui-shortcut.ps1` 是**源码检出**环境的后台服务工具；`templates/portable/` 则是二进制便携迁移包的模板代码，由生成器复制到输出文件夹，二者不要混用。
- 二进制不包含任何凭据、DSN、设备数据；数据产物只在使用设备上本地生成。便携迁移包中的 `config.json` 是从本机用户级配置复制出的非秘密连接信息，加密凭据迁移包只含密文。

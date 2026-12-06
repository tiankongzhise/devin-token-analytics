# PostgreSQL 初始化与权限模型

本文档描述本项目可选 PostgreSQL 交换层的两种初始化方式：

- **方式 A：pgacl-preset provisioning 服务**（本机当前实际使用）：由外部服务一次性签发项目数据库与分级账号；
- **方式 B：手动执行 SQL**（自托管 PostgreSQL 时的后备路径）：`scripts/pgsql/` 下的 SQL 由人使用 PostgreSQL 超级账号手动执行。

无论哪种方式，本项目代码都不会读取、渲染或自动执行 `scripts/pgsql/` 下的 SQL 文件；数据库密码不得进入仓库、文档、命令行参数或用户级配置文件。

## 方式 A：pgacl-preset provisioning 服务（当前部署）

### 边界与凭据保管

- provisioning 通过 `https://pgacl-preset.baichengedu.com/api/agent/contract` 描述的 API 完成；token 一次性消耗，仅用于 provisioning。
- 服务返回的数据库密码**只写入本机 Windows 凭据管理器**，不回显、不落盘、不进入仓库和文档。文档与配置只记录凭据标识（target 名）。
- 已为本项目 provisioning 的凭据标识：
  - `devin-token-analytics/pgsql/devin_token_analytics/admin`：管理员/迁移账号
  - `devin-token-analytics/pgsql/devin_token_analytics/app`：运行时同步账号（`SELECT/INSERT/UPDATE`，无 `DELETE`）
  - `devin-token-analytics/pgsql/devin_token_analytics/readonly`：只读账号
- 凭据 target 的 UserName 字段保存数据库用户名，blob 保存密码；应用通过 `pg_password_credential` 配置该标识，连接时在内存中读取并注入 DSN。
- 主机、端口、库名等非秘密连接信息保存在仓库外的用户级配置（`%APPDATA%\devin-token-analytics\config.json`），不记录在本文档。

### 跨设备迁移凭据与便携迁移包

在不同 Windows 设备间迁移 `admin` / `app` / `readonly` 三个凭据时，推荐使用 WebUI「迁移包」页生成完整便携迁移包。生成器会把主程序二进制、凭据迁移二进制、非秘密配置、图标、安装/启动脚本、说明和 SHA256 manifest 写入用户选择的输出文件夹；启用凭据导出时还会生成一次性加密 Markdown 迁移包。迁移包不包含本机分析数据库、Markdown 报告、会话标题或明文数据库密码。

迁移口令至少 12 个字符。交互式命令行导出仍使用无回显输入；WebUI 生成时，口令只通过 loopback POST 发送到本机服务，并由服务通过 stdin 传给 `pg-cred-migrate.exe export --passphrase-stdin`。口令不得作为命令行参数，也不得写入日志、SQLite、报告或 manifest。`--passphrase-stdin` 只允许本机自动化读取一次口令，不是口令值参数。

加密格式为 PBKDF2-HMAC-SHA256 600,000 次迭代 + AES-256-GCM；Markdown 只包含凭据标识和加密负载。它是一次性传输载体，不是凭据存储位置；导入验证成功后必须删除。

#### 生成便携迁移包

在有源码和 Go 工具链的设备上先构建两个二进制（仓库根目录）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-binary.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-pg-cred-migrate.ps1
```

启动 WebUI：

```powershell
uv run devin-tokens serve
```

打开 http://127.0.0.1:8765/ 的「迁移包」页，填写一个绝对输出路径、迁移口令并生成。也可以使用已构建的 `dist\devin-tokens.exe serve` 从二进制 WebUI 生成。输出文件夹可直接复制到第二台 Windows 设备。

#### 第二台设备导入与安装

先把整个输出文件夹复制到最终长期使用位置，再执行：

```cmd
import-pg-credentials.cmd
install-webui-shortcut.cmd
```

导入会要求输入同一个口令，并把三个凭据写回第二台设备的 Windows 凭据管理器。已存在的 target 默认跳过；确认要覆盖时执行 `import-pg-credentials.cmd --overwrite`。`install-webui-shortcut.cmd` 会在配置缺失时复制非秘密 config、执行 `devin-tokens.exe all` 初始化本地 SQLite/报告并创建桌面 WebUI 快捷方式。

如需手工执行底层工具，也可以运行 `pg-cred-migrate.exe export` / `import`；不使用 `--passphrase-stdin` 时口令通过交互式无回显输入读取。手工复制配置前必须确认其中只含无密码 DSN、schema 和凭据标识；如果其中曾写入带密码 DSN，不要复制，应在第二台设备重建为无密码配置。

### 服务约束

- 该服务只支持 `public` schema，因此本部署必须配置 `pg_schema: public`（而不是自托管路径默认的 `devin_tokens`）。
- custom 账号的 default privileges 按 contract 只承诺覆盖“项目管理员之后在 public schema 创建的新表”；2026-12-06 实测 sequence `USAGE` 对运行时账号同样有效（`nextval` 可用），但该行为未在 contract 中显式承诺，若未来 provisioning 新版服务必须重新验证。
- 该服务不支持对存量表补授权（`existing_table_grants: false`），因此必须先 provisioning、再用管理员账号执行 migration 建表，顺序不能反。

### 用户级配置（机器本地，仓库外）

```json
{
  "pg_dsn": "postgresql://<pg-host>:5432/<db-name>?sslmode=prefer",
  "pg_schema": "public",
  "pg_password_credential": "devin-token-analytics/pgsql/devin_token_analytics/app"
}
```

注意 DSN 中**不写用户名和密码**；连接时应用从 Windows 凭据读取用户名/密码并在内存中注入。该机制只支持 `postgresql://` URI 形式 DSN，不支持 keyword 形式。

### migration（管理员账号，显式一次性执行）

```bash
uv run devin-tokens sync \
  --pg-manage-schema \
  --pg-schema public \
  --pg-dsn "postgresql://<pg-host>:5432/<db-name>?sslmode=prefer" \
  --pg-password-credential "devin-token-analytics/pgsql/devin_token_analytics/admin"
```

命令行中只有凭据标识，没有秘密。migration 完成后，日常 `sync` / `all` / `serve` 不需要任何额外参数，直接读取用户级配置中的运行时账号凭据标识。

### 2026-12-06 实测权限矩阵

provisioning + migration 完成后，用各账号实测 `has_table_privilege` / `has_sequence_privilege` / `has_schema_privilege`：

| 账号 | 复制表 SELECT | INSERT | UPDATE | DELETE | sequence USAGE | schema CREATE |
|---|---|---|---|---|---|---|
| admin | 有 | 有 | 有 | 有 | 有 | 有 |
| app | 有 | 有 | 有 | **无** | 有 | 无 |
| readonly | 有 | 无 | 无 | 无 | 无 | 无 |

与项目设计的最小权限模型一致；首轮全量 backlog 已通过 app 账号全部同步完成（pending=0）。

## 方式 B：手动执行 SQL（自托管后备路径）

## 边界

- 只使用正向授权：`CREATE ROLE`、`CREATE DATABASE`、`GRANT`、schema 归属和 default privileges。
- 不做批量权限清理，不执行撤销权限操作，不修改 `public` 角色或其他数据库。
- 只操作本项目专用数据库、项目 schema 和项目角色。
- SQL 脚本不包含真实密码；密码只通过执行时的 psql 变量传入。
- PostgreSQL 仍只是异步最终一致交换层；本机 SQLite 写入、分析和 WebUI 不依赖 PostgreSQL 可用。

重要限制：PostgreSQL 没有“正向授权即可禁止连接其他数据库”的机制，而且数据库级 `CONNECT` 默认可能由 `PUBLIC` 继承。本脚本按用户要求不做撤销权限操作，因此它**不会也不能单独形成跨数据库连接级 deny**。它做到的是：不给项目角色授予任何其他数据库或 schema 的正向权限；在常见 PostgreSQL 部署中，其他数据库的用户表本来也不会授予 `PUBLIC` 数据读取权限。若需要强制连接级隔离，必须由数据库管理员在项目边界之外使用 `pg_hba.conf` 或针对性的数据库权限管理完成；那不属于本脚本范围。

## 角色模型

| 角色 | 默认名 | 用途 | 项目内权限 |
|---|---|---|---|
| 管理员/迁移账号 | `devin_token_admin` | 项目数据库 owner、新建 schema owner、执行 additive DDL migration | 项目 schema 内全部对象管理权限 |
| 运行时同步账号 | `devin_token_app` | `sync` / `all` / WebUI worker 的正常同步 DSN | 复制表 `SELECT/INSERT/UPDATE`，sequence `USAGE`；无 DDL、无 `DELETE` 授权 |
| 只读分析账号 | `devin_token_readonly` | 人工查询、BI 或审计 | 复制表 `SELECT` |

默认对象名：

- 数据库：`devin_token_analytics`
- schema：`devin_tokens`
- 管理员：`devin_token_admin`
- 运行时账号：`devin_token_app`
- 只读账号：`devin_token_readonly`

如需改名，在两个脚本执行前都用同名 psql 变量覆盖：`db_name`、`schema_name`、`admin_user`、`app_user`、`readonly_user`。建议使用小写 PostgreSQL 标识符。应用默认 schema 也是 `devin_tokens`；如果存在早期手工使用 `public` 的部署，必须显式配置 `--pg-schema public` 并自行确认对应授权。

## 手动执行 SQL

前提：已安装 `psql`，并能用 PostgreSQL 超级账号或具备 `CREATEROLE`/`CREATEDB` 权限的管理员账号连接服务器。以下示例假设当前目录是仓库根目录，管理员连接数据库为 `postgres`。

### 推荐：交互式设置密码变量，避免密码进入 shell 历史或进程参数

```bash
psql -h <pg-host> -p 5432 -U postgres -d postgres
```

进入 psql 后执行：

```sql
\set admin_password '<替换为管理员密码>'
\set app_password '<替换为运行时同步账号密码>'
\set readonly_password '<替换为只读账号密码>'
\i scripts/pgsql/01_cluster_init.sql
\c devin_token_analytics
\i scripts/pgsql/02_project_privileges.sql
```

如果使用非默认对象名，在运行第一个脚本前同时设置，例如：

```sql
\set db_name 'devin_token_analytics'
\set schema_name 'devin_tokens'
\set admin_user 'devin_token_admin'
\set app_user 'devin_token_app'
\set readonly_user 'devin_token_readonly'
```

### 也可以非交互执行

```bash
psql -h <pg-host> -p 5432 -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -v admin_password='<替换为管理员密码>' \
  -v app_password='<替换为运行时同步账号密码>' \
  -v readonly_password='<替换为只读账号密码>' \
  -f scripts/pgsql/01_cluster_init.sql

psql -h <pg-host> -p 5432 -U postgres -d devin_token_analytics -v ON_ERROR_STOP=1 \
  -f scripts/pgsql/02_project_privileges.sql
```

注意：这种方式可能让密码进入 shell 历史、终端 scrollback 或进程列表；只在可信本机临时使用，执行后清理历史或改用交互式方式。

### 幂等性与已有对象

- 角色不存在时才创建；角色已存在时不会修改或轮换密码，但仍会被授予本项目数据库/schema 的正向权限。执行前必须确认这些角色确实只属于本项目；否则应改用新的项目专用角色名。
- 数据库不存在时才创建；数据库已存在时脚本不会更改 owner。若沿用已有数据库，管理员应先确认它确为本项目专用数据库。
- schema、表和 sequence 授权语句可以重复执行。
- `02_project_privileges.sql` 会设置 default privileges，使之后由 `devin_token_admin` 创建的表和 sequence 自动授予运行时/只读账号。

## 初始化或升级项目表结构

SQL 脚本只负责建库、建角色、项目 schema 和授权；PostgreSQL 复制表由项目迁移逻辑创建，且必须由管理员/迁移账号显式执行。先确保本机 SQLite 已存在：

```bash
uv run devin-tokens all --no-pg-sync
```

然后使用管理员/迁移账号执行一次带 DDL 权限的同步 migration。推荐先由人把管理员账号的用户名/密码存入 Windows 凭据管理器（target 的 UserName 字段存数据库用户名、blob 存密码），再用凭据标识执行，密码不出现在命令行：

```bash
uv run devin-tokens sync \
  --pg-dsn "postgresql://<pg-host>:5432/devin_token_analytics" \
  --pg-schema devin_tokens \
  --pg-manage-schema \
  --pg-password-credential "<管理员凭据 target>"
```

`--pg-manage-schema` 是唯一允许项目执行 PostgreSQL DDL/additive migration 的开关；它只能通过 CLI 单次显式传入，不能写入长期 config/env。除非确实在做迁移，否则不要把管理员 DSN 配进 `serve` 或长期用户配置。

## 日常运行配置

迁移完成后，日常同步和 WebUI 只使用运行时同步账号。推荐密码只存 Windows 凭据管理器、配置中只写凭据标识：

```json
{
  "pg_dsn": "postgresql://<pg-host>:5432/devin_token_analytics",
  "pg_schema": "devin_tokens",
  "pg_password_credential": "<Windows 凭据 target>",
  "pg_sync_interval_seconds": 60
}
```

Windows 凭据 target 的 UserName 字段存数据库用户名、blob 存密码；应用连接时在内存注入，密码不出现在配置文件和命令行。若不用凭据机制，也可以把带密码的完整 DSN 放入 `pg_dsn`，但该配置仍必须放在仓库外的用户级配置文件中，不要提交真实 DSN 或密码。正常运行时项目会先进行只读 schema readiness 检查，然后只执行同步所需的 DML；若 schema 未初始化或账号权限不足，错误会提示先手动初始化并用管理员账号执行 `--pg-manage-schema` migration。

## 手动验证

migration 完成后，可在项目数据库中检查权限是否符合预期：

```sql
SELECT
  grantee,
  table_name,
  string_agg(privilege_type, ',' ORDER BY privilege_type) AS privileges
FROM information_schema.table_privileges
WHERE table_schema = 'devin_tokens'
GROUP BY grantee, table_name
ORDER BY table_name, grantee;

SELECT
  grantee,
  object_name,
  privilege_type
FROM information_schema.usage_privileges
WHERE object_schema = 'devin_tokens'
ORDER BY object_name, grantee, privilege_type;
```

预期要点：

- `devin_token_app` 对 5 张复制表有 `SELECT`、`INSERT`、`UPDATE`，没有 `DELETE`；
- `devin_token_app` 对 `devin_token_sync_seq` 有 `USAGE`；
- `devin_token_readonly` 对复制表只有 `SELECT`；
- 项目角色没有获得任何其他数据库或 schema 的正向授权。

# CR-001：便携迁移包生成与 WebUI 入口

| 项 | 内容 |
|---|---|
| 状态 | 已实现并验证 |
| 提出日期 | 2026-12-06 |
| 影响范围 | localhost WebUI、二进制分发、PostgreSQL 凭据迁移、便携安装脚本 |
| 相关文档 | `docs/DISTRIBUTION.md`、`docs/POSTGRESQL_SETUP.md`、`docs/ARCHITECTURE.md` |

## 1. 背景

当前跨 Windows 设备部署需要手工组合多类文件：主程序二进制、凭据迁移二进制、加密凭据迁移包、非秘密配置、图标、安装/启动脚本。手工拼装容易产生中间产物漂移：脚本来源不明、文档步骤过期、二进制版本不一致、凭据迁移包与普通生成文件混在一起。

本 CR 将“生成可复制到其他 Windows 设备直接使用的便携迁移包”系统化为项目能力：代码负责生成，WebUI 提供入口，输出目录只承载产物。

## 2. 目标

1. 在 localhost WebUI 新增“迁移包”入口。
2. 用户填写一个本机文件夹地址后，WebUI 在该文件夹生成完整便携迁移包。
3. 便携迁移包复制到第二台 Windows 设备后，用户只需要按包内说明执行导入/安装脚本。
4. 明确区分源代码、模板代码、构建产物和每次生成的迁移包产物。
5. 不把 SQLite 数据、Markdown 报告、明文秘密或 PostgreSQL 密码放入迁移包。

## 3. 非目标

1. 不在 WebUI 展示或导出数据库明文密码。
2. 不把本机分析数据、会话标题、报告或 Devin 原始数据库复制进迁移包。
3. 不自动删除输出目录中的未知文件。
4. 不将输出目录设计为zip安装包；当前契约是“可直接复制的文件夹”。
5. 不让桌面快捷方式每次启动都执行 `devin-tokens.exe all`；初始化/刷新在安装脚本中显式执行，避免双击后长时间无可见进度。

## 4. 代码与产物边界

| 类别 | 内容 | 是否进 git | 说明 |
|---|---|---:|---|
| 源代码 | `src/devin_token_analytics/portable_bundle.py`、WebUI 前端、`webserver.py` API、测试 | 是 | 生成逻辑的唯一权威实现 |
| 模板代码 | `templates/portable/*.cmd`、`*.ps1`、`PORTABLE_README.md` | 是 | 会被复制进每个迁移包；修改模板影响后续生成物 |
| Go 源代码 | `tools/pg-cred-migrate/` | 是 | 凭据加密导出/导入的唯一权威实现 |
| 构建产物 | `dist/devin-tokens.exe`、`dist/pg-cred-migrate.exe` | 否 | 由 build 脚本生成；迁移包复制这些二进制 |
| 用户配置产物 | 输出目录中的 `config.json` | 否 | 从本机 `%APPDATA%` 配置复制，只允许非秘密 DSN/schema/凭据标识 |
| 敏感传输产物 | 输出目录中的 `devin-token-analytics-pg-credentials-transfer.md` | 否 | 只含凭据标识与 AES-256-GCM 密文；导入验证后应删除 |
| 生成脚本产物 | 输出目录中的 `.cmd` / `.ps1` / `icon.ico` / `PORTABLE_README.md` / `bundle-manifest.json` | 否 | 从模板和资产生成；不应手工维护输出副本 |
| 隐私运行产物 | `data/`、`reports/`、SQLite/WAL/SHM、Markdown 分析报表 | 否 | 绝不进入迁移包 |

## 5. 功能需求

### 5.1 WebUI 输入

WebUI 新增“迁移包”页，提供：

- 输出文件夹路径文本框；
- “包含加密凭据迁移包”选项，默认启用；
- 迁移口令与确认口令输入框，口令至少 12 个字符；
- “覆盖同名生成文件”选项；
- 生成按钮与结果/错误展示。

### 5.2 输出契约

成功生成后，输出目录至少包含：

```text
devin-tokens.exe
pg-cred-migrate.exe
config.json
icon.ico
export-pg-credentials.cmd
import-pg-credentials.cmd
install-config.cmd
install-webui-shortcut.cmd
install-webui-shortcut-portable.ps1
start-webui-portable.ps1
PORTABLE_README.md
bundle-manifest.json
devin-token-analytics-pg-credentials-transfer.md   # 启用凭据导出时
```

生成器不得复制 `data/`、`reports/` 或任何 SQLite 分析产物。`bundle-manifest.json` 记录相对文件名、大小和 SHA256，不记录输出目录绝对路径。

### 5.3 覆盖规则

- 输出目录不存在时自动创建。
- 输出路径必须是绝对路径且不能是文件系统根目录。
- 若同名生成文件已存在，默认失败；用户显式选择覆盖后才覆盖。
- 覆盖只针对已知生成文件名，不删除或改动未知文件。
- 未请求重新导出凭据时，已有迁移包密文文件保持原样，并可计入 manifest。
- 生成器先在输出目录同级的临时目录中完成复制、凭据导出和 manifest 生成，再发布到目标目录；凭据导出等生成阶段失败不得留下半套生成文件。多文件发布本身无法做到跨文件事务，发布阶段若遇操作系统级错误仍按错误返回且不删除未知文件。

### 5.4 凭据导出安全

- WebUI API 仅接受 loopback 客户端。
- API 需要专用确认头，降低浏览器跨站表单/脚本误触发风险。
- 迁移口令只经 localhost POST 传给本机服务，并立即通过 stdin 传给 `pg-cred-migrate.exe`；不得作为命令行参数、不得写日志、不得写入 SQLite/报告/manifest。
- `pg-cred-migrate.exe` 仍不得提供“口令值”命令行参数；`--passphrase-stdin` 只允许本地自动化从 stdin 读取一次口令。
- 加密格式保持 PBKDF2-HMAC-SHA256 600,000 次迭代 + AES-256-GCM。

## 6. 安装侧行为

`install-webui-shortcut.cmd` 是第二台设备的一站式安装入口：

1. 若 `%APPDATA%\devin-token-analytics\config.json` 不存在，则从迁移包复制；已存在则不覆盖；
2. 执行 `devin-tokens.exe all` 生成/刷新本机 SQLite 与报告；
3. 确认 `data\devin_tokens.sqlite` 存在；
4. 创建桌面快捷方式。

桌面快捷方式只启动 WebUI，不每次执行 `all`。如需刷新数据，用户使用 WebUI“同步数据”或显式运行 `devin-tokens.exe all`。

## 7. 验收标准

1. Python 全量测试、Go 测试、编译检查通过。
2. 新 PyInstaller 二进制包含 WebUI 迁移包入口、模板和图标资源。
3. WebUI/API 在指定空目录生成完整迁移包，manifest 中文件 hash 与实际一致。
4. 加密迁移包不含明文用户名/密码；口令不出现在命令行、日志、SQLite、报告或 manifest。
5. 输出目录不包含 `data/`、`reports/`、SQLite/WAL/SHM 文件。
6. 在隔离目录执行 `install-webui-shortcut.cmd` 能完成 config 安装、初始化分析并创建快捷方式。
7. 临时手工拼装产物被更新为由生成器输出的规范产物，过期文档同步修正。

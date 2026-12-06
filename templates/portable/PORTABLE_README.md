# Devin Token Analytics 便携迁移包

本目录由 `devin-tokens` WebUI 的“迁移包”入口生成。请把整个目录复制到第二台 Windows 设备的最终长期使用位置后再执行安装；不要先从临时解压目录创建快捷方式，因为快捷方式会记录当前绝对路径。

## 文件说明

- `devin-tokens.exe`：主程序便携二进制。
- `pg-cred-migrate.exe`：PostgreSQL 凭据加密迁移工具。
- `devin-token-analytics-pg-credentials-transfer.md`：一次性加密凭据迁移包（启用凭据导出时存在）；只含密文和凭据标识，但仍应按敏感文件处理。
- `config.json`：非秘密 PostgreSQL 连接配置和凭据标识，不含数据库密码。
- `export-pg-credentials.cmd` / `import-pg-credentials.cmd`：凭据导出/导入入口。
- `install-config.cmd`：单独安装配置文件；已存在时默认不覆盖。
- `install-webui-shortcut.cmd`：一站式安装入口。
- `start-webui-portable.ps1` / `install-webui-shortcut-portable.ps1`：便携 WebUI 启动和快捷方式实现。
- `icon.ico`：桌面快捷方式图标。
- `bundle-manifest.json`：本次生成文件的 SHA256 清单。

## 第二台设备安装

如果本目录中存在 `devin-token-analytics-pg-credentials-transfer.md`，先运行：

```cmd
import-pg-credentials.cmd
```

输入生成迁移包时设置的口令。它会将 `admin` / `app` / `readonly` 三个凭据写回本机 Windows 凭据管理器。若目标凭据已存在，默认跳过；确认要替换时才执行：

```cmd
import-pg-credentials.cmd --overwrite
```

如果生成时未包含加密凭据迁移包，请先由管理员在第二台设备写入凭据，或回到第一台设备重新生成包含凭据的迁移包；否则本地分析仍可进行，但 PostgreSQL 同步会保持 deferred。然后运行：

```cmd
install-webui-shortcut.cmd
```

该脚本会自动完成：

1. 如果 `%APPDATA%\devin-token-analytics\config.json` 不存在，复制本目录的 `config.json`；已存在则不覆盖；
2. 执行 `devin-tokens.exe all`，导入本机 Devin 数据、生成 SQLite 和报告，并尝试 PostgreSQL 同步；
3. 创建桌面快捷方式 `Devin Token WebUI.lnk`。

之后双击桌面快捷方式即可启动 WebUI。快捷方式只启动服务，不会每次执行完整导入；平时可使用 WebUI 的“同步数据”按钮增量刷新。

## 安全注意

- 导入验证成功后，删除 `devin-token-analytics-pg-credentials-transfer.md` 或按敏感文件妥善保存。
- 不要把迁移口令写入文件、命令行或聊天记录。
- 本包不包含本机分析数据库、Markdown 报告、会话标题或明文数据库密码。
- 如需重新安装配置，可执行 `install-config.cmd --overwrite`，但这会覆盖第二台设备已有配置。

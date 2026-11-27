# AGENTS.md

## 项目状态

| 项 | 状态 |
|---|---|
| 项目类型 | 无 UI 的本地数据分析 pipeline |
| 当前阶段 | 初始实现已按用户明确要求端到端交付；后续进入增量维护 |
| 数据产物 | `data/devin_tokens.sqlite` |
| 报告产物 | `reports/devin_token_report.md` |
| 人工审核门 | 无 UI 粗图/高保真/Demo 门；后续若改变 token 口径、隐私边界或输出 schema，需先向用户确认 |

## 不可违反的约束

1. 本项目是 Python 项目，必须使用 `uv` 管理 `.venv`；测试和运行必须通过本项目虚拟环境，不得污染或依赖全局 Python 环境。
2. `.venv/`、原始 Devin `sessions.db` 副本、WAL/SHM sidecar、prompt、assistant 正文、工具输入/输出和会话标题不得提交。
3. 数据只写 SQLite，不写 CSV 作为数据存储格式。
4. 不要默认推送到远端；只有用户明确要求时才 push。
5. 本仓库本地 git 提交身份：`notebook <tiankongzhise@163.com>`。

## 常用命令（仓库根目录）

```bash
uv sync
uv run devin-tokens all
uv run devin-tokens serve
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
```

## 修改规则

- 修改 token 口径时同步更新 `README.md`、报告说明和测试。
- 修改 SQLite schema 时同步更新 `db.py`、分析表生成逻辑和 `docs/ARCHITECTURE.md`；优先考虑 additive migration。
- `cache_creation_tokens` 对 SWE 系列通常为 `null`：必须保留“已上报”和“未上报/覆盖率”的区别，不能把它宣传成真实零值。
- Devin 消息树复制同一 generation；必须按 `request_id` 去重，除非未来发现服务端对同一 `request_id` 会产生多个独立计费响应。

## Definition of Done

- `uv run python -m unittest discover -s tests -v` 通过；
- `uv run devin-tokens all` 能完整重建 SQLite 和报告；
- `uv run devin-tokens serve` 能在 localhost 提供 WebUI 与 `/api/dashboard`；
- 报告中的 limit 时间、核心 scope、分布和对比表与 SQLite 查询一致；
- 无隐私文本、无 `.venv`、无 CSV 数据文件进入 git。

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
uv run devin-tokens serve
```

## 测试

```bash
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
```

## 代码约定

- Python 标准库优先；新增依赖必须有明确收益并通过 `uv add` 管理。
- 不写 CSV；表格数据写 SQLite。
- 时间内部用 UTC epoch，展示层才转本地时间。
- 聚合函数保持纯 Python、可单元测试。
- 修改 schema 时更新 `db.py`、`docs/ARCHITECTURE.md`、README 数据字典和测试。

## Git 约定

- 本地提交身份：`notebook <tiankongzhise@163.com>`。
- 提交前检查 `git status`，确保没有 `.venv`、源数据库副本、WAL/SHM sidecar、CSV 数据或隐私文本。
- 不主动 push；用户明确要求时再 push。

## 当前验证基线

已在 2026-11-27/28 跑通：

- `uv run devin-tokens all`
- `uv run python -m unittest discover -s tests -v`（7 tests OK）
- `uv run python -m compileall -q src scripts tests`

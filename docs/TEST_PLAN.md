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
9. 增量提取的 `since_row_id` 与上一完整分钟 cutoff。

## 集成验证

每次交付前运行：

```bash
uv run devin-tokens all
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src scripts tests
```

人工抽查：

- `summary_scopes` 中 `today_through_limit_all` 与报告核心表一致；
- `rate_limit_episodes.first_seen_local` 与日志证据一致；
- `usage_events` 行数等于唯一 generation 数；
- 报表没有 prompt/正文/工具内容。

## 后续应补测试

- 跨月、跨 ISO 周和闰年日期；
- 缺失/中断 generation 的 null metrics；
- 多个 rate-limit episode；
- source DB WAL snapshot fallback；
- schema additive migration；
- WebUI `/api/dashboard` 关键字段与前端渲染 smoke test。

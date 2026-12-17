# 用法

## 1 作为 MCP 服务

Hermes 按 `skill.json` 拉起：

```powershell
$env:PYTHONPATH = "skills\repo-lint-mcp\src"
python -m lint_mcp.server
```

stdin/stdout 上是换行分隔的 JSON-RPC 2.0。启动握手顺序：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`。

`tools/call` 的业务失败**不**走 JSON-RPC error：`error_code` 非空时 `isError=true`，报告仍完整返回，调用方能读到具体命中规则。

## 2 作为命令行（门禁 / CI）

```powershell
$env:PYTHONPATH = "skills\repo-lint-mcp\src"

# 跑一次
python -m lint_mcp.cli lint --target _build\boards\acc\lesson-01 --trace trace-20261217-101500-a1b2c3

# 只跑 L2 段
python -m lint_mcp.cli lint --target .\board.json --level L2 --trace ...

# 看规则目录
python -m lint_mcp.cli rules
```

退出码：`0` 通过（无阻断级）；`1` 阻断或引擎错误。warning 不影响退出码，但一定出现在报告里。

## 3 与 Hermes 的约定（BC-DEC-ORC-003）

1. `ok=false` → **不得**进 L3/L4；重试上限 1 次，仍失败转 `blocked_review`，不静默放行。
2. trace 里记 `lint_report_ref`（报告文件路径），否则"停在哪一步"无法回溯。
3. 缺 `trace_id` 一律 `E_INPUT` 拒绝，lint 不替调用方造 trace。

## 4 常见误用

| 误用 | 后果 | 正确做法 |
| --- | --- | --- |
| 把 lint 放在渲染之后 | 用渲染算力换一个 200 ms 就能报出的结构错误 | L0→L2 全绿再进 L3/L4 |
| 用 `--level L3` 只看版式 | 阻断级问题被过滤掉 | 默认 `all` |
| 见 warning 就改规则降级 | 门禁失效 | warning 不阻断，按需修文案，不改严重级 |
| V4 另写一套规则 | 两条流水线结论不一致 | 调同一份 `rules.py` |

# repo-lint-mcp

L2 质量门禁，**全链路唯一阻断点**。对 `board.json`、卡片集与配置执行 L0xx–L3xx 校验，`ok=false` 时上层不得进入 L3（配音）/ L4（渲染）。

> 决策依据：[BC-DEC-ORC-003](../../docs/decisions/BC-DEC-ORC-003-l2l5l7-ownership.md)（为什么只补 L2 这一个包）、[BC-DEC-KML-002](../../docs/decisions/BC-DEC-KML-002-board-json-single-artifact.md)（为什么出现 `bom*.json` 直接判失败）。

## 工具

| 工具 | 作用 |
| --- | --- |
| `lint_run(target, trace_id, rule_level="all")` | 返回 `{ok, findings[], stats, rules_version}` |
| `lint_rules_list()` | 返回规则目录，供 Hermes 判断能力边界 |

## 规则分布

| 段位 | 管什么 | 规则 |
| --- | --- | --- |
| L0xx 结构层 | 文件能否被读懂 | L001 必填字段、L002 版本、L010 空帧、L011 帧序、L012 帧标识 |
| L1xx 引用层 | 引用的东西在不在 | L101 资源、L102 考点、L103 科目 |
| L2xx 数值层 | 数字能否溯源 | L201 裸数字、L202 calc 缺字段、L203 推导与结论不自洽、L210 第二板书文件 |
| L3xx 版式层 | 能读但不该这样 | L301 空文本、L302 标题过长、L310 单帧过载（均为 warning，不阻断） |

规则表唯一来源是 [`src/lint_mcp/rules.py`](src/lint_mcp/rules.py)；V4 `check_all.py` 必须调同一份，不得另写一套。

## 跑门禁

```powershell
pwsh -File skills\repo-lint-mcp\tasks.ps1 gate
```

四个目标：`build`（编译 + name/目录名一致）、`test`（14 项单元与契约测试）、`snapshot`（记录规则行为基线）、`gate`（build + test + 1 正例 + 4 负例 + 快照一致）。

## 目录

```
repo-lint-mcp/
├── skill.json          # 契约（工具签名唯一事实来源，tools/list 直接读它）
├── src/lint_mcp/       # engine（校验）/ rules（规则表）/ server（MCP stdio）/ cli（门禁入口）
├── tests/              # 14 项测试 + 5 个用例目录（1 正 4 负）
├── docs/               # 用法 + 板书最小契约
├── snapshot/gate.json  # 规则行为快照（版本 + 每用例 ok/命中编号 + digest）
├── tasks.ps1
└── LICENSE
```

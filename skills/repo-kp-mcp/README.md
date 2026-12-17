# repo-kp-mcp

考点本体（KPO）的读写入口：章节树、单考点、覆盖核算，外加 **KP-01–KP-08 入库校验**。

数据在 `BoardCraft.Agent/data/kpo/<subject>/`（`index.json` + `kp-*.json`），只由本仓写；V4 与二期 L6 只读（[BC-DEC-KML-003](../../docs/decisions/BC-DEC-KML-003-kml-data-ownership-readonly.md)）。

## 工具

| 工具 | 作用 | 典型调用方 |
| --- | --- | --- |
| `kp_get_tree(subject, include_status=false)` | 章节树 + 每节点状态 | L1 决定讲哪些考点、按什么顺序 |
| `kp_get(kp_id)` | 单节点全字段 | L1 取 `def` / `formulas` / `source_refs` |
| `kp_coverage(kp_ids, board_json=null)` | 覆盖率、缺失考点、板书覆盖与 calc 比例 | KML-G3 覆盖门禁 |
| `kp_validate(subject)` | KP-01–KP-08 校验，成环时报具体路径 | 入库前、CI |

## 数据根怎么找（BC-DEC-KML-003）

1. 环境变量 `BOARDCRAFT_DATA_ROOT`
2. 默认 `<本仓根>/data`
3. 都不成立 → `E_KPO_ROOT_NOT_FOUND`（硬失败，不回退仓内副本）

## 校验编号（全表见 `docs/kp-contract.md` §2）

结构层 `S000–S009`（必填 / 未定义字段 / 长度 / 枚举）+ 知识层 `KP-01–KP-08`：

| 编号 | 规则 | 级别 |
| --- | --- | --- |
| KP-01 (+a/b/c) | `prereq` 存在、同科、**无环（报出具体环路径）** | error |
| KP-02 (+b/c) | `calculation` 必须有公式；`formula_id` 格式合法且已登记 | error |
| KP-03 (+a/b/c/d) | `reviewed` 需已核来源 + `reviewer`；`frozen` 需 `golden_set_id` | error |
| KP-04 | 章内序号连续 | **warning** |
| KP-06 (+b) | `kp_id` 科目段 = `subject`；文件名 = `<kp_id>.json` | error |
| KP-07 (a–f) | 索引 ↔ 节点双向一致；`edges` ↔ `prereq` 严格互推 | error |
| KP-08 | `common_errors[].weight` 无统计须 `null`，`0` 视为疑似造数 | **warning** |

只有 `error` 会让 `kp_validate` 返回 `ok=false`。

## 跑门禁（KML-G1）

```powershell
pwsh -File skills\repo-kp-mcp\tasks.ps1 gate
```

gate 做七件事：编译 + name/目录名一致 → 23 项测试 → **真实库 0 error** → 正例 3 考点 → 三个工具各跑一次 → 三个负例（成环 / 公式未登记 / 来源为空）→ 环路径断言 + 快照 digest 一致。

## 目录

```
repo-kp-mcp/
├── skill.json              # 四工具契约（tools/list 直接读它）
├── src/kp_mcp/             # paths（数据根）/ store / validate / tools / server / cli
├── tests/                  # 23 项测试 + fixtures（4 个数据根）+ make_fixtures.py
├── docs/kp-contract.md     # 与 schema、调用方的字段口径
├── snapshot/gate.json      # 规则行为快照
├── tasks.ps1
└── LICENSE
```

fixture 是"数据根"形态（`<fixture>/kpo/acc/...`），可重生成：

```powershell
python skills\repo-kp-mcp\tests\make_fixtures.py
```

## 与过渡脚本的关系

`skills/_schema/verify_kpo.py` 是 T801 之前的过渡校验器。本包已覆盖同一组规则（并补 `S00x` 结构层），**过渡脚本降级为历史产物**：新代码只走 `repo-kp-mcp`，避免两套校验分叉。

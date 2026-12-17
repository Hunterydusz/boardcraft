# kp-contract · 考点本体的字段口径

本文件是 `repo-kp-mcp` 与**上游写方**（KML 数据维护）、**下游读方**（L1 板书编排、`repo-calc-mcp`、`repo-eval-mcp`）之间的最小契约。

Schema 权威在 `skills/_schema/kp_node.schema.json`（17 属性 / 15 必填 / `additionalProperties=false`），规则依据 `docs/KNOWLEDGE_MODEL_LAYER.md` §4.2–§4.3。本文件只讲"调用方要对齐什么"，不复制 schema 全文。

## 1. 一个考点的最低可信形态

```json
{
  "schema_version": "1.0.0",
  "kp_id": "kp-acc-01-02",
  "subject": "acc",
  "title": "会计信息质量要求",
  "level": 2,
  "prereq": ["kp-acc-01-01"],
  "types": ["single_choice", "judgment"],
  "def": "【待校】……",
  "formulas": [],
  "common_errors": [],
  "source_refs": [
    { "doc": "CPA《会计》教材·第一章", "clause": "第一节", "edition": "待核", "verified": false }
  ],
  "render_hints": { "layout": "table", "needs_animation": false },
  "golden_set_id": null,
  "status": "draft",
  "rev": 1
}
```

- `rev` 只增不减；每次改动加 1，评审记录留在 `notes`。
- `golden_set_id` / `reviewer` 可为 `null`，但字段**必须在**（15 必填里包含 `golden_set_id`）。
- `draft` 的 `def` 必须以 `【待校】` 开头——否则报 `DOC-01`，防止把草稿表述当已核结论外发。

## 2. 校验编号全表（本包实现口径）

结构层 `S00x` 与知识层 `KP-0x` 分开，是为了把"写错结构"和"违反知识规则"区分开：前者改字段，后者改内容。

| 编号 | 触发条件 | 级别 |
| --- | --- | --- |
| `S000` | `kp_id` 不匹配 `^kp-(acc\|aud\|fm\|eco\|tax\|str)-\d{2}-\d{2}$` | error |
| `S001` | 缺 15 个必填字段之一（命中即 return，不再报后续） | error |
| `S002` | 出现 `ALLOWED` 之外的字段 | error |
| `S003` | `schema_version != 1.0.0` | error |
| `S004` | `title` 非字符串或长度不在 2–60 | error |
| `S004b` | `def` 短于 10 字 | error |
| `S005` | `level` 不在 1–4 | error |
| `S006` / `S006b` | `types` 为空 / 含未定义题型 | error |
| `S007` | `common_errors[]` 字段集不是 `{code,desc,weight}` | error |
| `S008` | `golden_set_id` 不符合 `gs-<sub>-<ch>-<seq>-v<n>` | error |
| `S009` | `render_hints.layout` 不在 `one_axis_six_col/table/formula_block/flow/none` | error |
| `KP-01` | 前置依赖成环；**message 内含完整环路径**（如 `a → b → a`） | error |
| `KP-01a` | `edges` 引用不存在的考点 | error |
| `KP-01b` | `prereq` 或 `edges` 跨科 | error |
| `KP-01c` | `prereq` 的 `kp_id` 格式非法 | error |
| `KP-02` | 声明 `calculation` 却 `formulas` 为空 | error |
| `KP-02b` | `formula_id` 不匹配 `^[a-z]{2,3}-[a-z0-9]+(-[a-z0-9]+)*$` | error |
| `KP-02c` | `formula_id` 未在 `<data_root>/formulas/registry.json` 登记 | error |
| `KP-03` | `reviewed`/`frozen` 但 `source_refs` 为空 | error |
| `KP-03a` | `status` 不在 `draft/reviewed/frozen` | error |
| `KP-03b` | `frozen` 但无 `golden_set_id` | error |
| `KP-03c` | `reviewed`/`frozen` 但无 `reviewer` | error |
| `KP-03d` | 任一 `source_refs[].verified` 非 true（reviewed 起） | error |
| `KP-04` | 章节内序号不连续 | **warning** |
| `KP-06` | `subject` 与 `kp_id` 科目段不一致 | error |
| `KP-06b` | 文件名不等于 `<kp_id>.json` | error |
| `KP-07a–e` | 索引内 `kp_id` 非法 / 跨科 / 引用不存在 / 重复登记 / 节点未登记 | error |
| `KP-07f` | `edges` 与全库 `prereq` 集合**不完全相等** | error |
| `KP-08` | `common_errors[].weight == 0`（无统计须 `null`） | **warning** |
| `DOC-01` | `draft` 的 `def` 未以 `【待校】` 开头 | error |

只有 `severity="error"` 会让 `kp_validate` 返回 `ok=false`。`KP-04` / `KP-08` 与 KML §4.3 一致，只告警。

## 3. `edges` 的方向

`edges` 是 `prereq` 的**反向索引**，方向固定：

```json
{ "from": "kp-acc-01-01", "to": "kp-acc-01-02" }
```

含义是"01-01 是 01-02 的前置"，即 `kp-acc-01-02.json` 的 `prereq` 含 `kp-acc-01-01`。两边必须严格互推（`KP-07f`），不许只改一边。

## 4. 覆盖核算的语义（`kp_coverage`）

| 字段 | 含义 |
| --- | --- |
| `coverage` | `已存在考点数 / 请求考点数`；缺任何一个都可能低于 1.0 |
| `missing` | 请求了但库里没有的 `kp_id`（→ `E_NOTFOUND`） |
| `by_status` | `{"draft": n, "reviewed": m, ...}`，给发布门禁判断"这门课能不能进冻结期" |
| `board.numbers` | 板书里带数值的元素个数 |
| `board.numbers_with_calc` | 其中带 `calc` 内嵌块、可复算的个数 |
| `board.calc_ratio` | 上一行 / `numbers`；由 `repo-*` 门禁决定阈值（KML-G2） |
| `board.not_covered_by_board` | 请求了但板书没讲到的考点 → `E_COVERAGE_GAP` |

`calc_ratio` 本工具只**报数**，不判定通过与否——阈值属于门禁策略，避免工具与策略耦合。板书形状见 BC-DEC-KML-002（`board.json` 单一文件，`calc` 为可选内嵌块）。

## 5. 数据根与只读约定

- 解析顺序：`BOARDCRAFT_DATA_ROOT` → `<仓根>/data` → `E_KPO_ROOT_NOT_FOUND`。
- 本包**只读**：没有写节点、改状态的工具。`draft → reviewed → frozen` 的推进由 `promote_kp` 流程 + 人工评审完成，MCP 层不给写口，避免 Agent 自己给自己发合格证。
- 消费方（V4 生产线、二期 L6）按 BC-DEC-KML-003 只读挂载，不得回写。

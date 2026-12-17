# lint 侧最小板书契约（board.json 1.0.0）

本文件只描述 **lint 会检查的字段**，不是完整板书规范。完整 schema 由 `repo-gen-mcp`（T806）持有；两侧冲突时以 T806 契约 + `docs/KNOWLEDGE_MODEL_LAYER.md` §6.4 为准，并回改本文件。

## 顶层

| 字段 | 类型 | 必填 | lint 规则 |
| --- | --- | --- | --- |
| `schema_version` | string | 是 | 只支持 `1.0.0`，否则 L002 |
| `board_id` | string | 是 | L001 |
| `subject` | string | 是 | 六科短码 `acc/aud/fm/eco/tax/str`，否则 L103 |
| `kp_ids` | string[] | 是 | 非空且匹配 `^kp-(acc|aud|fm|eco|tax|str)-\d{2}-\d{2}$`，否则 L102 |
| `frames` | object[] | 是 | 非空（L010），`order` 从 1 连续（L011） |
| `assets` | (string\|object)[] | 否 | 相对路径必须存在（L101） |
| `lesson` | object | 否 | 本期不校验 |

## frame

| 字段 | 类型 | 必填 | 规则 |
| --- | --- | --- | --- |
| `frame_id` | string | 是 | L012 |
| `order` | int | 是 | L011 |
| `title` | string | 是 | 缺失 L012；> 60 字 L302（warning） |
| `elements` | object[] | 否 | > 12 个 L310（warning） |

## element

| 字段 | 类型 | 说明 | 规则 |
| --- | --- | --- | --- |
| `kind` | string | `text` / `formula` / `table` / `image` | 本期不校验 |
| `text` | string | 展示文本 | 空串 L301（warning） |
| `value` | number | 数值结果 | 出现即必须有 `calc`，否则 L201 |
| `calc` | object | 数值的出处 | 见下 |

## calc 块（BC-KML-001 §6.3）

```json
{
  "formula_id": "acc-inventory-nrv",
  "trace_id": "trace-20261217-101500-a1b2c3",
  "step_index": 2,
  "steps": [ { "expr": "120000 - 112000", "result": 8000 } ]
}
```

| 检查 | 规则 |
| --- | --- |
| `formula_id` 与 `trace_id` 都非空 | L202 |
| `steps` 非空时，末步 `result` 必须等于元素 `value` | L203 |
| 无 `steps` 但有 `calc.value` 时，它必须等于元素 `value` | L203 |

数值比较容差 `1e-9`，舍入只发生在 `calc` 内，lint 不做二次舍入。

## 单一板书文件（BC-DEC-KML-002）

`target` 是目录时，若同目录存在 `bom*.json`，直接 L210 失败——板书只有 `board.json` 一份。

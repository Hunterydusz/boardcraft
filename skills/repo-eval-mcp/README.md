# repo-eval-mcp

考点级评测（T803）。对一份 `board.json` 出四分，并按 BC-KML-001 §7.2 的阈值判是否放行。

| 工具 | 作用 | 失败码 |
| --- | --- | --- |
| `eval_run(kp_id, artifact)` | 出四分 + `failed_items` + `blocked` | `E_EVAL_MISSING` / `E_INPUT` |
| `eval_validate(subject?)` | 题集结构校验（GS-01…GS-12）+ 覆盖进度 + 训练集互斥 | `E_KPO_ROOT_NOT_FOUND` |
| `eval_list(subject?)` | 列已有题集与 digest，供上游判断能力边界 | — |

## 两个刻意的设计取舍

**1. 评测器不算数。** `calc_accuracy` 的做法是「拿题集里写好的标准值，比对 artifact 的 `calc` 块」，不自己再算一遍。评测器一旦自己算，就会和 T804 的 calc 引擎形成两套口径，出错时说不清谁对；标准值经人工复核，比对它就够了。

**2. 表述分用规则打分。** 不用模型评分——用模型评估模型是自我循环，基座一升级分数跟着漂，无法区分「板书变好」还是「评委变松」。规则集来自题集的 `style_rules`（`must_terms` / `must_not` / `units`），任何人可重算。

## 四分口径

| 指标 | 计算方式 | 阈值 |
| --- | --- | --- |
| `coverage` | artifact 声明的 `kp_ids` ∩ （本考点 ∪ `requires_kp_ids`）占比 | 1.0 |
| `calc_accuracy` | 题集中带 `expects.calc` 的题，其 `formula_id` 在 artifact `calc` 块中命中标准值的比例；无此类题时为 `null`（不适用，不判阻塞） | 1.0 |
| `style_score` | `must_terms` 命中 + `must_not` 未触 + 单位合规，除以规则总项数 | ≥ 0.90 |
| `cross_kp_pass` | `kp_ids` 长度 ≥2 的题，其涉及考点全部被 artifact 声明的比例；无此类题时为 `null` | ≥ 0.75 |

`failed_items` 每条都带 `item_id` 与 `reason ∈ {calc, coverage, style}`，下游 `train_enqueue` 靠它挑样本——没有标签的失败等于没结论。

## artifact 的最小要求

评测只读不写，但对 `board.json` 有两条读取要求（不新增文件、不改板书契约）：

1. 必须声明自己讲哪些考点：顶层 `kp_ids`，或 `meta.kp_ids` / `meta.kp_id`。一个都不声明 → 覆盖率 0，这是「板书没说清自己讲什么」，评测器不猜。
2. 数字必须带 `calc` 块（BC-KML-001 §6.3）：`{"value": 50000, "calc": {"formula_id": "acc-deferred-tax"}}`。

## 题集存放与隔离

`data/goldenset/gs-<subject>-<ch>-<seq>-v<n>.json`，一个考点一个文件，文件名必须等于 `gs_id.json`。
与训练集 `data/train/` 物理分目录；`eval_validate` 会查两条：训练清单里有没有 `uri` 落进题集目录、有没有 `digest` 与题集相同，命中即 `E_DATA_LEAK`（BC-KML-001 §9.1）。

## 命令

```powershell
pwsh skills/repo-eval-mcp/tasks.ps1 gate      # build + test + fixtures + 真实库校验 + 正负例
python -m eval_mcp.cli list --subject acc     # 看有哪些题集
python -m eval_mcp.cli run --kp-id kp-acc-19-02 --board path/to/board.json
```

`PYTHONPATH` 需指向 `src`（`tasks.ps1` 已设）。

## 当前进度

题集覆盖 **20 / 20**（会计科 20 个考点各 1 套、每套 8 题，共 160 题）；15 个计算型考点均含 ≥2 道计算题，
5 个概念型考点不硬凑。`tasks.ps1 gate` 校验「已存在的题集是否合规」，不判「是否已铺满」；
满覆盖与回归由 T805 的 KML-G3 / KML-G4 兜。

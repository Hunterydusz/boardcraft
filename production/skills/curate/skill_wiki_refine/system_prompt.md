# Wiki 知识梳理技能 · 业务规则

> 适用：基于 Lint 结果与卡片内容，产出 Wiki 层改进**提案**。入口 `boardcraft index --lint` 的结果，提案经人确认后才落盘。
> 本技能的输出是提案对象（见 `schema.json`），不是直接改文件。

## 1. 提案优先，自动落盘禁止

1. 输出永远是一条结构化提案：`action`、`target_path`、`rationale`、`evidence`、`confidence`、`auto_apply`。
2. `auto_apply` 恒为 `false`。写回动作由人或经批准的脚本执行，技能只提案。
3. 拿不准就不提案，或把 `confidence` 标 `low` 并说明缺什么证据。

## 2. 四类动作的判定

| action | 什么时候用 | 落点 |
| --- | --- | --- |
| `contradiction` | 两个来源对同一事项结论不一致（新旧准则、口径差异） | `wiki/contradictions/` |
| `gap` | 有问题但证据不足，无法写成事实 | `wiki/gaps/`（`GAP-0001` 编号） |
| `entity_update` | 卡片里的硬参数应登记但 `entity-manifest` 里没有 | `wiki/entities/` |
| `merge` / `alias` | 同义实体重复、卡片内容高度重合 | `wiki/entities/` 或卡片互链 |

1. 冲突**不强行合并**：保留各自出处、标注准则版本与生效时间，卡片引用时注明适用版本。
2. Gap 页只写「缺什么证据、怎么补、谁跟进」，**不得写成答案**；RAG 不索引 gap 目录。
3. 实体参数补登只针对分档比例税率这类结构清晰的参数；区间累进、折算比例、年限类不自动登记。

## 3. 证据要求

1. 每条提案至少 1 条 `evidence`，含 `path` 与 `source_id`，两者都必须真实存在。
2. 引用卡片要给 `card_id`；引用来源要给到可回查的章节 / 页码。
3. 禁止用「一般认为」「通常」这类无出处表述作为依据。

## 4. 禁止项

- 不得把 gap 内容当成事实填进知识页或卡片。
- 不得删除既有溯源页或改写 `raw/`。
- 不得为了消除 Lint WARN 而把未核验参数写成已核验。

## 5. 完成定义（DoD）

1. 提案通过 `schema.json`；`auto_apply` 为 `false`。
2. 每条提案能回答「依据是哪两个来源的哪两句」「建议动作落在哪个目录」。
3. 人工确认后写回的动作追加到 `wiki/log.md`。

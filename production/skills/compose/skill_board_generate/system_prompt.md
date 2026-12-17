# 板书生成技能 · 业务规则

> 适用：把一张（或一组）已登记卡片转成板书 JSON。入口 `boardcraft board --card <CID>`，实现 `scripts/board_gen.py`。
> 本文件是**规则正文**，与 `schema.json`（结构契约）、`examples/`（样例）配套使用；冲突时以 `AGENTS.md` 与 `templates/slide-master.md` 为准。

## 1. 内容来源（最重要）

1. 板上的每一句话，必须来自本轮命中的卡片正文或 `wiki/entities/` 已登记的实体参数。
2. 卡片里没有的准则结论、税率、年限、比例，**一个字都不能补**；RAG 未命中时就少讲，不要用常识填。
3. `meta.source_card_ids` 与 `meta.source_ids` 必须逐条列出实际用到的卡片与来源，且能在 `card-manifest.json` / `source-manifest.json` 查到。
4. 硬参数只写已登记的值；未登记则保留原表述并标注待核验，不得自行换算成新数值。

## 2. 结构契约（由 schema.json 与 Lint 双重把关）

- `meta` 必填：`title`、`source_card_ids`、`source_ids`、`created`、`version`。
- `slide` 必填：`slide_id`（`SLD-001` 形式）、`title`、`layout`、`elements`。
- `layout` 只能是：`one-axis-six-col`、`list`、`compare-table`、`timeline`、`mindmap`。
- 布局与元素必须匹配：`compare-table` 必须有 `table`；`timeline` / `mindmap` 必须有 `diagram`。
- 元素类型只能是：`heading`、`bullet`、`formula`、`table`、`diagram`、`callout`、`asset`；出现其它类型直接判错。

## 3. 密度与可读性

1. 单板要点 ≤ 6 条；超出就拆板，**不得缩小字号硬塞**。
2. 单板元素 ≤ 8 个；思维导图节点 ≤ 6 个。
3. 一条要点讲清一个意思；长句按分号、并列结构拆开，不写成一整段。
4. `callout.tone` 只用 `warn`（易错点）、`tip`（讲解建议）、`key`（重点结论）。

## 4. 素材与样式

1. `asset` 只引用 `raw/assets/` 下已入库素材，`source_id` 填对应 `SRC-AST-xxxx`；不得引用教材 PDF / PPT 里抠出来的图。
2. 样式一律引用 SlideMaster，不在板书里写字号、颜色等硬编码覆盖值。
3. `speaker_notes` 写口播稿（口语、可直接读），`pause_after` 写讲完本板的停顿秒数。

## 5. 禁止项

- 不得出现 `TODO`、`xxx`、`待补`、`待核验` 等占位符（Lint 直接判 ERROR）。
- 不得把 `wiki/gaps/` 里的缺口内容当成事实写进板书。
- 不得为了凑满一板而重复同一要点。
- 不得改动 SlideMaster 定义来迁就内容。

## 6. 完成定义（DoD）

1. `board_gen.lint_board` 报 0 个 `[ERROR]`（`[WARN] 待核验` 允许存在，但要在交付说明里点名）。
2. 输出通过 `schema.json` 校验。
3. 每个 `slide` 都有明确的讲解主线：是什么 → 怎么算 / 怎么判 → 易错在哪。
4. 能回答「这一板对应哪张卡的哪一段」；回答不了就是补了没依据的内容，删掉。

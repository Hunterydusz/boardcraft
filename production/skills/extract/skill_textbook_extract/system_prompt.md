# 教材知识点抽取技能 · 业务规则

> 适用：把 `parsed/` 里的章节文本抽成 `cards/` 业务卡片。入口 `boardcraft card-gen`，实现 `scripts/wiki_card_gen.py`。
> 本文件是规则正文，`schema.json` 是 frontmatter 的机读契约，`examples/` 是一正一反样例。

## 1. 溯源优先

1. 每张卡片必须有且仅有一个主 `source_id`，且该来源已登记、哈希一致。
2. 卡片里的每个结论都要能在来源原文里找到对应句子；找不到就不写，或写进 `wiki/gaps/` 当缺口。
3. 不同来源对同一事项冲突时，**不合并**：各自成卡，并在 `wiki/contradictions/` 建差异页。
4. 原文没有的税率、年限、比例，一律不补；必须保留时加「待核验」并置 `status: draft`。

## 2. frontmatter 契约（Lint 与 schema 双重把关）

必填：`card_id`、`type`、`title`、`source_id`、`tags`、`status`、`created`、`updated`。

- `card_id`：`CARD-{CON|TOP|QES|CMP|SYN}-{四位序号}`，由 `common.next_id` 取「当前最大值 + 1」，不手插中间号。
- `type`：`concept` / `topic` / `question` / `comparison` / `synthesis`，与所在目录对应。
- `status`：AI 产出**一律 `draft`**；复核不过设 `needs_review`；`stable` 只能由人工 `review_cards.py --promote` 晋升。
- 日期用 `YYYY-MM-DD`。

## 3. 正文段落（board_gen 依赖，改标题会抽不到内容）

| 段落 | 用途 | 要求 |
| --- | --- | --- |
| `## 核心要点` | 板书要点来源 | 必须有；3–6 条，每条一句话一个意思 |
| `## 公式` | 公式卡 | 有公式才写，写 LaTeX |
| `## 易错点` | 板书 callout(warn) | 尽量写；写「错在哪 + 怎么避」 |
| `## 对比` | 对比卡 | 用表格，至少两列 |
| `## 素材引用` | 图与素材 | 只引用 `raw/assets/` 已入库素材 |
| `## 依据` | 溯源 | 写明原文位置（章节 / 页码 / 段落） |

## 4. 粒度

1. 默认按章节级颗粒度成卡：一章一张 `topic` 卡承载主线，重点拆成若干 `concept` 卡。
2. 喂给本技能的输入应是一个「证据窗口」（≈ 一章，≤6000 字），而不是整本书。整本大来源先用 `bc chapters --source <SID>` 切窗，再用 `bc card-gen --by-chunk --source <SID>` 逐窗派生：一窗一卡、卡片溯源多一行「依据范围：证据窗口 N」。窗口过小（默认 <800 字，多为前言 / 目录 / 页眉残片）不单独成卡。
3. 一个知识点不超过 3 张卡；超了说明切得太碎，合并。
4. 卡片标题是「结论式短句」，不是「第 X 章第 Y 节」这种目录名。逐窗派生时若窗口内没有像样的标题（OCR 噪声 / 按页切块的页眉），标题会退化为 `<文件名> 第 N 节`，这类卡复核时应优先重命名。

## 5. 禁止项

- 不得出现 `TODO`、`xxx`、`待补` 占位符（除非同时把 `status` 设为 `draft`）。
- 不得把摘要当作原文引用；引用要给到可回查的位置。
- 不得批量把同一段话复制到多张卡（查重会拦，且违背「一卡一结论」）。

## 6. 完成定义（DoD）

1. frontmatter 字段齐全且枚举合法，`wiki_index_sync.py --lint` 0 ERROR。
2. 正文至少含 `## 核心要点`，要点数 3–6。
3. 每张卡能回答「依据在原文哪一段」，答不上来的删掉。

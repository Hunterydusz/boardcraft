# SlideMaster 元模板 —— 板书 JSON 结构契约

> 下游 AI 生成的板书 JSON 必须符合本契约；字段缺失或类型错误会在 Lint / 渲染阶段被拦下。
> 一个板书 JSON 对应一节课件的若干画板（slide），由 Manim 渲染成视频。

## 1. 顶层结构

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `meta` | object | 是 | 课件元信息：`title`、`source_card_ids`、`source_ids`、`created`、`version` |
| `slides` | array | 是 | 画板列表，按播放顺序排列 |
| `theme` | object | 否 | 明暗模式、字体、配色；缺省走全局默认 |

`theme` 支持 `mode: light|dark`、`font` 和 `palette: default`。当前默认使用浅色主题和微软雅黑；渲染器会从 `theme` 读取这些值。

### 主题与视觉层级

渲染器统一使用以下字号层级（Manim `font_size`，不是 JSON 字段）：

| 层级 | 基准字号 | 用途 |
| --- | ---: | --- |
| 一级标题 | 36 | 画板标题 |
| 子标题 | 27 | 正文分组标题 |
| 正文 | 24 | 列表内容 |
| 提示 / 重点 | 19 | 易错点、公式与强调信息 |
| 表格 / 流程节点 | 16–17 | 紧凑结构信息 |
| 页码 / 图注 | 16 | 辅助信息 |

字号是基准值；内容超出安全区域时仍可能整体缩放。应优先删减或拆分内容，不要依赖缩小字号容纳长文。

## 2. slide 结构

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `slide_id` | string | 是 | `SLD-001` 顺序编号 |
| `title` | string | 是 | 画板标题（板书主干） |
| `layout` | string | 是 | 布局：`one-axis-six-col` / `list` / `compare-table` / `timeline` / `mindmap` |
| `elements` | array | 是 | 画板元素列表 |
| `speaker_notes` | string | 否 | 讲解口播稿，供 TTS 使用 |
| `pause_after` | number | 否 | 讲完本板停顿秒数，对应 `[Pause:Ns]` |

## 3. element 元素类型

| `type` | 用途 | 关键字段 |
| --- | --- | --- |
| `heading` | 标题 / 副标题 | `text`、`level` |
| `bullet` | 要点列表项 | `text`、`level`、`highlight` |
| `formula` | 公式块 | `latex`、`label` |
| `table` | 对比 / 步骤表 | `columns`、`rows` |
| `diagram` | 流程图 / 思维导图 | `nodes`、`edges` |
| `callout` | 易错提示 / 强调框 | `text`、`tone: warn|tip|key` |
| `asset` | 引用 raw/assets 素材 | `asset_path`、`caption`、`source_id`（可选，素材溯源来源） |

## 4. 约束（Lint 校验项）

1. `meta.source_card_ids` 必须能在 `card-manifest.json` 登记到；每条硬参数回指 `wiki/entities`。
2. 文字内容只能来自命中的卡片 / 实体；不得引入未登记的新准则结论。
3. `layout` 与 `elements` 类型必须匹配；表格类布局至少 2 列。
4. 单板要点数量建议 ≤ 6；溢出时拆板，不得压缩字号硬塞。
5. 引用素材路径必须位于 `raw/assets/` 之下。

## 5. 示例

见 [`board-json.example.json`](./board-json.example.json)。

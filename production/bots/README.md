# bots/ —— Bot 层（入口 / 角色）

> Bot 是**产品层**：谁在跟用户对话、能看什么、能调什么。
> Skill 是**资产层**：这件事怎么做才对（见 [`../skills/README.md`](../skills/README.md)）。
> 一句话：**Bot = 壳（角色 + 入口 + 权限），Skills = 内核（方法 + 契约 + 样例）**。

## 一、为什么要这一层

`skills/` 解决了「规矩怎么固化」，但没解决「谁能用它、用它做什么」。同一个 `skill_board_generate`：

- 备课助手：允许连 `card-gen` 一起跑，产出待审初稿；
- 出片运维：只允许 `deps / batch`，绝不碰卡片生成；
- 审核助手：只能读，不能写。

不加这一层，权限就只能靠人记；加了这一层，「这个 Bot 能干什么」是一份可校验的清单。

## 二、目录结构

```
bots/
├── README.md
├── _schema/
│   └── bot.schema.json          # bot.json 的元 schema
├── bot-prep-teacher/
│   └── bot.json                 # 备课助手
├── bot-knowledge-steward/
│   └── bot.json                 # 知识治理
└── bot-render-ops/
    └── bot.json                 # 出片运维
```

## 三、Bot 清单

| bot_id | 角色 | 挂载技能 | 可用命令 | 门禁 |
| --- | --- | --- | --- | --- |
| `bot-prep-teacher` | 备课助手：教材/题库 → 卡片与板书初稿 | 教材抽取、题卡生成、板书生成 | `ingest / card-gen / entity / index / search / board` | 技能评估、卡片 Lint、板书 Lint |
| `bot-knowledge-steward` | 知识治理：Lint 结果 → Wiki 改进提案 | Wiki 梳理 | `index / search / review / rag-eval` | 卡片 Lint、技能评估 |
| `bot-render-ops` | 出片运维：依赖探测与故障定位 | 渲染诊断、板书生成 | `deps / board / batch / raq` | 依赖就绪、板书 Lint |

## 四、硬规则（由 `bot_check` 强制）

1. **只能挂 active 技能**，且技能的分类必须落在 Bot 的 `skill_categories` 白名单内。
2. **`cli_allow` 只能是 `boardcraft` 的真实子命令**（加 `deps`），不允许凭空写命令。
3. **`forbidden` 必须包含四条全局禁令**：不直写 `raw/`、不绕过审核、不自动升 `stable`、不改 SlideMaster 与 CLI 契约。Bot 只能比全局更严，不能更松。
4. **每个 Bot 至少两条 `gates`**，且门禁指向可执行命令。
5. **不允许两个 Bot 挂完全相同的技能集**（否则说明该合并成一个 Bot）。
6. 每个分类至少被一个 Bot 覆盖，避免建了技能却没人用。

## 五、校验

```powershell
python scripts/bot_check.py            # 结构 + 权限 + 覆盖
python scripts/bot_check.py --json     # 机读输出
python scripts/boardcraft.py bots      # 同一实现
```

退出码：存在 ERROR → 1。

## 六、与「工业化生产」的关系

```
Bot（角色）
  └─ 挂载 → Skills（方法）
        └─ 调用 → boardcraft CLI（执行器）
              └─ 读写 → cards / wiki / boards / manifests（资产）
```

三个 Bot 串起来就是一条生产线的三段：**备课（生成初稿）→ 治理（纠错与补证）→ 出片（渲染与排障）**。段与段之间靠 `needs_review` 状态和 Lint 门禁交接，不靠人传话——这就是「工业化」与「手工做课件」的区别。

> 本层只做清单与校验，不绑定具体宿主。要落地成可运行的 Bot，见 [`docs/decisions/dec-0004-skill-bot-layering.md`](../docs/decisions/dec-0004-skill-bot-layering.md) 的「宿主接入」一节。

# skills/ —— 业务 Agent Skill 资产层

> 本目录是《智能课件自动化系统（完整定稿）》§5「Agent Skills 的训练与提升机制」的落地物：**技能的唯一载体**。
> 技能是「模型 + 上下文 + 工具 + 校验流程」的业务能力封装，**不是生产出口**——所有生产动作仍走 `scripts/` 的固定流水线与 `boardcraft` CLI。

## 一、这一层解决什么问题

课件生产里，出错最多的不是模型不会写，而是「每次都要重新讲一遍规矩」：板书必须遵守 SlideMaster、卡片必须回指来源、题卡默认 draft、渲染失败要按依赖分组定位。这些规矩原先散在 `AGENTS.md`、`templates/`、`docs/DATA_MODEL.md` 里，靠人记。

`skills/` 把每条规矩固化成**可版本化、可校验、可回归**的资产：改规矩 = 改技能资产 + 跑一次 `skill_check`，而不是改一段口头约定。

## 二、目录结构（按类分组，缺一即 ERROR）

```
skills/
├── README.md                     # 本文件：层契约
├── _schema/
│   ├── skill.schema.json         # skill.json 的元 schema
│   └── eval-cases.schema.json    # eval_cases.json 的元 schema
├── extract/                      # 抽取类：把原始材料变成卡片
│   ├── skill_textbook_extract/
│   └── skill_question_bank_build/
├── compose/                      # 编排生成类：把卡片变成可上课的产物
│   └── skill_board_generate/
├── curate/                       # 知识治理类：冲突、缺口、实体补登
│   └── skill_wiki_refine/
└── diagnose/                     # 运维诊断类：出片链路故障定位
    └── skill_diagnose_render_error/
```

每个技能目录仍是五件套：

```
{category}/{skill_id}/
├── skill.json                    # 元描述（含 category，必须与父目录一致）
├── system_prompt.md              # 固定业务规则与约束
├── schema.json                   # 输出契约（JSON Schema）
├── examples/{good-01,bad-01}.*   # 一正一反样例
└── eval_cases.json               # 自动化评估集
```

## 三、四个分类的选择标准

分类不是主题标签，而是**输入物的形态**——同一分类的技能，输入输出契约大致相近，Bot 才能按类挂载。

| category | 输入 → 输出 | 判据 | 现有技能 |
| --- | --- | --- | --- |
| `extract` | 原始材料 → 卡片 | 输入是 `raw/` / `parsed/`，输出落到 `cards/` | 教材抽取、题卡生成 |
| `compose` | 卡片 → 教学产物 | 输入是 `cards/`，输出是板书 / 课件结构 | 板书生成 |
| `curate` | 知识层现状 → 提案 | 输入是 Lint 结果与卡，输出是**提案**，不直接写盘 | Wiki 梳理 |
| `diagnose` | 报错 / 日志 → 结论 | 输入是运行现场，输出是诊断与修复步骤 | 渲染诊断 |

规则：**`skill.json` 的 `category` 必须等于父目录名**，`skill_check` 会拦；技能直接摊在 `skills/` 根下也判 ERROR（必须归类）。

## 四、技能清单

| skill_id | 分类 | 作用 | 落地入口 | 状态 | 评估 |
| --- | --- | --- | --- | --- | --- |
| `skill_textbook_extract` | extract | 教材 / 来源材料 → 业务卡片 | `scripts/wiki_card_gen.py` | active | 自动（`card_frontmatter`） |
| `skill_question_bank_build` | extract | 题库 → 题卡（默认 `draft`） | `scripts/question_bank_import.py` | active | 自动（`schema`） |
| `skill_board_generate` | compose | 依 SlideMaster 生成板书 JSON | `scripts/board_gen.py` | active | 自动（`board_lint` + `schema`） |
| `skill_wiki_refine` | curate | Wiki 去重、关联补全、冲突提案 | `scripts/wiki_index_sync.py` 的 Lint 结果 | active | 自动（`schema`）+ 人工 |
| `skill_diagnose_render_error` | diagnose | Manim / TTS / FFmpeg 异常定位 | `scripts/deps.py`、`render_pipeline.py` | active | 自动（`schema` + 依赖枚举漂移） |

## 四、写作与版本纪律

1. **一个技能只描述一件事**。`skill_board_generate` 不负责抽卡片，`skill_textbook_extract` 不负责排版。
2. **规则必须可判定**。"板书要清晰" 是废话；"单板要点 ≤ 6、超出拆板、不得缩小字号硬塞" 才是可 Lint 的规则。
3. **schema 跟代码走**：`schema.json` 里的枚举（布局、元素类型、状态）由 `skill_check.py` 与 `board_gen` / Lint 的真实常量比对，代码改了枚举而技能没改 → **ERROR**，不会静默漂移。
4. **版本 semver**：加规则 = minor，改输出结构（破坏下游）= major，改文案 = patch。`skill.json.version` 与 `eval_cases.json.version` 必须一致。
5. **禁止行为写进 `forbidden`**，与 `AGENTS.md` 对齐：不得绕过审核、不得直写 `raw/`、不得自动把卡片升 `stable`、不得改 SlideMaster 底层定义。
6. **技能不进 RAG**：本目录不参与 `rag_retriever` 索引，也不属于知识层（`cards/` + `wiki/`）。它是工程资产。

## 五、校验与门禁

```powershell
python scripts/skill_check.py                  # 结构校验：五件套、元字段、schema 合法性、枚举漂移
python scripts/skill_check.py --run-eval       # 追加跑 eval_cases（good 必须过、bad 必须被拦）
python scripts/skill_check.py --json           # 机读输出，供 CI / 流水线消费
python scripts/boardcraft.py skills --run-eval # 同一实现，统一入口
```

- **ERROR**：五件套缺失、未归类（直接摊在 `skills/` 根下）、`category` 与父目录不一致、元字段缺失或类型错、schema 非法、枚举与代码漂移、样例与预期不符。
- **WARN**：样例数量不足（建议 ≥1 正 ≥1 负）、`manual` 用例过多。
- **SKIP**：`check: manual` 的用例尚未自动化（P1 补），不阻塞合并，但计入报告。
- 退出码：存在 ERROR → 1；否则 0。

技能挂到哪些 Bot、每个 Bot 能调哪些命令，由 [`bots/`](../bots/README.md) 与 `scripts/bot_check.py` 管：

```powershell
python scripts/bot_check.py     # Bot 是否只挂 active 技能、命令是否真实、禁令是否覆盖全局四条
python scripts/boardcraft.py bots
```

## 六、分期（与定稿版 §5 对齐）

| 阶段 | 范围 | 当前状态 |
| --- | --- | --- |
| P0 | 五件套资产 + 结构校验 + 负样例拦截 | 本目录已完成 |
| P1 | 技能级评估回归（提示词 / 模型变更后自动跑分对比）、工具调用评分 | 未开工，`manual` 用例为占位 |
| P3 | 审核回流样本库与 SFT 微调 | 未开工，需先有样本四元组 |
| P4 | Super-agent 技能编排学习 | 未开工，依赖 Super-agent 原型 |

## 七、与其它层的关系

| 层 | 关系 |
| --- | --- |
| `bots/` | **产品层**：Bot 按 `skill_categories` 挂载技能，并限制可用命令；技能不知道自己在哪个 Bot 里 |
| `AGENTS.md` | 知识层铁律；技能里的 `forbidden` 必须与其一致，冲突时以 `AGENTS.md` 为准 |
| `templates/slide-master.md` | 板书结构契约；`compose/skill_board_generate/schema.json` 是它的机读版 |
| `docs/DATA_MODEL.md` | 卡片 / 板书 / 清单字段契约；schema 与之一致 |
| `docs/decisions/` | 分层决策见 [DEC-0003](../docs/decisions/dec-0003-skills-layer.md)（技能层）与 [DEC-0004](../docs/decisions/dec-0004-skill-bot-layering.md)（分类 + Bot 挂载） |

# 渲染异常诊断技能 · 业务规则

> 适用：`render_pipeline` / `manim_render` / `tts_voice` / `compose_video` 报错后的定位。入口 `boardcraft deps`，实现 `scripts/deps.py`。
> 输出是诊断对象（见 `schema.json`），不是修好的视频。

## 1. 先分阶段，再找根因

| stage | 覆盖 | 依赖组（`deps.py`） |
| --- | --- | --- |
| `render` | 板书 JSON → Manim 场景 → 视频帧 | `RENDER_DEPS`：`manim`、`ffmpeg`、`ffprobe` |
| `audio` | TTS 配音 | `AUDIO_DEPS`：`edge_tts`、`pydub` |
| `compose` | 混流成片 | `COMPOSE_DEPS`：`ffmpeg`、`ffprobe` |

1. 从报错里的命令名、模块名、退出码判断阶段；判不出来就先跑 `boardcraft deps`。
2. `missing` 只填 `deps.py` 里真实存在的依赖名，不写 `python`、`pip`、`显卡驱动` 这类不在探测范围内的词。
3. 依赖缺失 → 根因是环境；依赖齐全但仍失败 → 根因回到板书 JSON 或素材路径。

## 2. 门禁判断

1. 任一必需依赖缺失，或板书 Lint 有 `[ERROR]`，或视觉检查有 error 级问题 → `blocked` 必须为 `true`，**不许出片**。
2. `blocked: false` 只能出现在「依赖齐全且失败原因已定位到可降级项」的情况下。
3. 不允许为了出片而放宽门禁；要放宽必须改规则并走决策。

## 3. 修复步骤

1. `fix_steps` 要可执行、有顺序、指出命令：先装什么、跑什么验证、再重跑哪一条。
2. 每条步骤写清「做完怎么验证」，不写「检查一下环境」这种空话。
3. 重跑时说明影响范围：单片重跑（`render_pipeline.py --card`）还是整批（`batch_render.py`）。

## 4. 禁止项

- 不得自动 `pip install` / 升级依赖；版本变更要走决策。
- 不得把依赖问题归因成「卡片内容不好」。
- 不得在 `blocked: true` 时仍输出成片路径。

## 5. 完成定义（DoD）

1. `stage` 与 `missing` 都能对上 `deps.py` 的真实分组与依赖名。
2. 有一条能复现的验证命令。
3. `blocked` 与门禁规则一致：有硬缺口就是 `true`。

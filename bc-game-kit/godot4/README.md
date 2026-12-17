# bc-game-kit / godot4 — 课堂桥接最小验证工程

本目录是 `bc-game-kit` 的**可行性验证工程**，同时也是正式课堂播放器的雏形：视频路径、尺寸、时长、动画、口型帧表与字幕全部由 `lesson.json` 驱动，脚本里没有写死任何课件参数。

它回答七个问题：

1. 课件视频（Ogg Theora）能不能被 Godot 播放，并贴到 3D 黑板 Mesh 上出画面？
2. `lesson.json` 的时间轴能不能驱动角色动画与口型形态键？
3. 字幕能不能按契约时间窗逐句切换，并且与契约文本逐字一致？
4. 旁白与视频能不能保持音画同步，且**不会双声**（视频自带音轨被正确静音）？
5. 播放结束能不能拿到可靠通知，且实际时长与契约里写的时长对得上？
6. 结束后能不能重播（画面与声音都回 0）？
7. **口型能不能由真实中文旁白自动生成**（Rhubarb → 帧表 → 形态键），而不是靠手写？

七项结论均为**是**，证据见 `../preview/` 下 5 张截图、口型对比图 `lip_compare_B_C_F.png`、`verify_playback.log`、`g5_report.txt` 与反证记录 `g5_negative_doublesound_report.txt`。

## 一条命令跑门禁

```powershell
cd bc-game-kit\godot4
.\check_g5.ps1                 # 退出码 0 通过 / 1 失败 / 2 环境不满足
```

脚本会自动导入资源、跑验证场景、解析 `[verify]` 结论、把报告写到 `../preview/g5_report.txt`。Godot 路径不默认匹配时用 `-Godot "<绝对路径>"` 覆盖。这就是计划书 §7.1 里 G5 的可执行形态。

## 目录

```
godot4/
├── project.godot                  # 渲染器 GL Compatibility、1280x720、主场景 main.tscn
├── main.tscn                      # 场景：相机 / 灯 / SubViewport+VideoStreamPlayer / 黑板 / 熊猫
├── lesson.json                    # 课件契约（视频、音频、时长、尺寸、倍率、章节、口型、字幕）
├── check_g5.ps1                   # G5 一键检查（导入 + 跑验证 + 出报告 + 退出码）
├── scripts/VerifyPlayback.gd      # 播放器 + 验证脚本
├── assets/
│   ├── blackboard_av.ogv          # 当前使用：1024x576 / 5.000s，自带 440Hz 音轨（用于防双声测试）
│   ├── blackboard_sample.ogv      # 无音轨版本，保留作对照
│   ├── narration.ogg              # 旁白（真实中文语音，SAPI Kangkang 合成，Vorbis -q:a 5）
│   ├── narration_raw.wav          # SAPI 合成原始输出，4.099 s
│   ├── narration_5s.wav           # 补白到 5.000 s 的版本——Rhubarb 吃的是这一条
│   ├── narration_mouth.json       # Rhubarb 原始输出（27 条 mouthCues）
│   ├── lip_narration.json         # 生产线帧表 boardcraft.lip/0（15 个切换点），播放器读它
│   ├── blackboard_filter.txt      # 生成黑板画面的 filter_complex 原文
│   └── panda_teacher.glb          # 来自 ../exports，副本，改模型后须重新复制
```

口型链路的转换工具在同级目录：`../tools/rhubarb_to_lip.py`（Rhubarb 区间表 → 帧表）。

音频素材的分工：视频自带 440Hz 纯音（只作为"视频音轨是否在响"的探针），旁白是**真实中文语音**。口型必须由真实语音驱动，否则测不出识别器在中文上的表现；而一旦旁白不再是纯音，旧版"440 相对 880 的能量比"判据立刻失效，防双声因此改成窗口差分（见下文）。

## 契约形状（`lesson.json`）

字段形状严格对齐计划书 §2.7 冻结的课时契约，`playback` 块是播放器专用可选字段（不影响教学语义）：

```jsonc
{
  "schema_version": "0.1.0",
  "lesson_name": "第一章 货币时间价值",
  "video_path": "res://assets/blackboard_av.ogv",       // 必须是课包内相对路径 .ogv，禁止 URL
  "audio_path": "res://assets/narration.ogg",            // 非空即"旁白分离"：视频音轨会被静音防双声
  "playback": {                                          // 播放器参数，可选
    "video_duration_sec": 5.0,                           // 构建期 ffprobe 量好写入，运行期不要长度
    "source_width": 1024, "source_height": 576, "fps": 24,
    "supersample": 2,                                    // SubViewport = 源尺寸 × 2（G5 检查项）
    "display_width_m": 2.4, "display_height_m": 1.35,
    "loop": false
  },
  "chapters": [
    { "time": 0.0, "title": "引入", "teacher_anim": "idle",
      // lip 两种合法形态：数组=手写内联；字符串=生产线帧表文件（正式课件走这条）
      "lip": "res://assets/lip_narration.json",
      "event": null }
  ],
  // 可选：字幕轨。区间左闭右开，时间同为绝对值
  "captions": [ { "start": 0.0, "end": 1.9, "text": "利率决定今天的钱值多少未来价值" } ]
}
```

帧表文件自身是 `boardcraft.lip/0`：

```jsonc
{
  "schema": "boardcraft.lip/0",
  "source": { "rhubarb": true, "recognizer": "phonetic",
              "audio": "narration_5s.wav", "duration": 5.0,
              "stats": { "input_cues": 27, "merged": 11, "output_cues": 15 } },
  "cues": [ { "time": 0.0, "shape": "X", "weight": 0.0 },
            { "time": 0.06, "shape": "B", "weight": 1.0 } ]
}
```

播放器对帧表做三道校验：`schema` 必须是 `boardcraft.lip/` 前缀（防止误挂 Rhubarb 原始表——它字段是 `start/end/value`，能解析成 JSON 但时间语义完全不同）；`source.duration` 必须与播放时长差 ≤0.05 s（帧表与音轨不同源会让整节课口型错位）；`cues[].time` 必须非负且升序。

时间轴语义：`chapters`、各章 `lip`、顶层 `captions` 均按时间升序，任一时刻取“最后一个 `time <= t` 的项”；字幕判断用左闭右开区间，相邻两句首尾相接时不会同时命中。`chapters[].time`、`lip[].time`、`captions[].start/end` 都是**教学时间轴上的绝对值**（不是章节内相对时间），这样剪辑与跳转不会让口型或字幕错位。给定 `t` 就能算出确定画面，可复现、可离线渲染。

口型是互斥状态：切换时旧形态必须归零，否则会叠成“半张嘴”这类难查的中间态。

字幕用 `CanvasLayer` 叠在最上层，不烘进黑板贴图——烘进去会跟着黑板透视变形、倾斜视角下糊成一团，课堂也不希望字幕被当成板书内容录进回放。

## 口型生产线（Rhubarb → 帧表）

```powershell
$rhubarb = 'C:\Users\hunte\Tools\Rhubarb-Lip-Sync-1.14.0-Windows\rhubarb.exe'

# 1) 中文旁白 → 补白到与视频等长（Rhubarb 用 5.000 s 的这条，播放也用同长音轨）
ffmpeg -y -i assets\narration_raw.wav -af apad -t 5.0 assets\narration_5s.wav
ffmpeg -y -i assets\narration_5s.wav -c:a libvorbis -q:a 5 assets\narration.ogg

# 2) Rhubarb 识别：-r phonetic 是语言无关识别器，官方指定用于非英语录音
& $rhubarb -r phonetic -f json --extendedShapes GHX `
    -o assets\narration_mouth.json assets\narration_5s.wav

# 3) 区间表 → 播放器帧表
python ..\tools\rhubarb_to_lip.py --input assets\narration_mouth.json `
    --audio assets\narration_5s.wav --output assets\lip_narration.json
```

为什么要中间这一步：Rhubarb 输出的是**区间**（`start/end/value`），播放器需要的是**切换点**（`time/shape/weight`）。直接用区间表会踩三个坑——相邻两段同形会让形态键反复"跳同一形状"（画面无差别，但切换计数与日志全是噪声）；1–2 帧的抖动区间会让嘴皮发抖；静默段 `X` 必须映射成 `weight=0` 而不是当成一个口型。转换工具因此做工：

- 相邻同形合并；短于 0.08 s 的区间并入前一段；
- `X → weight 0`，其余 `→ weight 1.0`；
- 形状种类 < 3 判识别失败（只有 `X` 加一种口型通常意味着识别器用错或素材是纯音/静音）；
- 有效口型覆盖率 < 15% 打警告；
- 帧表里写下 `source.duration` 供播放器校验同源。

实测（`Microsoft Kangkang` 合成"现值乘以一加利率的n次方，就得到终值。"，4.099 s → 补白 5.000 s）：27 条区间 → 15 个切换点，有效口型覆盖 3.45 s（69%），用到 `B/C/E/D/A/F` 六种口型，静默尾段 3.51–5.00 s 为 `X`。

## 口型对齐评估（计划书 §7.2 的 80ms 指标怎么测）

```powershell
python ..\tools\eval_lip_alignment.py `
    --audio assets\narration_5s.wav `
    --lip   assets\lip_narration.json `
    --report ..\preview\lip_alignment.txt
```

指标只有三项，都是客观量：

- **开合一致性 F1**：以 10 ms 为帧，把"旁白有声"与"帧表开口（`shape != X`）"逐帧比对。回答"嘴张的时间段对不对"；
- **起口偏差**：帧表第一个开口点与旁白第一个有声帧的距离，上限 80 ms；
- **收口偏差**：帧表最后一个开口帧与旁白最后一个有声帧的距离，上限 200 ms（允许嘴收得略晚）。

不做逐音素比对：phonetic 不输出音素标注，中文也没有公开的强制对齐参考，能客观测的只有"有声/无声"这条边界。帧表区间首尾相接，"开口"天然连成一整段，因此逐段配对起点没有意义——只测全局起止。

本样本实测：**F1 0.96（精确率 0.92 / 召回率 1.00），起口偏差 50 ms，收口偏差 30 ms**，PASS（`../preview/lip_alignment.txt`）。

反证：把帧表整体后移 200 ms 再测，起口偏差 150 ms、收口偏差 230 ms、判 FAIL、退出码 1。说明这套指标确实能抓住整体错位，而不是永远绿。

## 口型样片（给人看的那一份）

```powershell
cd bc-game-kit\godot4
.\make_lip_sample.ps1                # → ../preview/lip_sample_v2.mp4（默认 v2：30 fps 连续）
.\make_lip_sample.ps1 -Version v1    # → ../preview/lip_sample_v1.mp4（24 fps 硬切，仅作 A/B 反证）
```

1280×720 / 24 fps / 5.000 s，头部特写 + 时间与口型角标，配同一条旁白。用途只有一个：**判断"读这个音时嘴形对不对"**。上面那些断言只能证明形态键被驱动、时间对得上，形状对不对机器测不了，必须靠看和听。

实现要点：`lip_sample.tscn` + `scripts/RenderLipSample.gd`，不播视频、不做断言，按帧率把时间轴逐帧"冻结"成图片——`AnimationPlayer.seek(t, true)` 把姿势设成确定值（`update=true` 才会立刻写进骨骼），再 `await RenderingServer.frame_post_draw` 后抓帧。中间帧落在 `preview/lipframes/`（约 14 MB，已忽略，可删）。

两个踩过的点：第一版机位 0.97 m 把嘴切在画面下沿——验收素材必须让被判断的部位完整入画；角标只用 ASCII，避免样片在字体上翻车。

### v2：连续权重 + 语音驱动头部微动 + 光照

v1 的问题不是"嘴动得对不对"，而是"动得像贴片"：音节边界硬切、头完全静止、白毛过曝。

| 改动 | 做法 | 可证伪数字 |
|---|---|---|
| 口型交叠过渡 | 作用区间取 `[start, next_start + RAMP)`，`RAMP_SEC = 0.075`；本段在下一段起点**之后**才淡出，两段同时持权重 | 单帧最大权重跳变 2.00 → **0.89**；双向过渡帧 25/150；`--version=v1` 复渲实测回到 2.00（读 `get_blend_shape_value()` 的真实写入值，不用预算） |
| 头部微动 | `tools/make_voice_envelope.py` 从旁白 WAV 生成 20 ms hop / 60 ms 平滑 / 95 分位归一化的 `boardcraft.voice_env/0`，驱动 `head` 骨骼 pitch/yaw/roll 2.4°/1.6°/0.8° | 250 点包络，峰值 0.20 s；实际施加角度 pitch −3.06°…0.63°、yaw −1.27°…1.46° |
| 光照 | ACES 色调映射 + 三灯 key 0.58 / ambient 0.16 / fill 0.14 / rim 0.30，`shadow_bias 0.05`、`shadow_normal_bias 1.5`；材质 roughness 0.85、metallic 0、rim 0.35、反照率压 6% | 1.90 全糊 → 1.05 白毛仍 255 → 0.58 白毛有颊/下颌过渡、黑毛正黑、嘴回暗红 |

生成包络（改旁白后必须重跑，否则头动的是旧语音的节奏）：

```powershell
python ..\tools\make_voice_envelope.py --audio assets\narration_5s.wav --output assets\voice_envelope.json
```

对比片：`../preview/lip_compare_v1_v2.mp4`（左 v1 硬切、右 v2 连续，640×360 双拼）。渲染日志 `../preview/lip_sample_v2_render.log` 里会打印"硬切 vs 连续"两组跳变数字，是这组结论的唯一来源。

**别把它当"更逼真"**：v2 只让动作连贯、画面可用。无眼皮/牙齿/舌头、嘴是贴片形态键、身体 3512 顶点低模——这些是模型层天花板，要改 `../blender/build_panda_teacher.py` 重导出，不在本渲染脚本能力范围内。

道具/视频时长仍由构建期 ffprobe 写入契约，运行期一律不向引擎要长度：

```powershell
ffprobe -v error -select_streams v:0 -show_entries stream=duration,r_frame_rate -of json assets\blackboard_sample.ogv
```

## 运行

```powershell
& $godot --headless --path $proj --import     # 首次或换资源后
& $godot --path $proj -- --shots=<截图目录>    # 跑验证并截图
```

`$godot` 必须是 console 版，否则拿不到 stdout：

```
C:\Users\hunte\Tools\godot-4.8\bin\Godot_v4.8-stable_win64_console.exe
```

输出为 `[verify]` 前缀的逐项日志，最后一行 `DONE`；任一项失败退出码为 1。

## 验证结果（Godot 4.8.stable / 2026-12-16）

| 断言 | 判据 | 实测 |
|---|---|---|
| 口型帧表 | `chapters[].lip` 指向的帧表能加载，schema 前缀、时长同源、时间升序三项全过 | `lip_narration.json` / phonetic / 15 条 / 覆盖 5.00 s |
| 视频在播 | `is_playing` 为真且两次抓帧 `stream_position` 前进 ≥0.2 s | 0.52 → 1.72 → 2.92 → 4.32 s |
| 黑板出图 | 截图里能看到视频画面 | 第 0 / 1 / 2 / 4 / 1 秒画面与进度条逐帧不同 |
| 形态键可用 | `get_blend_shape_count() >= 9` 且可见变化 | 9 个（`X`,`A`–`H`），三帧截图分别是 B / C / F |
| 时间轴驱动 | 动画切换 ≥2、口型切换 ≥8、出现口型种类 ≥4 | 动画切 5 次、口型切 27 次、出现 7 种（`X B E C D A F`） |
| `finished` 可信 | 信号触发，且实际等待与契约推算时长偏差 ≤0.8 s | 等待 0.62 s，契约推算 0.68 s（差 0.06 s） |
| 结束可重播 | `play()` 后位置回到 0 附近 | 0.62 s，画面回到“第 1 秒”、进度条归位 |
| 字幕逐字一致 | 每帧截图时把“契约要求的文本”与“屏幕实际文本”比对 | 校验 4 帧、不符 0 次、切换 6 次 |
| 音频同步 | 旁白位置与视频位置差值 ≤120 ms（§7.2 阈值） | 最大偏差 0.044 s |
| 防双声 | 视频音轨静音，且解除静音前后 440Hz 能量差 ≥10 dB（窗口差分） | 静音窗 32.0 dB / 解除窗 53.6 dB，差 21.6 dB |

全部通过时退出码 0，任一失败为 1；`check_g5.ps1` 会把这张表写成 `../preview/g5_report.txt`。

防双声换过判据，原因值得记：旁白从 880Hz 纯音换成真实中文语音后，语音在 440Hz 上本来就有能量，旧口径“440 相对 880 的绝对比值”不再能回答“视频轨是否静音”。现在改为**同一段录音里的窗口差分**——静音窗 0.8 s、解除静音窗 0.8 s（中间留 0.15 s 排空混音残留），判 `p440(解除) − p440(静音) ≥ 10 dB`。它证明的是“静音开关确实起作用”，与旁白内容无关。

反证也做了：把 `_setup_audio()` 里的 `-80.0` 改回 `-6.0` 复跑，静音窗 52.7 dB / 解除窗 53.4 dB、差 0.7 dB、判失败、退出码 1；恢复后回到 21.6 dB、PASS。记录在 `../preview/g5_negative_doublesound_report.txt` 与同名 `.log`。

渲染后端实测 `OpenGL API 3.3.0 / Compatibility / Intel(R) Graphics`（本机核显）。Compatibility 能跑通说明低端课堂机不强制 Vulkan；但帧率指标不能用核显结果代替，M2.3 须在独立基准机复测。

## 十二个必须记住的坑

1. **`VideoStreamTheora` 没有 `get_length()`**。直接调抛 `Nonexistent function`；该异常发生在 `_ready` 内会让场景挂住不退出、截图零产出。时长一律由构建期 `ffprobe` 写入契约。
2. **Godot 默认主题字体不含 CJK 字形**。中文字幕不加字体就是整片“豆腐块”。验证脚本临时探测系统字体（`msyh.ttc` / `simhei.ttf`），但**正式工程必须随包分发 SIL OFL 中文字体**（思源黑体 / Noto Sans SC）：既不能保证用户机器有字体，也不能把微软雅黑打进安装包（有版权）。
3. **防双声必须显式静音，不能指望“素材本来没有音轨”**。生产线一旦换了带音轨的成片，双声立刻出现且只在课堂上被发现。播放器的规矩是：`audio_path` 非空就把 `video.volume_db` 压到 -80 并断言它。
4. **重播要连音频一起回 0**。只重放画面会让旁白停在结尾，之后每帧偏差都约等于整段时长（实测 4.992 s），看起来像严重的音画不同步——实际是重播逻辑漏了同步。
5. **SubViewport 开到 2 倍后，`VideoStreamPlayer` 必须 `expand = true` 并铺满锚点**。默认它按视频原始尺寸绘制，2 倍视口下画面只占左上角 1/4，其余露出视口底色。这个 bug 在 1 倍配置下永远看不到，是“上了 2 倍超采样”才会浮现的回归。
6. **契约键名与运行时键名要显式归一化**。契约用 `chapters[].lip[].time`，播放器时间轴统一用 `at`；不做映射就直接查询，所有条目都被当成 0 秒，口型永远停在最后一帧——画面有嘴型但不动，最难查。这一条已由“口型切换次数”断言兜住（切换次数为 1 即判失败）。
7. **朝向由导出器决定，不要手工补偿**。Blender 中面朝 −Y，`export_yup=True` 导出后在 Godot 中为 **+Z 朝前**；按“−Z 朝前”加 180° 旋转会得到背对镜头的角色。
8. **手势方向与站位是几何耦合的**。`point_board` 的抬臂朝角色自身 −X 一侧，屏幕上看是向画面右侧伸出。因此黑板必须放在角色的 +X 侧（本工程：老师左、黑板右）；反过来摆会变成“老师在指学生”。
9. **PowerShell 传参**：`-- --shots=<dir>` 必须是单个 token；`ffmpeg -filter_complex` 的滤镜串也要作为单参数传入，从文件读时用 `(Get-Content -Raw $f) -replace "\`r?\n",''` 压成一行。
10. **声学采集数组会封顶**。原来上限 20 万样本（≈4.5 s @44.1k），跑完整套验证时数组早已满，探测窗口一个新样本都进不来，于是"采样不足"退化成结构断言、报告照样印 `true`。现在上限按 30 s 给足，并在探测前清空——**别让取证代码自己先变成测不出来的样子**。
11. **Rhubarb 只认英语的识别器叫 `pocketSphinx`**。中文录音必须显式传 `-r phonetic`（语言无关的音素识别器，官方说明精度低于 pocketSphinx）。传错不会报错，只会得到一条几乎全是 `X` 的表。
12. **Rhubarb 输出的是区间不是切换点**。直接拿 `start/end/value` 喂播放器，相邻同形区间会让形态键反复"跳同一形状"：画面无变化，但切换计数虚高、日志翻倍，真出问题时反而看不出异常。必须在转换层把相邻同形合并。另外帧表里要写 `source.duration`，否则"老帧表配新音轨"这种错位在运行期完全看不出来。

## 与正式课堂工程的差距

- 音频响度（-16 LUFS ±1 LU / 真峰值 ≤ -1 dBTP）未在引擎侧测，目前靠生产线 ffmpeg 侧把关；
- 口型链路已通（Rhubarb phonetic → 帧表 → 形态键），但**中文精度未经听感验收**：phonetic 是语言无关识别器，官方明说精度低于英语专用识别器；正式课件要么接受它，要么走 TTS 音素时间戳/自研对齐；
- 口型表目前按整节课一张（`chapters[].lip` 指向同一文件），多章各自一张表还没做；
- 事件切换是硬切（`play()` 无混合），需加 `AnimationPlayer` 的 cross-fade；
- 字幕是整句切换，未做逐字高亮或 karaoke 效果；
- 相机/灯光是写死的演示机位，正式工程应按教室布局参数化；
- `check_g5.ps1` 目前只跑单工程，未接 CI（需再加一版 Linux/CI 的调用封装）。

分镜与截图：`../preview/shot_1_start.png`（idle + 口型 B）、`shot_2_mid.png`（口型 C）、`shot_3_viseme.png`（抬臂指板 + 口型 F）、`shot_5_caption.png`（第三条字幕 + 口型 X）、`shot_4_after_replay.png`（重播归零）。口型差分单独放大成 `../preview/lip_compare_B_C_F.png`（三帧嘴部 3 倍放大并排）。
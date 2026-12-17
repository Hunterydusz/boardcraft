# bc-game-kit · 3D 资产生产线（Blender 程序化建模）

本目录用**脚本化建模**替代手工雕刻：一个 Python 脚本在 Blender 无头模式下拼出低模角色，
自动生成口型形态键与骨架，导出 `.blend` / `.glb`，并渲染多角度预览图。
所有比例、口型幅度、配色都写脚本常量，改一处即可重出整套资产。

当前唯一模型：**熊猫老师**（森林课堂示例工程的授课角色）。

## 目录

```text
blender/
├── build_panda_teacher.py   # 主脚本：建模 → 绑骨 → 形态键 → 预览 → 导出
├── verify_glb.py            # 回读校验：导入 GLB 检查形态键/材质/骨架/蒙皮是否完整
└── probe_mesh_valid.py      # 排障工具：复现 glTF 导出器的网格校验，定位非法数据
exports/
├── panda_teacher.blend      # Blender 工程源文件
└── panda_teacher.glb        # 交付给 Godot 的运行时资产
preview/
├── panda_front.png          # 正面
├── panda_34.png             # 3/4 侧（验证是立体而非正面贴片）
├── panda_side.png           # 正侧
├── panda_back.png           # 背面
├── panda_viseme_C.png       # 口型 C 拉满，验证形态键确实驱动嘴部
├── panda_pose_point.png     # point_board 动作第 40 帧（正面，透视缩短）
├── panda_pose_point_side.png# 同上侧视，判断手臂是否真的抬起
└── panda_pose_talk.png      # talk 动作第 36 帧
```

## 环境

- Blender **5.3.1**（`C:\Program Files\Blender Foundation\Blender 5.3\blender.exe`）
- 无需额外插件，使用 `--factory-startup` 隔离用户配置
- Windows 上安装注意：若本机存在名为 `boardcraft` 的自定义 winget 源，
  `winget install` 会报 `0x8a15044`，必须加 `--source winget`

## 运行

```powershell
$b = 'C:\Program Files\Blender Foundation\Blender 5.3\blender.exe'
$s = 'E:\Workshop\BoardCraft.Agent\bc-game-kit\blender\build_panda_teacher.py'

& $b -b --factory-startup -P $s -- `
  --out "E:/Workshop/BoardCraft.Agent/bc-game-kit/exports" `
  --preview "E:/Workshop/BoardCraft.Agent/bc-game-kit/preview/panda_front.png" `
  --viseme-preview "E:/Workshop/BoardCraft.Agent/bc-game-kit/preview/panda_viseme_C.png" `
  --turntable
```

参数：

| 参数 | 说明 |
|---|---|
| `--out` | 输出目录，默认 `//exports`（相对 .blend 所在处） |
| `--preview` | 正面静默姿态预览路径 |
| `--viseme-preview` | 口型 C 拉满的对照图路径，传空字符串则跳过 |
| `--turntable` | 额外渲染 3/4 侧、正侧、背面三张 |
| `--anim-preview` | 渲染指板动作的正面与侧视、讲解动作的关键帧，用于核对动作方向 |
| `--no-rig` | 不建骨架，只出静态网格（用于比对几何） |

校验产物：

```powershell
& $b -b --factory-startup -P "E:\Workshop\BoardCraft.Agent\bc-game-kit\blender\verify_glb.py" `
  -- "E:\Workshop\BoardCraft.Agent\bc-game-kit\exports\panda_teacher.glb"
```

> 回读时若看到一个 42 顶点、名为 `Icosphere` 的附加对象，那是 glTF 导入器自己生成的
> 骨骼显示占位物，不在 GLB 里。判断 GLB 是否干净以 `meshes` 数量为准（应为 1）。

## 实测产物指标

| 指标 | 值 |
|---|---|
| 顶点 / 面 | 3 512 / 3 784 |
| 材质 | 3（`BC_White` / `BC_Black` / `BC_Mouth`） |
| 形态键 | 10（`Basis` + 口型 `X`、`A`–`H`） |
| glTF 形态目标 | 9，名称原样保留 |
| 骨架 / 蒙皮 | 8 关节、1 skin，自动权重 |
| 每顶点骨骼影响 | ≤ 4（已裁剪并归一化） |
| 动画 | 4 段（`idle` / `talk` / `point_board` / `nod`），各 21 条通道，均从 0 秒起 |
| GLB 体积 | 497.4 KB |
| 单次全流程 | 约 9 秒（含 6 张预览渲染） |

## 四段动作

| 名称 | 帧数 / 时长 | 用途 | 循环 |
|---|---|---|---|
| `idle` | 96 / 4.0 s | 默认常驻：呼吸起伏、头部轻微左右、双臂微摆 | 是 |
| `talk` | 72 / 3.0 s | 讲解时的点头与单臂小幅比划 | 是 |
| `point_board` | 96 / 4.0 s | 右臂抬向黑板（角色面朝 −Y，黑板在前方） | 否，播完回正 |
| `nod` | 24 / 1.0 s | 随堂问答的对错反馈 | 否 |

动作用**世界坐标轴**描述（`world_rot()`），例如"头绕世界 X 轴低 6°"就是低头 6°，
不必记每根骨骼的局部朝向。约定：+X 低头、−X 抬头、Z 左右转头。

三条调参经验：

1. **抬臂不要过 55°**。单骨手臂没有三角肌，抬到水平时肩球会离开躯干表面，看起来像手臂从胸口长出来。当前取 −42° 抬臂 + 10° 外展 + −30° 腕部上翻，肩头始终贴住躯干。
2. **每帧都要给全部参与骨骼打帧**（`make_action()` 里对未指定的骨骼写回静止姿态），否则上一段的旋转会残留到下一段，是手写动画最常见的串味问题。
3. **每段动作单独占一条 NLA 轨道**。glTF 导出器在 `ACTIONS` 模式下按轨道逐段导出，Godot 里就是四个可单独播放的 `Animation`；配合 `export_anim_slide_to_zero`，每段都从 0 秒开始，循环点不会错位。

## 四条硬约束（都是踩过的坑）

1. **口型命名必须与 Rhubarb 对齐**：`X` 为静默，`A`–`H` 对应 Preston Blair 口型集。
   否则 `bc-tts-kit` 产出的唇形帧表无法直接驱动形态键。
2. **导出必须设 `export_apply=False`**：一旦为真，修改器被烘焙进网格，
   形态键全部丢失（且不报错，只在 Godot 里发现嘴不动）。`export_morph=True`、
   `export_skins=True` 必须同时给出。
3. **导出前必须做权重归一化 + 4 影响裁剪**：Blender 自动权重会给出总和略大于 1.0 的权重
   （实测 1.0094、1.0192），`mesh.validate()` 判定非法，导出器打印
   `Mesh ... is not valid, and may be exported wrongly`；同时 glTF 每顶点只保留 4 组权重，
   超出的由导出器截断并归一化，会导致 Blender 内预览与 Godot 内变形不一致。
   `clean_weights()` 在绑骨后统一处理。
4. **朝向差异交给导出器**：Blender 中角色面朝 −Y、+Z 朝上；`export_yup=True` 后
   自动转为 Godot 的 −Z 朝前、+Y 朝上。不要手工加旋转，否则 Godot 里面朝侧方。

## 在 Godot 中使用

1. 把 `panda_teacher.glb` 放进工程（建议 `assets/characters/`），保持导入默认值。
2. 场景里实例化，得到 `PandaTeacher`（`MeshInstance3D`）+ `PandaRig`（`Skeleton3D`）
   + `AnimationPlayer` 层级，四段动画会自动进 `AnimationPlayer`。
3. 口型通过 `MeshInstance3D.set_blend_shape_value(idx, 0..1)` 驱动，索引按
   `X A B C D E F G H` 顺序（`Basis` 不计入 glTF 形态目标）。
4. 动作按名播放：`anim.play("talk")`、`anim.play("point_board")`；
   `idle` 与 `talk` 设循环，`point_board` 与 `nod` 播完回 `idle`。
5. 课堂场景不需要实时唇形识别：`lesson.json` 里存的是 Rhubarb 生成的帧表（时间 → 口型），
   `LipSyncPlayer.gd` 按时间轴设置形态键即可，运行时零识别开销。
6. 动画与口型互不干扰：动作走骨骼，口型走形态键，可以同时播放
   （一边抬手一边说话不需要额外混合配置）。

## 派生其他角色

`build_body()` 是多段几何的拼装清单，角色差异集中在三处：椭球半径与中心、配色常量、
口型参数表。复制 `build_panda_teacher.py` 改这三处即可派生（如兔子耳朵用长椭球、
小鹿加角），`join_and_apply` / `build_viseme_shapes` / `build_rig` / `export_all` 可原样复用。
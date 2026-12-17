extends Node3D
##
## VerifyPlayback.gd — 课堂视频链路的可验证脚本（契约驱动版）
##
## 与上一版的区别：视频路径、尺寸、时长、动画与口型时间轴全部来自
## `lesson.json`，脚本里不再写死任何课件参数。这也是正式 `bc-game-kit`
## 的播放器雏形——只需要把"验证"部分换成"课堂 UI"。
##
## 验证目标（六项，全部要有可查证据，不靠"看起来没问题"）：
##   1. Ogg Theora 能被加载并真实推进播放（两次采样 stream_position 递增）
##   2. 视频经 SubViewport 贴到黑板 Mesh 的 ViewportTexture 上（截图看画面）
##   3. GLB 角色的形态键在引擎内可用（截图看口型变化）
##   4. `lesson.json` 的时间轴能驱动动画与口型（不看代码，看日志里的切换记录）
##   5. 播放结束由 `finished` 信号通知，且实际时长与契约里的 duration_sec 相符
##      （这一项是用来证明"契约时长可信"的，否则 G5 里写的时长只是传说）
##   6. 结束后再次 play() 能从 0 重新开始（课堂重播/循环的基础）
##
## 运行：
##   Godot_v4.8-stable_win64_console.exe --path <工程目录> -- --shots=<截图输出目录>
##

## 课件契约。换一节课只换这个文件与它引用的资源。
const LESSON_PATH := "res://lesson.json"

var _video: VideoStreamPlayer
var _viewport: SubViewport
var _board: MeshInstance3D
var _panda_mesh: MeshInstance3D
var _panda_anim: AnimationPlayer
var _shot_dir: String = ""

## 契约解析结果
var _lesson: Dictionary = {}
var _duration: float = 0.0
var _events: Array = []
var _visemes: Array = []
var _captions: Array = []

## 字幕 UI
var _label: Label
var _cur_caption: String = ""
var _caption_switches: int = 0
var _caption_checks: int = 0
var _caption_mismatch: int = 0

## 音频：旁白独立播放，视频自带音轨静音（防双声）
var _audio: AudioStreamPlayer
var _video_muted := false
var _audio_drift_max := 0.0
## 判定时冻结的偏差值。重播阶段旁白与视频会重新对齐，
## 若不在判定时冻结，报告里印的会是重播后的瞬时偏差，与结论对不上。
var _audio_drift_report := 0.0
var _audio_pos_last := 0.0

## 声学取证：截获 Master 总线输出，用 Goertzel 量 440Hz（视频音轨）的能量
var _audio_capture: AudioEffectCapture
var _capture_samples := PackedFloat32Array()
## 采集上限。原先是 20 万样本（≈4.5 s @44.1k），跑完整套验证时数组早就封顶，
## 探测窗口里一个新样本都进不来，于是"采样不足"退化成结构断言、报告还照样 true。
## 现在按 30 秒给足余量，并在探测前清空，保证窗口里的样本确实属于该窗口。
const CAPTURE_MAX := 1_440_000

## 时间轴当前状态，用于判断"是否发生了切换"
var _cur_anim: String = ""
var _cur_shape_idx: int = -1
var _cur_shape: String = ""
var _cur_weight: float = 0.0
var _anim_switches: int = 0
var _viseme_switches: int = 0
## 本次播放实际出现过的口型种类。只有 1–2 种说明帧表没被真正读进来，
## 或者识别器在中文上等同于失效——这两种情况都必须暴露成失败，不能靠数切换次数糊过去。
var _shapes_seen: Dictionary = {}

## 口型帧表（Rhubarb 生产线产物）加载记录
var _lip_tables: Array[String] = []
var _ok_lip_table := false

## 截图记录，最后汇总打印，便于用一行日志确认整条链路
var _report: Array[String] = []
var _ok_video := false
var _ok_board := false
var _ok_blend := false
var _ok_timeline := false
var _ok_finished := false
var _ok_replay := false
var _ok_caption := false
var _ok_audio := false
var _ok_nodouble := false
## 声学检测是否真的跑起来了（无音频设备时只能跳过，不能假装通过）
var _acoustic_probed := false
## 上一次抓帧时读到的播放位置，用来断言 stream_position 严格递增
var _last_pos := -1.0


func _ready() -> void:
	_shot_dir = _parse_shot_dir()
	if not _load_lesson():
		_finish()
		return
	_build_environment()
	_wire_blackboard()
	_build_captions()
	_prepare_panda()
	await _run_verification()


func _parse_shot_dir() -> String:
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--shots="):
			return arg.substr(8)
	return ProjectSettings.globalize_path("user://shots")


## 取子字典；缺失或类型不对时返回空字典，让后面的默认值兜底
func _sub_dict(parent: Dictionary, key: String) -> Dictionary:
	var v: Variant = parent.get(key, {})
	if typeof(v) != TYPE_DICTIONARY:
		return {}
	return v as Dictionary


func _sub_array(parent: Dictionary, key: String) -> Array:
	var v: Variant = parent.get(key, [])
	if typeof(v) != TYPE_ARRAY:
		return []
	return v as Array


## 解析并校验课件契约。任何一项不合法都直接判失败——
## 课堂工程最怕的是"文件缺失时静默播空白"，那种失败在课堂上才发现。
##
## 字段形状按计划书 §2.7 冻结的 lesson.json 契约：
##   schema_version / lesson_name / video_path / audio_path / chapters[]
## 其中 chapters[].lip 是口型帧表（生产线预生成，绝对时间），
## playback 块是播放器专用参数（可选字段，不影响教学语义）。
func _load_lesson() -> bool:
	var text := FileAccess.get_file_as_string(LESSON_PATH)
	if text.is_empty():
		_report.append("失败：读不到 %s" % LESSON_PATH)
		return false

	var parsed: Variant = JSON.parse_string(text)
	if typeof(parsed) != TYPE_DICTIONARY:
		_report.append("失败：%s 不是合法 JSON 对象" % LESSON_PATH)
		return false
	_lesson = parsed as Dictionary

	var ver := str(_lesson.get("schema_version", ""))
	if ver.is_empty():
		_report.append("失败：缺少 schema_version")
		return false

	var video_path := str(_lesson.get("video_path", ""))
	if video_path.is_empty() or not FileAccess.file_exists(video_path):
		_report.append("失败：契约里的视频不存在：\"%s\"" % video_path)
		return false
	# 课堂视频必须随工程打包，G5 明令禁止 URL 流式播放
	if not video_path.begins_with("res://") or not video_path.ends_with(".ogv"):
		_report.append("失败：video_path 必须是课包内相对路径的 .ogv：%s" % video_path)
		return false

	# audio_path 为空表示视频自带声音或无音频；非空时必须是本地文件。
	# v1.0 规则是"视频不带音轨、音频单独播"，本样片无音轨，故此处为空。
	var audio_path := str(_lesson.get("audio_path", ""))
	if not audio_path.is_empty() and not FileAccess.file_exists(audio_path):
		_report.append("失败：契约里的音频不存在：\"%s\"" % audio_path)
		return false

	var chapters := _sub_array(_lesson, "chapters")
	if chapters.is_empty():
		_report.append("失败：chapters 不能为空")
		return false

	# 播放器专用参数（可选块，缺失时用默认值）。
	# 必须在解析口型帧表之前拿到时长：帧表要与音轨/视频同源才可信，
	# 拿不到播放时长就无法做这项校验，顺序不能颠倒。
	var playback := _sub_dict(_lesson, "playback")
	_duration = float(playback.get("video_duration_sec", 0.0))
	if _duration <= 0.0:
		_report.append("失败：playback.video_duration_sec 必须 > 0（构建期用 ffprobe 写入）")
		return false

	# 把 chapters 摊平成播放器需要的两条时间轴：
	#   _events  ← chapters[].time + teacher_anim
	#   _visemes ← chapters[].lip[]（时间已是教学时间轴上的绝对值）
	# 契约要求 chapters 按 time 升序、lip 在各章内按 time 升序，此处顺带校验。
	var last_ch_time := -1.0
	for item in chapters:
		if typeof(item) != TYPE_DICTIONARY:
			_report.append("失败：chapters 里有非对象项")
			return false
		var ch := item as Dictionary
		var ch_time := float(ch.get("time", -1.0))
		if ch_time < 0.0 or ch_time < last_ch_time:
			_report.append("失败：chapters.time 必须非负且升序（出错于 %.2f）" % ch_time)
			return false
		last_ch_time = ch_time

		var anim := str(ch.get("teacher_anim", ""))
		if not anim.is_empty():
			_events.append({ "at": ch_time, "anim": anim })

		# chapters[].lip 有两种合法形态：
		#   1) 数组   —— 手写内联帧（少量、单章试作用）
		#   2) 字符串 —— 生产线产出的整节课帧表文件（正式课件走这条）
		# 第二种是 Rhubarb 链路的入口：一节课几百个切换点不可能手写，
		# 也不能塞回 lesson.json 里（会把契约文件撑成不可 diff 的大对象）。
		var lip_val: Variant = ch.get("lip", [])
		if typeof(lip_val) == TYPE_STRING and not str(lip_val).is_empty():
			if not _append_lip_table(str(lip_val), ch_time):
				return false
			continue

		var last_lip_time := -1.0
		for lip_item in _sub_array(ch, "lip"):
			if typeof(lip_item) != TYPE_DICTIONARY:
				continue
			var lip := lip_item as Dictionary
			var lip_time := float(lip.get("time", -1.0))
			if lip_time < 0.0 or lip_time < last_lip_time:
				_report.append("失败：lip.time 必须非负且升序（出错于 %.2f）" % lip_time)
				return false
			last_lip_time = lip_time
			# 契约用 `time`，播放器时间轴统一用 `at`，此处归一化。
			# 两边键名不一致导致的"口型永远停在最后一帧"是个静默故障，
			# 不加这一层就会有口型但不会动，且看不出错在哪里。
			_visemes.append({
				"at": lip_time,
				"shape": str(lip.get("shape", "")),
				"weight": float(lip.get("weight", 0.0)),
			})

	if _events.is_empty():
		_report.append("失败：没有任何 chapter 给出 teacher_anim")
		return false

	# 字幕轨（可选字段）。时间同样是教学时间轴上的绝对值，区间左闭右开。
	_captions = _sub_array(_lesson, "captions")
	var last_cap_start := -1.0
	for item in _captions:
		if typeof(item) != TYPE_DICTIONARY:
			_report.append("失败：captions 里有非对象项")
			return false
		var cap := item as Dictionary
		var cap_start := float(cap.get("start", -1.0))
		var cap_end := float(cap.get("end", -1.0))
		if cap_start < 0.0 or cap_end <= cap_start or cap_start < last_cap_start:
			_report.append("失败：captions 须满足 0 ≤ start < end 且按 start 升序（出错于 %.2f）" % cap_start)
			return false
		last_cap_start = cap_start

	# 多条来源（内联 + 帧表）可能交错追加，统一排一次序，
	# 后面的"取最后一个 at <= t"依赖严格升序。
	_visemes.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return float(a.get("at", 0.0)) < float(b.get("at", 0.0)))

	_report.append("契约：%s v%s｜课程 %s｜%d 章 / %d 条口型帧"
		% [LESSON_PATH, ver, str(_lesson.get("lesson_name", "")), chapters.size(), _visemes.size()])
	return true


## 加载生产线帧表（schema `boardcraft.lip/0`）。
##
## 这里做的不是"读个 JSON 而已"，而是三道防线：
##   1. schema 前缀 —— 防止误把 Rhubarb 原始区间表（字段是 start/end/value）
##      直接挂上来。那种表能解析成 JSON，但时间语义完全不同，会静默错位。
##   2. 时长同源 —— 帧表记录的 duration 必须与播放时长一致。中文旁白补白
##      到 5.000s 之后才跑识别，若谁把老帧表配上新音轨，整节课口型全错。
##   3. 时间升序 —— 播放器靠"最后一个 at ≤ t"取值，乱序会让口型倒退。
func _append_lip_table(path: String, chapter_time: float) -> bool:
	if not FileAccess.file_exists(path):
		_report.append("失败：口型帧表不存在：\"%s\"" % path)
		return false
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(parsed) != TYPE_DICTIONARY:
		_report.append("失败：口型帧表不是 JSON 对象：\"%s\"" % path)
		return false
	var table := parsed as Dictionary

	var schema := str(table.get("schema", ""))
	if not schema.begins_with("boardcraft.lip/"):
		_report.append("失败：口型帧表 schema 不符（应为 boardcraft.lip/0）：\"%s\"" % schema)
		return false

	var src := _sub_dict(table, "source")
	var src_dur := float(src.get("duration", 0.0))
	if src_dur <= 0.0:
		_report.append("失败：口型帧表缺少 source.duration：\"%s\"" % path)
		return false
	if absf(src_dur - _duration) > 0.05:
		_report.append("失败：口型帧表时长 %.2fs ≠ 播放时长 %.2fs（不同源，口型会整体错位）"
			% [src_dur, _duration])
		return false

	var cues := _sub_array(table, "cues")
	if cues.is_empty():
		_report.append("失败：口型帧表 cues 为空：\"%s\"" % path)
		return false

	var last := -1.0
	for item in cues:
		if typeof(item) != TYPE_DICTIONARY:
			_report.append("失败：口型帧表 cues 里有非对象项")
			return false
		var cue := item as Dictionary
		var t := float(cue.get("time", -1.0))
		var shape := str(cue.get("shape", ""))
		if t < 0.0 or t < last:
			_report.append("失败：帧表 time 必须非负且升序（出错于 %.2f）" % t)
			return false
		if shape.is_empty():
			_report.append("失败：帧表第 %.2fs 项缺少 shape" % t)
			return false
		last = t
		_visemes.append({
			"at": t,
			"shape": shape,
			"weight": float(cue.get("weight", 0.0)),
		})

	_lip_tables.append("%s（%s，%d 条，覆盖 %.2fs）"
		% [path, str(src.get("recognizer", "?")), cues.size(), src_dur])
	_ok_lip_table = true
	return true


## 深色教室背景，否则默认浅灰背景会让黑板与黑四肢糊在一起
func _build_environment() -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.09, 0.10, 0.12)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(0.55, 0.58, 0.62)
	env.ambient_light_energy = 0.55

	var world_env := WorldEnvironment.new()
	world_env.environment = env
	add_child(world_env)

	# 相机朝黑板与角色之间的中点看，保证两者同框
	var cam: Camera3D = $Camera3D
	cam.look_at(Vector3(0.2, 1.15, -0.7), Vector3.UP)


## 黑板：一块 QuadMesh，正面贴 SubViewport 的 ViewportTexture
func _wire_blackboard() -> void:
	_viewport = $SubViewport
	_video = $SubViewport/VideoStreamPlayer
	_board = $Blackboard

	var board_cfg := _sub_dict(_lesson, "playback")

	# G5 检查项：SubViewport 取显示尺寸的 2 倍，抵消 3D 透视下的纹理采样损失。
	# 教室的投影尺寸远大于 1024×576，1 倍贴图在斜视时文字会发糊。
	var ss: int = clampi(int(board_cfg.get("supersample", 2)), 1, 4)
	var sw: int = int(board_cfg.get("source_width", 1024))
	var sh: int = int(board_cfg.get("source_height", 576))
	_viewport.size = Vector2i(sw * ss, sh * ss)
	# VideoStreamPlayer 默认按视频原始尺寸绘制、不随控件放大，
	# 把视口开到 2 倍后必须打开 expand 并铺满，否则画面只占左上角 1/4，
	# 其余区域露出视口底色——这个 bug 在 1 倍配置下永远看不到。
	_video.expand = true
	_video.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_report.append("SubViewport：%d×%d（源 %d×%d × %d 倍）"
		% [sw * ss, sh * ss, sw, sh, ss])

	var quad := QuadMesh.new()
	quad.size = Vector2(
		float(board_cfg.get("display_width_m", 2.4)),
		float(board_cfg.get("display_height_m", 1.35)))

	var mat := StandardMaterial3D.new()
	# Viewport.get_texture() 是运行时拿视口纹理的正规入口，
	# 比手工构造 ViewportTexture 再填 viewport_path 稳妥得多。
	mat.albedo_texture = _viewport.get_texture()
	# 黑板画面自带底色，不受灯光影响才不会忽明忽暗，故用 unshaded
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.texture_filter = BaseMaterial3D.TEXTURE_FILTER_LINEAR

	var surface := MeshInstance3D.new()
	surface.name = "BlackboardSurface"
	surface.mesh = quad
	surface.set_surface_override_material(0, mat)
	_board.add_child(surface)

	# 黑板边框，避免画面和背景同色时看不出边界
	var frame_mesh := BoxMesh.new()
	frame_mesh.size = Vector3(quad.size.x + 0.12, quad.size.y + 0.12, 0.06)
	var frame_mat := StandardMaterial3D.new()
	frame_mat.albedo_color = Color(0.55, 0.40, 0.22)
	var frame := MeshInstance3D.new()
	frame.name = "BlackboardFrame"
	frame.mesh = frame_mesh
	frame.position = Vector3(0, 0, -0.04)
	frame.set_surface_override_material(0, frame_mat)
	_board.add_child(frame)


## 字幕轨：用 CanvasLayer 叠在最上层，而不是烘进黑板贴图。
## 烘进贴图会让字幕跟着黑板透视变形、倾斜视角下糊成一团；
## 课堂也不希望字幕被当成板书内容录进回放画面。
func _build_captions() -> void:
	if _captions.is_empty():
		_report.append("字幕：契约未提供 captions（跳过）")
		_ok_caption = true
		return

	var layer := CanvasLayer.new()
	layer.name = "CaptionLayer"
	layer.layer = 10
	add_child(layer)

	_label = Label.new()
	_label.name = "Caption"
	_label.text = ""
	_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	# 贴底的一条字幕带：画面下方 1/6，不遮黑板下沿的公式
	_label.anchor_left = 0.06
	_label.anchor_right = 0.94
	_label.anchor_top = 0.875
	_label.anchor_bottom = 0.995
	_label.add_theme_font_size_override("font_size", 38)
	_label.add_theme_color_override("font_color", Color(1, 1, 1))
	# 描边：纯白字压在亮板书上会糊，描边保证任何底色下都能读
	_label.add_theme_constant_override("outline_size", 12)
	_label.add_theme_color_override("font_outline_color", Color(0, 0, 0, 0.9))

	# 半透明字幕带。只有白字加描边还不够：投影仪偏色或板书是高亮页时，
	# 整句仍会和背景抢对比度，压一条暗色带最省事也最稳。
	var band := ColorRect.new()
	band.name = "CaptionBand"
	band.color = Color(0, 0, 0, 0.42)
	band.anchor_left = 0.0
	band.anchor_right = 1.0
	band.anchor_top = 0.865
	band.anchor_bottom = 1.0
	band.mouse_filter = Control.MOUSE_FILTER_IGNORE
	layer.add_child(band)

	var font := _load_cjk_font()
	if font != null:
		_label.add_theme_font_override("font", font)
		_report.append("字幕字体：已加载系统 CJK 字体")
	else:
		_report.append("警告：未找到中文字体，字幕会显示为方块（正式工程须随包分发 OFL 字体）")
	layer.add_child(_label)


## Godot 4 默认主题字体不含 CJK 字形，中文字幕会整片显示成“豆腐块”。
## 这里按平台探测系统字体只为跑通验证；正式工程必须随包分发开源中文字体
## （思源黑体 / Noto Sans SC，SIL OFL），不能依赖用户机器上装了什么——
## 也不能用微软雅黑这类系统字体打包，那是有版权的。
func _load_cjk_font() -> Font:
	var candidates: Array[String] = [
		"C:/Windows/Fonts/msyh.ttc",
		"C:/Windows/Fonts/simhei.ttf",
		"/System/Library/Fonts/PingFang.ttc",
		"/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
	]
	for path in candidates:
		if not FileAccess.file_exists(path):
			continue
		var f := FontFile.new()
		if f.load_dynamic_font(path) == OK:
			return f
	return null


## 区间左闭右开：相邻字幕首尾相接时不会同时命中两条
func _caption_at(t: float) -> String:
	for item in _captions:
		var cap := item as Dictionary
		if t >= float(cap.get("start", 0.0)) and t < float(cap.get("end", 0.0)):
			return str(cap.get("text", ""))
	return ""


func _apply_caption(t: float) -> void:
	if _label == null:
		return
	var text := _caption_at(t)
	if text == _cur_caption:
		return
	_label.text = text
	_cur_caption = text
	_caption_switches += 1
	_report.append("字幕 t=%.2fs → \"%s\"" % [t, text])


## 音频：契约给了 audio_path 就说明“旁白独立播放”。
## 此时必须把视频自带音轨静音，否则同一节课会同时响两个声音（双声）。
## 这是课堂投影最常见的事故之一，排障时又很难分清是素材问题还是播放器问题。
func _setup_audio() -> void:
	var audio_path := str(_lesson.get("audio_path", ""))
	if audio_path.is_empty():
		_report.append("音频：契约未提供 audio_path，视频音轨按原样播放")
		return

	var s := AudioStreamOggVorbis.load_from_file(audio_path)
	if s == null:
		_report.append("失败：无法加载音频 %s" % audio_path)
		return

	_audio = AudioStreamPlayer.new()
	_audio.name = "Narration"
	_audio.stream = s
	_audio.volume_db = -6.0
	add_child(_audio)

	# 防双声的唯一动作：把视频音轨压到听不见。
	# 不能用 -INF（引擎会钳到下限），-80 既听不见又便于断言。
	_video.volume_db = -80.0
	_video_muted = true
	_report.append("音频：旁白已接入 %s｜视频音轨静音（volume_db=%.0f）"
		% [audio_path, _video.volume_db])

	# Master 总线挂采集器，事后判断“到底哪条音轨在响”，而不是靠耳朵验收
	var master := AudioServer.get_bus_index("Master")
	if master >= 0:
		_audio_capture = AudioEffectCapture.new()
		_audio_capture.buffer_length = 8.0
		AudioServer.add_bus_effect(master, _audio_capture, 0)


## 把 Master 总线输出抓下来。采集器按音频块出数据，每帧取空避免缓冲区回绕丢样本。
func _feed_capture() -> void:
	if _audio_capture == null or _capture_samples.size() >= CAPTURE_MAX:
		return
	while _audio_capture.can_get_buffer(1024):
		var frames := _audio_capture.get_buffer(1024)
		if frames.is_empty():
			break
		for f in frames:
			_capture_samples.append((f.x + f.y) * 0.5)


## Goertzel：只为测一个已知频点的能量，比整段 FFT 便宜得多。
##
## 采样区间由 from/to 指定：防双声改用差分测量后，必须能在同一段录音里
## 分别取出"静音窗口"和"解除静音窗口"，否则两个窗口混在一起就等于没测。
func _tone_power(samples: PackedFloat32Array, freq: float, rate: float, from_i: int, to_i: int) -> float:
	var a := maxi(from_i, 0)
	var b := mini(to_i, samples.size())
	if b - a < 2048:
		return 0.0
	var w := TAU * freq / rate
	var coeff := 2.0 * cos(w)
	var s1 := 0.0
	var s2 := 0.0
	for i in range(a, b):
		var s0 := samples[i] + coeff * s1 - s2
		s2 = s1
		s1 = s0
	var power := s1 * s1 + s2 * s2 - coeff * s1 * s2
	return maxf(power, 0.0)


func _verify_audio() -> void:
	var audio_path := str(_lesson.get("audio_path", ""))
	if audio_path.is_empty():
		_report.append("音频：无独立旁白，跳过同步与双声检查")
		_ok_audio = true
		_ok_nodouble = true
		return

	if _audio == null:
		_report.append("音频：旁白未加载，判失败")
		return

	# 音画同步：以旁白位置与视频位置的差值为准，阈值取 §7.2 的 120ms
	_audio_drift_report = _audio_drift_max
	_report.append("音频同步：旁白 %.2f s｜视频 %.2f s｜最大偏差 %.3f s"
		% [_audio_pos_last, _video.stream_position, _audio_drift_max])
	_ok_audio = _video_muted and _audio_pos_last > 1.0 and _audio_drift_max <= 0.12
	# 声学取证单独放在 _probe_double_sound()，在重播阶段做（见那里的注释）


## 防双声的声学取证：差分测量。
##
## 旧口径是"视频轨 440Hz 相对旁白 880Hz 的能量比"，前提是旁白为纯音。
## 旁白换成真实中文语音后这个前提没了——语音是宽带信号，在 440Hz 上本来就有能量，
## 绝对比值不再能说明"视频轨是否静音"。
##
## 改法：同一段音频里先测静音窗口的 440Hz 能量，再临时解除静音测一窗，
## 判 差值 ≥ 10 dB。它证明的是"静音开关确实在起作用"这件事本身，
## 与旁白内容无关，因此换任何音频都成立。
func _probe_double_sound() -> void:
	if _audio == null:
		_report.append("防双声：契约未提供独立旁白，无视频/旁白并存问题")
		_ok_nodouble = true
		return
	if _audio_capture == null:
		_report.append("防双声：无采集器（Master 总线不可用），仅结构断言 → volume_db=%.0f" % _video.volume_db)
		_ok_nodouble = _video_muted
		return
	if not _video_muted:
		_report.append("防双声：视频音轨未静音，判失败")
		_ok_nodouble = false
		return

	var rate := float(AudioServer.get_mix_rate())
	# 清空后再采，两个窗口里的样本才各自只属于自己那 0.8 秒
	var dropped := _capture_samples.size()
	_capture_samples = PackedFloat32Array()
	_feed_capture()
	_report.append("诊断：清空历史采集 %d 样本，开始差分测量" % dropped)

	var a0 := _capture_samples.size()
	await get_tree().create_timer(0.8).timeout
	var a1 := _capture_samples.size()

	# 诊断动作：临时解除静音，让 440Hz 音轨真的响 0.8 秒
	_report.append("诊断：临时解除视频音轨静音（volume_db=%.0f→-6.0）做差分测量" % _video.volume_db)
	_video.volume_db = -6.0
	# 让混音管线把解除静音前的残留块排空，避免窗口 B 混进静音段样本
	await get_tree().create_timer(0.15).timeout
	var b0 := _capture_samples.size()
	await get_tree().create_timer(0.8).timeout
	var b1 := _capture_samples.size()
	_video.volume_db = -80.0  # 立刻恢复，不能把课堂状态留在"开"上
	var restored := is_equal_approx(_video.volume_db, -80.0)

	if a1 - a0 < 4410 or b1 - b0 < 4410:
		_report.append("防双声：采集样本不足（静音窗 %d / 解除窗 %d），仅结构断言 → %s"
			% [a1 - a0, b1 - b0, _video_muted])
		_ok_nodouble = _video_muted
		return

	var p_mute := _tone_power(_capture_samples, 440.0, rate, a0, a1)
	var p_open := _tone_power(_capture_samples, 440.0, rate, b0, b1)
	var delta_db := 10.0 * log(maxf(p_open, 1e-12) / maxf(p_mute, 1e-12)) / log(10.0)
	_report.append("防双声：440Hz 静音窗 %.1f dB ｜ 解除窗 %.1f dB ｜ 差值 %.1f dB（≥10dB 即静音有效）"
		% [10.0 * log(maxf(p_mute, 1e-12)) / log(10.0),
		   10.0 * log(maxf(p_open, 1e-12)) / log(10.0),
		   delta_db])
	_acoustic_probed = true
	_ok_nodouble = _video_muted and restored and delta_db >= 10.0


## 角色：接上 AnimationPlayer，并定位到带形态键的 MeshInstance3D
func _prepare_panda() -> void:
	var panda: Node = $Panda
	_panda_anim = panda.find_child("AnimationPlayer", true, false) as AnimationPlayer
	_panda_mesh = panda.find_child("PandaTeacher", true, false) as MeshInstance3D

	if _panda_anim == null:
		_report.append("动画：未找到 AnimationPlayer")
	else:
		var names := _panda_anim.get_animation_list()
		_report.append("动画列表：%s" % [names])

	if _panda_mesh == null or _panda_mesh.mesh == null:
		_report.append("形态键：未找到 PandaTeacher 网格")
		return
	var shapes: int = _panda_mesh.mesh.get_blend_shape_count()
	var shape_names: Array[String] = []
	for i in shapes:
		shape_names.append(_panda_mesh.mesh.get_blend_shape_name(i))
	_report.append("形态键(%d)：%s" % [shapes, shape_names])
	_ok_blend = shapes >= 9


## 每帧把播放位置喂给时间轴。时间轴是纯函数：给定 t 就能算出该播哪段动画、
## 该张多开嘴，因此同一时刻的画面可复现，也便于以后做离线渲染。
func _process(_delta: float) -> void:
	if _video == null:
		return
	if _video.is_playing():
		var t := _video.stream_position
		_apply_timeline(t)
		_apply_caption(t)
		# 旁白与视频各自走自己的时钟，越走越偏就是音画不同步
		if _audio != null and _audio.playing:
			_audio_pos_last = _audio.get_playback_position()
			_audio_drift_max = maxf(_audio_drift_max, absf(_audio_pos_last - t))
	_feed_capture()


## 契约要求 events / visemes 按 at 升序；取"最后一个 at <= t"的项即当前状态
func _latest_entry(entries: Array, t: float) -> Dictionary:
	var best: Dictionary = {}
	for item in entries:
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var entry := item as Dictionary
		if float(entry.get("at", 0.0)) <= t + 0.0001:
			best = entry
		else:
			break
	return best


func _apply_timeline(t: float) -> void:
	# —— 骨架动画 ——
	var anim := str(_latest_entry(_events, t).get("anim", ""))
	if not anim.is_empty() and anim != _cur_anim:
		if _panda_anim != null and _panda_anim.has_animation(anim):
			_panda_anim.play(anim)
			_cur_anim = anim
			_anim_switches += 1
			_report.append("时间轴 t=%.2fs → 动画 %s" % [t, anim])

	# —— 口型形态键 ——
	# 契约里口型是互斥状态（同一时刻只有一个形），切走时须把上一个归零，
	# 否则会叠成"半张嘴"这种既不自然又难排查的中间态。
	var viseme := _latest_entry(_visemes, t)
	var shape := str(viseme.get("shape", ""))
	var weight := float(viseme.get("weight", 0.0))
	if shape.is_empty():
		return
	var idx := _find_blend_shape(shape)
	if idx < 0:
		return
	if idx != _cur_shape_idx or absf(weight - _cur_weight) > 0.001:
		if _cur_shape_idx >= 0 and _cur_shape_idx != idx:
			_panda_mesh.set_blend_shape_value(_cur_shape_idx, 0.0)
		_panda_mesh.set_blend_shape_value(idx, weight)
		_cur_shape_idx = idx
		_cur_shape = shape
		_cur_weight = weight
		_viseme_switches += 1
		_shapes_seen[shape] = true
		_report.append("时间轴 t=%.2fs → 口型 %s=%.2f" % [t, shape, weight])


func _find_blend_shape(shape_name: String) -> int:
	if _panda_mesh == null or _panda_mesh.mesh == null:
		return -1
	for i in _panda_mesh.mesh.get_blend_shape_count():
		if _panda_mesh.mesh.get_blend_shape_name(i) == shape_name:
			return i
	return -1


func _run_verification() -> void:
	var board_cfg := _sub_dict(_lesson, "playback")
	var video_path := str(_lesson.get("video_path", ""))
	var stream: VideoStream = load(video_path)
	if stream == null:
		_report.append("失败：无法加载 %s" % video_path)
		_finish()
		return

	# Theora 后端没有实现 get_length()，所以 loop 由契约显式给出，
	# 时长也用构建期量好的值，运行期一律不向引擎要长度。
	_video.loop = bool(board_cfg.get("loop", false))
	_video.stream = stream
	_setup_audio()
	_video.play()
	if _audio != null:
		_audio.play()
	_report.append("播放器：%s｜契约时长 %.2f s" % [video_path, _duration])

	# 四帧刻意落在真实旁白的三个不同口型段上（B / C / F），最后落在静默段（X）。
	# 这比"随便截四张"有用得多：形态键如果没被驱起来，这三帧的嘴是同一张。
	await _capture("shot_1_start.png", 0.5)
	await _capture("shot_2_mid.png", 1.7)
	await _capture("shot_3_viseme.png", 2.9)
	# 第四帧落在第三条字幕区间（4.0–5.0），同时验证 ending 前的 talk 动画
	await _capture("shot_5_caption.png", 4.3)

	# 11 个切换点、至少 4 种口型：低于这个量说明帧表没生效（旧版手写只有 2 条）
	_ok_timeline = _anim_switches >= 2 and _viseme_switches >= 8 and _shapes_seen.size() >= 4
	_ok_caption = _caption_checks >= 4 and _caption_mismatch == 0 and _caption_switches >= 2

	_verify_audio()

	await _verify_finished()
	await _verify_replay()

	_finish()


## 等到播放位置达到 target 再继续。用播放位置而不是墙钟，
## 是因为引擎启动、导入与首帧编译的耗时会随机器不同，墙钟会把等待算歪。
func _wait_pos(target: float) -> void:
	var guard := Time.get_ticks_msec() + 20000
	while _video.stream_position < target and Time.get_ticks_msec() < guard:
		await get_tree().process_frame


func _capture(file_name: String, at_second: float) -> void:
	await _wait_pos(at_second)

	# 截图必须等这一帧真正画完，否则拿到的是上一帧甚至空图
	await RenderingServer.frame_post_draw

	var pos := _video.stream_position
	var playing := _video.is_playing()
	_report.append("截图 %s｜stream_position=%.2f s｜is_playing=%s｜口型 %s"
		% [file_name, pos, playing, "—" if _cur_shape.is_empty() else _cur_shape])

	# 字幕正确性：把"此刻契约要求的文本"与"屏幕上实际显示的文本"逐字比对。
	# 只截图不比对，等于用眼睛替断言的忙——图看起来有字，但可能是上一条。
	var want_caption := _caption_at(pos)
	if not want_caption.is_empty():
		var shown: String = _label.text if _label != null else ""
		_caption_checks += 1
		if shown != want_caption:
			_caption_mismatch += 1
			_report.append("字幕不符：应为 \"%s\"，实际 \"%s\"" % [want_caption, shown])
		else:
			_report.append("字幕校验通过：\"%s\"" % shown)

	# 断言一：每一帧都在播；断言二：两次抓帧之间位置必须前进 ≥0.2 s
	# （只判 is_playing 不够——解码卡住时它照样返回 true）
	var advanced := true
	if _last_pos >= 0.0:
		var delta := pos - _last_pos
		advanced = delta >= 0.2
		_report.append("播放推进：%.2f → %.2f s（Δ%.2f s，%s）"
			% [_last_pos, pos, delta, "正常" if advanced else "异常：位置未推进"])
	_last_pos = pos

	if file_name.begins_with("shot_1"):
		_ok_video = true
	_ok_video = _ok_video and playing and advanced

	DirAccess.make_dir_recursive_absolute(_shot_dir)
	var img := get_viewport().get_texture().get_image()
	var full := _shot_dir.path_join(file_name)
	var err := img.save_png(full)
	if err != OK:
		_report.append("截图写入失败：%s（错误码 %d）" % [full, err])
	else:
		_report.append("截图已保存：%s" % full)
		_ok_board = true


## 播到结尾必须由 finished 信号通知；同时用实际等待时长反查契约里的 duration_sec，
## 这是"契约时长可信"的唯一直接证据（ffprobe 量与引擎解码量必须对得上）。
func _verify_finished() -> void:
	_video.loop = false
	var start_pos := _video.stream_position
	var expect := _duration - start_pos
	if expect < 0.2:
		# 已经放到尾了，重播一次再测
		_video.play()
		await _wait_pos(0.3)
		start_pos = _video.stream_position
		expect = _duration - start_pos

	var fired := [false]
	var on_finished := func() -> void: fired[0] = true
	_video.finished.connect(on_finished)

	var t0 := Time.get_ticks_msec()
	# 看门狗：信号不来也必须退出，否则整个验证会挂死在这里
	while not fired[0] and Time.get_ticks_msec() - t0 < int((expect + 5.0) * 1000.0):
		await get_tree().process_frame
	var elapsed := (Time.get_ticks_msec() - t0) / 1000.0

	if _video.finished.is_connected(on_finished):
		_video.finished.disconnect(on_finished)

	_report.append("finished：%s｜等待 %.2f s，契约推算 %.2f s"
		% ["已触发" if fired[0] else "未触发（超时）", elapsed, expect])
	# 容差 0.8 s：含解码抖动与抓帧阻塞的开销
	_ok_finished = fired[0] and absf(elapsed - expect) <= 0.8 and not _video.is_playing()


## 结束态能否重新开始，决定课堂能不能"重播"/"循环"。位置必须回到 0 附近。
func _verify_replay() -> void:
	_video.play()
	# 重播必须连旁白一起回到 0：只重放画面会让声音停在结尾，
	# 之后每一帧的偏差都变成"整段时长"，看起来像严重的音画不同步。
	if _audio != null:
		_audio.play()
	await _wait_pos(0.6)
	var pos := _video.stream_position
	# 重播后位置是往回跳的，这里不能用"递增"口径，故清掉基准
	_last_pos = -1.0
	_report.append("重播：play() 后位置 %.2f s（应回到 0 附近）" % pos)
	_ok_replay = pos >= 0.0 and pos < 1.2
	await _capture("shot_4_after_replay.png", 1.2)

	# 声学取证放在重播阶段：此时画面必须播、旁白必须响，
	# 才有"两条音轨都在跑"的前提去验证静音是否生效。放在主播放段会挤占教学时间轴。
	await _probe_double_sound()


func _finish() -> void:
	_report.append("---- 结论 ----")
	var lip_line := "false（未加载生产线帧表）"
	if _ok_lip_table:
		lip_line = "true（%s）" % ", ".join(_lip_tables)
	_report.append("口型帧表：%s" % lip_line)
	_report.append("视频在播：%s" % _ok_video)
	_report.append("黑板贴图出图：%s" % _ok_board)
	_report.append("形态键可用：%s" % _ok_blend)
	_report.append("时间轴驱动：%s（动画切换 %d 次，口型切换 %d 次，出现口型 %s）"
		% [_ok_timeline, _anim_switches, _viseme_switches, _shapes_seen.keys()])
	_report.append("finished 时长相符：%s" % _ok_finished)
	_report.append("结束可重播：%s" % _ok_replay)
	_report.append("字幕轨道：%s（校验 %d 帧，不符 %d 次，切换 %d 次）"
		% [_ok_caption, _caption_checks, _caption_mismatch, _caption_switches])
	_report.append("音频同步：%s（最大偏差 %.3f s）" % [_ok_audio, _audio_drift_report])
	_report.append("防双声：%s%s" % [
		_ok_nodouble,
		"" if _acoustic_probed else "（未做声学取证，仅结构断言）",
	])
	for line in _report:
		print("[verify] ", line)

	var all_ok := _ok_lip_table and _ok_video and _ok_board and _ok_blend and _ok_timeline \
		and _ok_finished and _ok_replay and _ok_caption and _ok_audio and _ok_nodouble
	print("[verify] DONE")
	get_tree().quit(0 if all_ok else 1)
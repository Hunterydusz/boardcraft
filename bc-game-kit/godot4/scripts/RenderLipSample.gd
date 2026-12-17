extends Node3D
##
## RenderLipSample.gd — 口型样片离线渲染（供人耳/人眼验收）。
##
## v1 只证明"形态键被驱动"：口型二值硬切、脸完全静止、纯平光，
## 人眼一看就知道是"贴片在动"。v2 攻三件事（都不需要重做模型）：
##   1. **权重连续化**：每个口型在切换点前后各留 RAMP_SEC 做线性过渡，
##      相邻两个口型短暂共存（co-articulation），不再"啪"地跳；
##   2. **语音驱动的头部微动**：用旁白能量包络驱动 head 骨骼的俯仰/偏转/侧倾，
##      重音处点头、长音处轻摆——这是"像个活物"最便宜的来源；
##   3. **光与材质**：主光开阴影 + 补光 + 背光勾边，材质加粗糙度与 rim，
##      加胶片式色调映射，让白毛不再是塑料片。
##
## 与验证脚本的区别（不要混用）：
##   - 不播视频、不做断言，只按固定帧率把时间轴"冻结"成帧；
##   - 用 AnimationPlayer.seek(t, true) 把姿势设成确定值，而不是等实时播放漂移；
##   - 输出连续图片序列，编码交给 ffmpeg（引擎侧不碰封装）。
##
## 运行：
##   Godot_v4.8-stable_win64_console.exe --path <工程> res://lip_sample.tscn \
##       -- --frames=<输出目录> [--fps=30] [--version=v1|v2]
##
## `--version=v1` 只用于 A/B 对照：口型硬切、头部完全不动（光照与 v2 相同，
## 这样左右对比片里唯一的变量就是"动作连续性"）。默认 v2。
##

const LESSON_PATH := "res://lesson.json"
const ENVELOPE_PATH := "res://assets/voice_envelope.json"

## 口型过渡时长。取 75 ms：短了看得见接缝，长了糊成"嘴一直在动"。
## 24fps 一帧 42 ms，30fps 一帧 33 ms，这个值保证过渡跨 2–3 帧。
const RAMP_SEC := 0.075

var _out_dir: String = ""
var _fps: int = 30
var _version: String = "v2"
var _duration: float = 5.0

var _panda_anim: AnimationPlayer
var _panda_mesh: MeshInstance3D
var _skel: Skeleton3D
var _head_bone: int = -1
var _cam: Camera3D
var _tag: Label

var _visemes: Array = []
var _env: Array = []
var _env_hop: float = 0.02
var _shape_names: Array[String] = []

var _frames_written := 0
var _overlap_frames := 0
var _applied_jump := 0.0
var _prev_applied: Dictionary = {}
var _head_pitch_span := Vector2(INF, -INF)
var _head_yaw_span := Vector2(INF, -INF)


func _ready() -> void:
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--frames="):
			_out_dir = arg.substr(9)
		elif arg.begins_with("--fps="):
			_fps = maxi(int(arg.substr(6)), 1)
		elif arg.begins_with("--version="):
			_version = arg.substr(10).strip_edges().to_lower()
	if _version != "v1" and _version != "v2":
		print("[lipsample] 未知版本 %s，按 v2 处理" % _version)
		_version = "v2"
	if _out_dir.is_empty():
		_out_dir = ProjectSettings.globalize_path("user://lipframes")

	if not _load_lesson():
		get_tree().quit(2)
		return
	_load_envelope()
	_build_environment()
	_setup_panda()
	_setup_tag()
	_report_smoothing()
	await _render()

	print("[lipsample] 完成：%d 帧 → %s" % [_frames_written, _out_dir])
	get_tree().quit(0)


func _sub_dict(parent: Dictionary, key: String) -> Dictionary:
	var v: Variant = parent.get(key, {})
	return v as Dictionary if typeof(v) == TYPE_DICTIONARY else {}


func _sub_array(parent: Dictionary, key: String) -> Array:
	var v: Variant = parent.get(key, [])
	return v as Array if typeof(v) == TYPE_ARRAY else []


## 只读两样东西：时长与口型帧表。别的（视频、字幕、事件）与样片无关。
func _load_lesson() -> bool:
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(LESSON_PATH))
	if typeof(parsed) != TYPE_DICTIONARY:
		return false
	var lesson := parsed as Dictionary
	var playback := _sub_dict(lesson, "playback")
	_duration = float(playback.get("video_duration_sec", 5.0))

	for item in _sub_array(lesson, "chapters"):
		if typeof(item) != TYPE_DICTIONARY:
			continue
		var lip_val: Variant = (item as Dictionary).get("lip", [])
		if typeof(lip_val) == TYPE_STRING and not str(lip_val).is_empty():
			if not _append_lip_table(str(lip_val)):
				return false
		elif typeof(lip_val) == TYPE_ARRAY:
			for lip_item in lip_val as Array:
				if typeof(lip_item) != TYPE_DICTIONARY:
					continue
				var lip := lip_item as Dictionary
				_visemes.append({
					"at": float(lip.get("time", 0.0)),
					"shape": str(lip.get("shape", "")),
					"weight": float(lip.get("weight", 0.0)),
				})

	_visemes.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return float(a.get("at", 0.0)) < float(b.get("at", 0.0)))
	print("[lipsample] 口型切换点 %d 个｜时长 %.2fs｜%d fps｜过渡 %.0f ms"
		% [_visemes.size(), _duration, _fps, RAMP_SEC * 1000.0])
	return not _visemes.is_empty()


func _append_lip_table(path: String) -> bool:
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(parsed) != TYPE_DICTIONARY:
		return false
	for cue_item in _sub_array(parsed as Dictionary, "cues"):
		if typeof(cue_item) != TYPE_DICTIONARY:
			continue
		var cue := cue_item as Dictionary
		_visemes.append({
			"at": float(cue.get("time", 0.0)),
			"shape": str(cue.get("shape", "")),
			"weight": float(cue.get("weight", 0.0)),
		})
	return true


## 能量包络是可选输入：没有它也能渲，只是头部不动（退回 v1 的观感）。
func _load_envelope() -> void:
	if not FileAccess.file_exists(ENVELOPE_PATH):
		print("[lipsample] 无能量包络，头部微动关闭：%s" % ENVELOPE_PATH)
		return
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(ENVELOPE_PATH))
	if typeof(parsed) != TYPE_DICTIONARY:
		return
	var table := parsed as Dictionary
	_env_hop = float(table.get("hop_sec", 0.02))
	_env = _sub_array(table, "points")
	print("[lipsample] 头部微动：%d 点包络（hop %.0f ms）" % [_env.size(), _env_hop * 1000.0])


func _build_environment() -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.10, 0.11, 0.13)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(0.60, 0.63, 0.70)
	env.ambient_light_energy = 0.16
	env.tonemap_mode = Environment.TONE_MAPPER_ACES
	var world_env := WorldEnvironment.new()
	world_env.environment = env
	add_child(world_env)

	# 主光开阴影：白毛没有 self-shadow 就是一张贴纸
	var key := DirectionalLight3D.new()
	key.rotation_degrees = Vector3(-38, -28, 0)
	key.light_energy = 0.58
	key.shadow_enabled = true
	key.directional_shadow_max_distance = 6.0
	key.shadow_bias = 0.05
	key.shadow_normal_bias = 1.5
	add_child(key)

	# 补光：压掉下颌与脖子处的死黑
	var fill := OmniLight3D.new()
	fill.position = Vector3(-0.5, 0.7, 1.0)
	fill.light_energy = 0.14
	fill.omni_range = 3.0
	add_child(fill)

	# 背光：勾一条轮廓，把角色从深色背景里"抠"出来
	var rim := DirectionalLight3D.new()
	rim.rotation_degrees = Vector3(-10, 165, 0)
	rim.light_energy = 0.30
	add_child(rim)

	# 头部特写：距离 1.55 m、fov 32，可视高度约 0.92 m，装得下整颗头 + 嘴 + 一点肩膀。
	# 第一版用 0.97 m 把嘴切在了画面下沿——验收素材必须让被判断的部位完整入画。
	_cam = Camera3D.new()
	_cam.fov = 32.0
	add_child(_cam)
	_cam.look_at_from_position(
		Vector3(-1.02, 1.08, 0.93), Vector3(-1.02, 1.08, -0.62), Vector3.UP)


func _setup_panda() -> void:
	_panda_anim = find_child("AnimationPlayer", true, false) as AnimationPlayer
	_panda_mesh = find_child("PandaTeacher", true, false) as MeshInstance3D
	_skel = find_child("Skeleton3D", true, false) as Skeleton3D
	if _panda_anim == null or _panda_mesh == null:
		print("[lipsample] 角色节点缺失")
		return

	if _panda_mesh.mesh != null:
		for i in _panda_mesh.mesh.get_blend_shape_count():
			_shape_names.append(_panda_mesh.mesh.get_blend_shape_name(i))

	if _skel != null:
		_head_bone = _skel.find_bone("head")
		print("[lipsample] 骨骼：head 索引 %d（共 %d 根）" % [_head_bone, _skel.get_bone_count()])

	_tune_materials()

	# talk 有头部起伏，配上嘴形比纯 idle 自然；没有 talk 就退回第一个动画
	var clip := "talk" if _panda_anim.has_animation("talk") else ""
	if clip.is_empty():
		var names := _panda_anim.get_animation_list()
		clip = names[0] if names.size() > 0 else ""
	if not clip.is_empty():
		_panda_anim.play(clip)
		_panda_anim.pause()   # 姿势由每帧 seek 决定，不让它在墙钟上自己走
	print("[lipsample] 动画：%s" % clip)


## 材质只在运行时改（不动 GLB）：加粗糙度、开 rim。
## 塑料感的根因是纯色 + 低粗糙 + 无勾边，不是模型本身。
func _tune_materials() -> void:
	if _panda_mesh.mesh == null:
		return
	for i in _panda_mesh.mesh.get_surface_count():
		var mat: Material = _panda_mesh.get_active_material(i)
		if mat is StandardMaterial3D:
			var m := (mat as StandardMaterial3D).duplicate() as StandardMaterial3D
			m.albedo_color = m.albedo_color.darkened(0.06)
			m.roughness = 0.85
			m.metallic = 0.0
			m.rim_enabled = true
			m.rim = 0.35
			m.rim_tint = 0.4
			_panda_mesh.set_surface_override_material(i, m)


## 角标只写 ASCII，避免依赖中文字体（样片是验收素材，不该在字体上翻车）
func _setup_tag() -> void:
	var layer := CanvasLayer.new()
	layer.layer = 10
	add_child(layer)
	_tag = Label.new()
	_tag.position = Vector2(24, 18)
	_tag.add_theme_font_size_override("font_size", 28)
	_tag.add_theme_color_override("font_color", Color(0.95, 0.85, 0.45))
	_tag.add_theme_constant_override("outline_size", 8)
	_tag.add_theme_color_override("font_outline_color", Color(0, 0, 0, 0.9))
	_tag.text = ""
	layer.add_child(_tag)


# ---------------------------------------------------------------- 口型权重

func _shape_at(t: float) -> Dictionary:
	var best: Dictionary = {}
	for item in _visemes:
		var entry := item as Dictionary
		if float(entry.get("at", 0.0)) <= t + 0.0001:
			best = entry
		else:
			break
	return best


## 硬切（v1 口径）：任一时刻只有一个口型满开。仅用于算对比指标。
func _hard_weights(t: float) -> Dictionary:
	var entry := _shape_at(t)
	var shape := str(entry.get("shape", ""))
	var w := float(entry.get("weight", 0.0))
	if shape.is_empty() or w <= 0.0:
		return {}
	return { shape: w }


## 连续权重（v2 口径）：真·交叠淡入淡出。
##
## 每个口型的作用区间是 [start, next_start + ramp)：在 start 处淡入 ramp 秒，
## 一直保持满开，到 next_start 才用 ramp 秒淡出。这样"上一个淡出"和
## "下一个淡入"落在同一段时间里，两条权重是交叉的，任一时刻权重和≈满值。
##
## 早先的写法是各段在自己区间内两端各淡 55 ms——看着像平滑，实际是
## 先淡出到 0、下一段再淡入，音节边界上嘴会瞬间合一下，比硬切更假。
func _blend_weights(t: float) -> Dictionary:
	var out: Dictionary = {}
	for i in _visemes.size():
		var entry := _visemes[i] as Dictionary
		var target := str(entry.get("shape", ""))
		var full := float(entry.get("weight", 0.0))
		if target.is_empty() or full <= 0.0:
			continue
		var start := float(entry.get("at", 0.0))
		var next := _duration
		if i + 1 < _visemes.size():
			next = float((_visemes[i + 1] as Dictionary).get("at", _duration))

		var w := 0.0
		if t < start or t >= next + RAMP_SEC:
			continue
		if t < start + RAMP_SEC:
			w = full * (t - start) / RAMP_SEC
		elif t < next:
			w = full
		else:
			w = full * (1.0 - (t - next) / RAMP_SEC)
		out[target] = maxf(float(out.get(target, 0.0)), clampf(w, 0.0, 1.0))
	return out


func _apply_weights(weights: Dictionary) -> String:
	var dominant := ""
	var best := -1.0
	var active := 0
	for i in _shape_names.size():
		var shape_name := _shape_names[i]
		var w := clampf(float(weights.get(shape_name, 0.0)), 0.0, 1.0)
		_panda_mesh.set_blend_shape_value(i, w)
		if w > 0.001:
			active += 1
		if w > best:
			best = w
			dominant = shape_name
	if active >= 2:
		_overlap_frames += 1
	return dominant


## 逐帧统计"单帧最大权重跳变"。硬切时一次切换会同时掉一个、起一个（≈2.0），
## 连续化之后应该摊到多帧上。这是"不跳格子"的可证伪证据。
func _report_smoothing() -> void:
	var total := int(round(_duration * float(_fps)))
	for mode in [true, false]:
		var prev: Dictionary = {}
		var worst := 0.0
		for i in total:
			var t := float(i) / float(_fps)
			var w: Dictionary = _hard_weights(t) if mode else _blend_weights(t)
			var keys := {}
			for k in w:
				keys[k] = true
			for k in prev:
				keys[k] = true
			var step := 0.0
			for k in keys:
				step += absf(float(w.get(k, 0.0)) - float(prev.get(k, 0.0)))
			worst = maxf(worst, step)
			prev = w
		print("[lipsample] %s：单帧最大权重跳变 %.2f"
			% ["硬切（v1）" if mode else "连续（v2）", worst])


# ---------------------------------------------------------------- 头部微动

func _env_at(t: float) -> float:
	if _env.is_empty():
		return 0.0
	var pos := t / _env_hop
	var i := int(pos)
	if i < 0:
		return 0.0
	if i >= _env.size() - 1:
		return float((_env[_env.size() - 1] as Dictionary).get("e", 0.0))
	var a := float((_env[i] as Dictionary).get("e", 0.0))
	var b := float((_env[i + 1] as Dictionary).get("e", 0.0))
	return lerpf(a, b, clampf(pos - float(i), 0.0, 1.0))


## 幅度刻意做小：2–3 度就够，做大了像摇头娃娃。
## 关键是"重音处点头"——能量高时俯仰更明显，长音时低频轻摆。
func _apply_head(t: float) -> void:
	if _skel == null or _head_bone < 0:
		return
	var e := _env_at(t)
	var pitch := deg_to_rad(-2.4) * e + deg_to_rad(0.7) * sin(TAU * 0.37 * t)
	var yaw := deg_to_rad(1.6) * (0.3 + 0.7 * e) * sin(TAU * 0.19 * t + 0.6)
	var roll := deg_to_rad(0.8) * sin(TAU * 0.13 * t)
	# 记录实际施加的角度范围：这是"头真的在动"的可证伪数字，
	# 只打印包络点数无法区分"读进来了但没驱动骨骼"。
	_head_pitch_span = Vector2(minf(_head_pitch_span.x, pitch), maxf(_head_pitch_span.y, pitch))
	_head_yaw_span = Vector2(minf(_head_yaw_span.x, yaw), maxf(_head_yaw_span.y, yaw))
	var base := _skel.get_bone_pose_rotation(_head_bone)
	_skel.set_bone_pose_rotation(_head_bone, base * Quaternion.from_euler(Vector3(pitch, yaw, roll)))


# ---------------------------------------------------------------- 渲染

## 统计"实际写进引擎的形态键权重"在相邻帧之间的跳变。
## 为什么不在 _report_smoothing 里算：那里是解析式预算，抓不到"代码另有硬切
## 分支"这类错。这里读的是 MeshInstance3D 上的真实值，`--version=v1` 应回到
## ≈2.0，`--version=v2` 应在 1.0 以下——这就是该指标的反证入口。
func _track_applied_jump(_t: float) -> void:
	var cur: Dictionary = {}
	for i in _shape_names.size():
		cur[_shape_names[i]] = _panda_mesh.get_blend_shape_value(i)
	if not _prev_applied.is_empty():
		var step := 0.0
		for k in cur:
			step += absf(float(cur[k]) - float(_prev_applied.get(k, 0.0)))
		_applied_jump = maxf(_applied_jump, step)
	_prev_applied = cur


func _render() -> void:
	DirAccess.make_dir_recursive_absolute(_out_dir)
	var total := int(round(_duration * float(_fps)))
	var last_shape := ""

	for i in total:
		var t := float(i) / float(_fps)
		if _panda_anim != null:
			_panda_anim.seek(t, true)   # update=true 才会立刻把姿势写进骨骼
		var shaped := ""
		if _version == "v1":
			shaped = _apply_weights(_hard_weights(t))     # 对照口径：硬切
		else:
			shaped = _apply_weights(_blend_weights(t))    # 默认：交叠过渡
			_apply_head(t)                                # 必须在 seek 之后，否则会被动画姿势覆盖
		_track_applied_jump(t)
		if shaped != last_shape:
			print("[lipsample] t=%.3fs → %s" % [t, shaped])
			last_shape = shaped
		if _tag != null:
			_tag.text = "t=%05.2fs   %s" % [t, shaped if not shaped.is_empty() else "-"]

		# 必须等这一帧画完再抓，否则拿到的是上一帧
		await RenderingServer.frame_post_draw
		var img := get_viewport().get_texture().get_image()
		var path := _out_dir.path_join("f_%04d.png" % (i + 1))
		if img.save_png(path) != OK:
			print("[lipsample] 写帧失败：%s" % path)
			return
		_frames_written += 1

	if _overlap_frames > 0:
		print("[lipsample] 双向过渡帧 %d / %d（相邻口型同时带权重的帧数）"
			% [_overlap_frames, total])
	if _head_pitch_span.x < INF:
		print("[lipsample] 头部角度范围：pitch %.2f°…%.2f°｜yaw %.2f°…%.2f°"
			% [rad_to_deg(_head_pitch_span.x), rad_to_deg(_head_pitch_span.y),
			   rad_to_deg(_head_yaw_span.x), rad_to_deg(_head_yaw_span.y)])
	print("[lipsample] 实际写入跳变（%s 口径）：单帧最大 %.2f"
		% [_version, _applied_jump])
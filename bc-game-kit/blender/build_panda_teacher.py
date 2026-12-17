# -*- coding: utf-8 -*-
"""
build_panda_teacher.py — 程序化生成 BoardCraft 熊猫老师 3D 模型（Blender 4.x）

用途
    为 bc-game-kit 的「森林动物园熊猫课堂」示例工程提供自制 3D 资产。
    全程由脚本生成，不依赖任何外部模型与贴图，因此不存在第三方资产版权问题
    （对应计划书 R12 / D9：走「自制」路线）。

产出
    1. panda_teacher.blend       可继续手工编辑的工程文件
    2. panda_teacher.glb         Godot 4 可直接拖入的 GLB（含骨骼与 9 个口型形态键）
    3. preview_front.png         正面预览渲染图（无 GPU 也可用 workbench 出图）

运行方式
    命令行（推荐，便于批处理）：
        blender -b -P build_panda_teacher.py -- --out "E:/Workshop/BoardCraft.Agent/bc-game-kit/exports" --preview "E:/Workshop/BoardCraft.Agent/bc-game-kit/preview"

    或在 Blender 内：Scripting 工作区打开本文件 → Run Script。

坐标约定
    Blender 中角色面朝 -Y、头顶 +Z；导出 GLB 后由 glTF 转换器自动转成
    Godot 的 -Z 朝前、+Y 朝上，无需手工旋转。

口型命名
    与 Rhubarb LipSync 输出对齐：X（静默）、A（M/B/P 闭合）、B（微开）、
    C（大张）、D（横向展开 E）、E（圆唇 O）、F（撮口 U）、G（F/V 咬唇）、
    H（舌位 L）。Godot 侧按形态键名直接驱动即可。
"""

import bpy
import bmesh
import math
import os
import sys
import argparse
from mathutils import Matrix


# ---------------------------------------------------------------------------
# 0. 参数
# ---------------------------------------------------------------------------

# 角色比例（单位：米）。数值按「课堂中与学生角色同框」的可读性调过：
# 头部略大于真实比例，保证板书切换时学生的注意力焦点在脸上。
HEAD_R = 0.30
HEAD_C = (0.0, 0.0, 1.18)
BODY_C = (0.0, 0.0, 0.62)
SNOUT_C = (0.0, -0.27, 1.10)
MOUTH_C = (0.0, -0.33, 1.055)      # 口型变形的中心
MOUTH_R = 0.16                      # 口型影响半径
VISEME_OPEN_GAIN = 0.075            # 张口幅度上限（米）
VISEME_FWD_GAIN = 0.05              # 前突幅度上限（米）

# 低模分段数。段数越高越圆但顶点越多；课堂场景角色只需中景，取偏低的段数。
SEG_MAIN = 32
SEG_SMALL = 16

COLOR_WHITE = (0.955, 0.955, 0.945, 1.0)
COLOR_BLACK = (0.018, 0.018, 0.022, 1.0)
COLOR_MOUTH = (0.32, 0.10, 0.12, 1.0)

# 口型参数表：(张口量 0~1, 横向宽度系数, 前突量 0~1)
# 这是本脚本的核心数据：调整这几个数就能改变角色说话的表现力。
VISEMES = {
    "X": (0.00, 1.00, 0.00),
    "A": (0.00, 1.10, 0.00),
    "B": (0.25, 1.00, 0.00),
    "C": (0.70, 1.00, 0.00),
    "D": (0.15, 1.50, 0.00),
    "E": (0.50, 0.70, 0.15),
    "F": (0.10, 0.55, 0.25),
    "G": (0.20, 1.00, 0.00),
    "H": (0.45, 1.10, 0.10),
}


# ---------------------------------------------------------------------------
# 1. 基础工具
# ---------------------------------------------------------------------------

def clear_scene():
    """清空默认场景，保证脚本可重复运行且结果一致。"""
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for block in (bpy.data.meshes, bpy.data.materials, bpy.data.armatures,
                  bpy.data.cameras, bpy.data.lights):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def make_material(name, rgba, roughness=0.65):
    """创建 Principled BSDF 材质。低模卡通不需要贴图，纯色即可。"""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = roughness
        # 4.x 中 Specular 改名，做兼容处理
        for key in ("Specular IOR Level", "Specular"):
            if key in bsdf.inputs:
                bsdf.inputs[key].default_value = 0.2
                break
    mat.diffuse_color = rgba
    return mat


def add_sphere(name, center, scale, material, segments=SEG_MAIN, rings=None,
               rotation=(0.0, 0.0, 0.0)):
    """添加一个椭球并赋材质。scale 是各轴半径，用缩放实现椭圆，避免改顶点。"""
    if rings is None:
        rings = max(8, segments // 2)
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=segments, ring_count=rings, radius=1.0, location=center)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = scale
    obj.rotation_euler = rotation
    obj.data.materials.append(material)
    bpy.ops.object.shade_smooth()
    return obj


def add_cylinder(name, center, radius, depth, material, axis="Z",
                 segments=SEG_SMALL, taper=None, tilt_deg=0.0):
    """
    添加直筒段（四肢）。taper 不为空时改用圆台，两端口径不同，
    比等径圆柱更像肢体，避免出现"平板"轮廓。
    """
    rot = {"Z": (0, 0, 0), "Y": (math.radians(90), 0, 0),
           "X": (0, math.radians(90), 0)}[axis]
    if taper is None:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=segments, radius=radius, depth=depth, location=center,
            rotation=rot)
    else:
        bpy.ops.mesh.primitive_cone_add(
            vertices=segments, radius1=radius, radius2=taper, depth=depth,
            location=center, rotation=rot)
    obj = bpy.context.active_object
    obj.name = name
    if tilt_deg:
        # 绕 Y 轴外倾，让四肢自然张开而不是贴成直角
        obj.rotation_euler.rotate_axis("Y", math.radians(tilt_deg))
    obj.data.materials.append(material)
    bpy.ops.object.shade_smooth()
    return obj


# ---------------------------------------------------------------------------
# 2. 建模
# ---------------------------------------------------------------------------

def build_body():
    """搭建熊猫老师的全部几何体。返回待合并对象列表。"""
    white = make_material("BC_White", COLOR_WHITE)
    black = make_material("BC_Black", COLOR_BLACK)
    mouth_mat = make_material("BC_Mouth", COLOR_MOUTH)

    parts = []

    # 躯干：略扁的椭球，肩部略窄，形成上扬的讲师体态
    parts.append(add_sphere("Body", BODY_C, (0.34, 0.30, 0.42), white))

    # 腹部浅色块：用略大的白色椭球压在前侧，制造“白肚皮”的视错觉
    parts.append(add_sphere("Belly", (0.0, -0.16, 0.58),
                            (0.26, 0.20, 0.30), white))

    # 头
    parts.append(add_sphere("Head", HEAD_C, (HEAD_R, HEAD_R * 0.95, HEAD_R), white))

    # 耳朵：两只黑色圆耳，略向后倾以贴合头部球面
    for side, sx in (("L", -1), ("R", 1)):
        parts.append(add_sphere(f"Ear_{side}", (sx * 0.225, 0.03, 1.40),
                                (0.105, 0.075, 0.105), black,
                                segments=SEG_SMALL))

    # 眼斑：熊猫标志性的黑眼圈，压扁后贴在面部
    for side, sx in (("L", -1), ("R", 1)):
        parts.append(add_sphere(f"EyePatch_{side}", (sx * 0.115, -0.245, 1.225),
                                (0.078, 0.035, 0.095), black,
                                segments=SEG_SMALL,
                                rotation=(0, 0, math.radians(sx * -12))))
        # 眼珠：比眼斑更靠前一点，避免与眼斑共面导致 Z-fighting
        parts.append(add_sphere(f"Eye_{side}", (sx * 0.115, -0.283, 1.228),
                                (0.035, 0.030, 0.038), black,
                                segments=SEG_SMALL))

    # 口鼻：白色椭球前突
    parts.append(add_sphere("Snout", SNOUT_C, (0.135, 0.095, 0.088), white,
                            segments=SEG_SMALL))

    # 鼻头
    parts.append(add_sphere("Nose", (0.0, -0.348, 1.122),
                            (0.048, 0.032, 0.036), black, segments=SEG_SMALL))

    # 嘴：一个扁平的深色椭球，口型形变时由形态键拉开
    parts.append(add_sphere("Mouth", MOUTH_C, (0.052, 0.022, 0.030),
                            mouth_mat, segments=SEG_SMALL))

    # 四肢：圆台 + 等径端头球，拼成胶囊形。
    # 端头球半径必须与所在一端的圆台口半径一致，否则会露出一个"贴上去的球"；
    # 而平口直接暴露又会被读成一块平板。两端都做成圆头后，四肢在任意视角
    # 都是圆柱体感，而不是正面的贴片。
    ARM_TOP_R, ARM_BOT_R, ARM_LEN = 0.085, 0.062, 0.34
    LEG_TOP_R, LEG_BOT_R, LEG_LEN = 0.100, 0.082, 0.26

    for side, sx in (("L", -1), ("R", 1)):
        tilt_deg = sx * -9
        tilt = math.radians(tilt_deg)
        arm_c = (sx * 0.325, 0.0, 0.715)
        # 圆台端口中心 = 中心 ± (半长 × 沿轴方向)，倾斜后需按三角函数投影
        top = (arm_c[0] + ARM_LEN / 2 * math.sin(tilt), 0.0,
               arm_c[2] + ARM_LEN / 2 * math.cos(tilt))
        bot = (arm_c[0] - ARM_LEN / 2 * math.sin(tilt), 0.0,
               arm_c[2] - ARM_LEN / 2 * math.cos(tilt))

        parts.append(add_cylinder(f"Arm_{side}", arm_c, ARM_TOP_R, ARM_LEN, black,
                                  axis="Z", taper=ARM_BOT_R, tilt_deg=tilt_deg))
        parts.append(add_sphere(f"Shoulder_{side}", top,
                                (ARM_TOP_R, ARM_TOP_R, ARM_TOP_R), black,
                                segments=SEG_SMALL))
        # 手掌比手腕略粗，符合卡通手掌观感
        parts.append(add_sphere(f"Hand_{side}", bot,
                                (ARM_BOT_R * 1.15, ARM_BOT_R * 1.12, ARM_BOT_R * 1.20),
                                black, segments=SEG_SMALL))

        leg_c = (sx * 0.155, 0.0, 0.20)
        parts.append(add_cylinder(f"Leg_{side}", leg_c, LEG_TOP_R, LEG_LEN, black,
                                  axis="Z", taper=LEG_BOT_R))
        parts.append(add_sphere(f"Hip_{side}",
                                (sx * 0.155, 0.0, leg_c[2] + LEG_LEN / 2),
                                (LEG_TOP_R, LEG_TOP_R * 0.95, LEG_TOP_R), black,
                                segments=SEG_SMALL))
        parts.append(add_sphere(f"Foot_{side}", (sx * 0.155, -0.03, 0.068),
                                (0.098, 0.128, 0.062), black, segments=SEG_SMALL))

    return parts


def join_and_apply(parts, name="PandaTeacher"):
    """
    合并为单一网格并烘焙变换。

    关键点：合并后必须 apply 变换，让物体本地坐标 == 世界坐标。
    否则后续按世界坐标计算口型影响范围会全部错位。
    """
    bpy.ops.object.select_all(action="DESELECT")
    for obj in parts:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()

    obj = bpy.context.active_object
    obj.name = name
    obj.data.name = name + "Mesh"
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    obj.location = (0.0, 0.0, 0.0)

    # 合并多段几何后可能出现重复点、退化面与法线不一致，导出 glTF 时会报
    # "Mesh ... is not valid"。在生成形态键之前做一次 bmesh 清理，
    # 顺序很重要：清理会改变顶点索引，必须先清理再建形态键。
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-6, edges=bm.edges)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()

    removed = obj.data.validate(verbose=False, clean_customdata=True)
    if removed:
        print("[mesh] 已清理非法几何数据（退化面/重复点）")
    bsdf_slots = [s.material.name for s in obj.material_slots if s.material]
    print(f"[mesh] 材质槽：{bsdf_slots}｜顶点数：{len(obj.data.vertices)}")
    return obj


# ---------------------------------------------------------------------------
# 3. 口型形态键
# ---------------------------------------------------------------------------

def smooth_falloff(dist, radius):
    """平滑衰减：距离中心越近权重越大，边界处为 0，避免形变出现硬边。"""
    if dist >= radius:
        return 0.0
    t = 1.0 - (dist / radius)
    return t * t * (3.0 - 2.0 * t)   # smoothstep


def build_viseme_shapes(obj):
    """
    为嘴部区域生成 9 个口型形态键。

    实现思路：不用骨骼、不用权重绘制，直接按顶点到嘴心的距离做位移。
    优点是零手工操作、结果确定、便于版本管理；代价是形变只影响嘴周一圈，
    符合低模卡通的表现需求。
    """
    me = obj.data
    if obj.data.shape_keys is None:
        obj.shape_key_add(name="Basis", from_mix=False)

    cx, cy, cz = MOUTH_C

    for key_name, (open_amt, width_f, forward) in VISEMES.items():
        kb = obj.shape_key_add(name=key_name, from_mix=False)
        kb.value = 0.0
        for i, vert in enumerate(me.vertices):
            x, y, z = vert.co
            d = math.sqrt((x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2)
            w = smooth_falloff(d, MOUTH_R)
            if w <= 0.0:
                continue

            nx = cx + (x - cx) * (1.0 + (width_f - 1.0) * w)
            ny = y - forward * VISEME_FWD_GAIN * w
            # 中心以下向下张开，中心以上轻微上提，形成自然的开口轮廓
            if z < cz:
                nz = z - open_amt * VISEME_OPEN_GAIN * w
            else:
                nz = z + open_amt * VISEME_OPEN_GAIN * 0.25 * w
            kb.data[i].co = (nx, ny, nz)


# ---------------------------------------------------------------------------
# 4. 骨架（可选）
# ---------------------------------------------------------------------------

def build_rig(obj):
    """
    生成极简骨架：root → spine → head，另加双臂。
    只覆盖演示所需的三类动作：idle 呼吸/摆动、讲课点头、指向板书。
    自动权重在低模上偶有失败，因此失败时降级为「仅骨架不绑定」，不中断流程。
    """
    bpy.ops.object.armature_add(enter_editmode=True, location=(0, 0, 0))
    arm_obj = bpy.context.active_object
    arm_obj.name = "PandaRig"
    arm = arm_obj.data
    arm.name = "PandaRigData"

    eb = arm.edit_bones
    root = eb[0]
    root.name = "root"
    root.head = (0, 0, 0)
    root.tail = (0, 0, 0.25)

    spine = eb.new("spine")
    spine.head = (0, 0, 0.35)
    spine.tail = (0, 0, 0.95)
    spine.parent = root

    head = eb.new("head")
    head.head = (0, 0, 0.95)
    head.tail = (0, 0, 1.45)
    head.parent = spine

    for side, sx in (("L", -1), ("R", 1)):
        sh = eb.new(f"shoulder.{side}")
        sh.head = (sx * 0.12, 0, 0.86)
        sh.tail = (sx * 0.36, 0, 0.72)
        sh.parent = spine

        hand = eb.new(f"hand.{side}")
        hand.head = (sx * 0.36, 0, 0.72)
        hand.tail = (sx * 0.37, 0, 0.50)
        hand.parent = sh

    bpy.ops.object.mode_set(mode="OBJECT")

    # 绑定：先试自动权重，失败则只保留骨架
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    try:
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        print("[rig] 自动权重绑定成功")
        clean_weights(obj)
    except Exception as exc:              # noqa: BLE001
        print(f"[rig] 自动权重失败，降级为无绑定骨架：{exc}")
    return arm_obj


def clean_weights(obj, max_influences=4):
    """
    清理自动权重，修掉两类会让 glTF 导出报错/告警的脏数据。

    1) 自动权重偶发产生「权重和 > 1.0」的顶点（实测出现过 1.0094、1.0192）。
       Blender 的 mesh.validate() 会判定其非法，导出器随即打印
       "Mesh ... is not valid, and may be exported wrongly"。这里统一
       重算为总和 1.0。
    2) 自动权重可能给出多于 4 个骨骼影响。glTF 每顶点只保留 4 组权重，
       多余部分会被导出器截断并归一化（打印 "more than 4 joint vertex
       influences"），结果依赖导出器实现。这里主动裁剪为权重最大的 4 个，
       保证 Blender 内预览与 Godot 内实际变形一致。
    """
    groups = {g.index: g for g in obj.vertex_groups}
    dropped = 0
    normalized = 0

    for v in obj.data.vertices:
        pairs = [(g.group, g.weight) for g in v.groups if g.weight > 0.0]
        if not pairs:
            continue

        # 只保留权重最大的 max_influences 个
        pairs.sort(key=lambda p: p[1], reverse=True)
        for gi, _ in pairs[max_influences:]:
            groups[gi].remove([v.index])
            dropped += 1

        keep = pairs[:max_influences]
        total = sum(w for _, w in keep)
        if total <= 0.0:
            continue
        for gi, w in keep:
            groups[gi].add([v.index], w / total, "REPLACE")
        normalized += 1

    print(f"[rig] 权重清理完成：归一化 {normalized} 个顶点，"
          f"裁剪多余骨骼影响 {dropped} 处")


# ---------------------------------------------------------------------------
# 5. 动作（Animation）
# ---------------------------------------------------------------------------

FPS = 24

# 参与动作的骨骼。root 不参与动画（留作整角色位移），其余四段负责表情与手势。
ANIM_BONES = ("spine", "head", "shoulder.L", "hand.L", "shoulder.R", "hand.R")


def world_rot(pbone, rot_list):
    """
    用世界坐标轴描述骨骼旋转，再换算到骨骼局部空间后写入。

    如果直接改 rotation_euler，转的是「骨骼自身轴向」，而这些骨骼都是斜向摆放的，
    写出来的角度与眼睛看到的效果对不上。这里把世界空间的旋转 R 换算成局部旋转：

        R_local = B⁻¹ · R · B     （B = 骨骼静止姿态在世界空间中的朝向）

    换算之后「让头绕世界 X 轴低 6°」就是一句直白的话，也不用记每根骨骼的朝向。
    约定：+X 为低头（角色面朝 −Y），−X 为抬头，Z 为左右转头。
    """
    B = pbone.bone.matrix_local.to_3x3()
    R = Matrix.Identity(3)
    for axis, deg in rot_list:
        R = Matrix.Rotation(math.radians(deg), 3, axis) @ R
    pbone.rotation_mode = "QUATERNION"
    pbone.rotation_quaternion = (B.inverted() @ R @ B).to_quaternion()


def make_action(arm, name, keys):
    """
    生成一段动作。

    keys 形如 [(帧号, {"head": [("X", 6)], "spine": [...]}), ...]；
    未在某帧中列出的骨骼会在该帧恢复静止姿态并打帧，避免上一段的旋转残留
    到这一段里（这是手写动画最常见的串味问题）。
    """
    act = bpy.data.actions.new(name)
    act.use_fake_user = True          # 防止保存 .blend 时被当垃圾数据清掉
    arm.animation_data.action = act

    for frame, pose in keys:
        for bname in ANIM_BONES:
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            world_rot(pb, pose.get(bname, []))
            pb.keyframe_insert("rotation_quaternion", frame=frame)

    # 首尾帧对齐，方便 Godot 侧直接循环
    act.frame_range  # noqa: B018  （触发一次范围重算，避免旧值）
    return act


def build_animations(arm):
    """
    四段动作。命名与 lesson.json 里 teacher_anim 字段对应，Godot 侧按名播放。

    idle        呼吸与轻微重心摆动，循环；课堂里默认常驻
    talk        讲解姿态，点头与单臂小幅比划，循环
    point_board 右臂抬向黑板（角色面朝 −Y，黑板在前方），用于讲重点
    nod         点头应答，用于随堂问答的对错反馈
    """
    if arm is None:
        print("[anim] 没有骨架，跳过动作生成")
        return []

    arm.animation_data_create()

    clips = []

    clips.append(make_action(arm, "idle", [
        (1,  {}),
        (24, {"spine": [("X", 1.2)], "head": [("X", -1.2), ("Z", 1.0)],
              "shoulder.L": [("X", 2.5)], "shoulder.R": [("X", -2.5)]}),
        (48, {"spine": [("X", 0.3)], "head": [("X", 0.4)]}),
        (72, {"spine": [("X", -0.8)], "head": [("X", 1.0), ("Z", -1.0)],
              "shoulder.L": [("X", -2.0)], "shoulder.R": [("X", 2.0)]}),
        (96, {}),
    ]))

    clips.append(make_action(arm, "talk", [
        (1,  {}),
        (12, {"head": [("X", 5)], "spine": [("X", 1.5)]}),
        (24, {"head": [("X", -2), ("Z", 2)]}),
        (36, {"head": [("X", 4)], "shoulder.R": [("X", -8)],
              "hand.R": [("X", -10)]}),
        (48, {"head": [("X", -1)], "spine": [("X", 0.5)]}),
        (60, {"head": [("X", 3), ("Z", -1.5)], "hand.R": [("X", -6)]}),
        (72, {}),
    ]))

    # 抬臂取 -42°，配合 +10° 外展与 -30° 腕部上翻：手臂呈斜前方伸出，
    # 肩头始终贴着躯干表面。抬到水平（-75° 以上）时单骨手臂没有三角肌填补，
    # 肩球会离开躯干，看起来像"手臂从胸口长出来"。
    clips.append(make_action(arm, "point_board", [
        (1,  {}),
        (18, {"shoulder.R": [("X", -42), ("Z", 10)], "hand.R": [("X", -30)],
              "head": [("X", -4)], "spine": [("X", -1)]}),
        (40, {"shoulder.R": [("X", -46), ("Z", 8)], "hand.R": [("X", -34)],
              "head": [("X", -5), ("Z", -3)]}),
        (64, {"shoulder.R": [("X", -42), ("Z", 10)], "hand.R": [("X", -30)],
              "head": [("X", -4)]}),
        (96, {}),
    ]))

    clips.append(make_action(arm, "nod", [
        (1,  {}),
        (8,  {"head": [("X", 8)]}),
        (16, {"head": [("X", -2)]}),
        (24, {}),
    ]))

    # 每段动作推进独立的 NLA 轨道：glTF 导出器在 ACTIONS 模式下会按轨道
    # 逐段导出为独立动画，Godot 里就是四个可单独播放的 Animation。
    arm.animation_data.action = None
    for act in clips:
        track = arm.animation_data.nla_tracks.new()
        track.name = act.name
        track.strips.new(act.name, int(act.frame_range[0]), act)

    for act in clips:
        print(f"[anim] {act.name:<12} 帧 {int(act.frame_range[0])}–{int(act.frame_range[1])}"
              f"（{act.frame_range[1] / FPS:.2f} 秒）")
    return clips


def pose_snapshot(arm, clips, clip_name, frame, path, angle_deg=0):
    """
    把某段动作的某一帧摆出来并渲染，用于肉眼验证动作方向是否正确。

    动作方向这类问题（该抬手却抬了腿、该低头却后仰）看图最快，
    因此单独出图而不是只依赖导出日志。指向黑板这类朝镜头方向的动作，
    正面看会严重透视缩短，需要配一张侧视图才能判断手臂到底有没有抬起来。
    """
    act = next((a for a in clips if a.name == clip_name), None)
    if act is None or not path:
        return
    set_camera_orbit(angle_deg)
    arm.animation_data.action = act
    bpy.context.scene.frame_set(frame)
    # 摆好姿势后需要刷新依赖图，否则渲染用的还是上一帧的姿态
    bpy.context.view_layer.update()
    render_to(path)
    arm.animation_data.action = None
    bpy.context.scene.frame_set(1)
    set_camera_orbit(0)


# ---------------------------------------------------------------------------
# 6. 场景、灯光、导出
# ---------------------------------------------------------------------------

def set_camera_orbit(angle_deg, radius=3.6, height=1.02, target_z=1.00):
    """
    让相机绕竖直轴旋转到指定角度并始终看向角色。

    angle_deg = 0   时相机在 -Y 方向，也就是正面（与默认预览一致）；
    角度增大表示从角色右侧绕行。相机自身的前向是局部 -Z，
    因此水平绕行只需把旋转的 Z 分量设成该角度。
    """
    cam = bpy.data.objects.get("BCCamera")
    if cam is None:
        return
    a = math.radians(angle_deg)
    cam.location = (radius * math.sin(a), -radius * math.cos(a), height)
    cam.rotation_euler = (math.radians(90), 0.0, a)


def setup_scene():
    """配置单位、相机、灯光、世界色与渲染引擎。只做一次。"""
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"

    bpy.ops.object.camera_add(location=(0.0, -3.6, 1.02),
                              rotation=(math.radians(89), 0, 0))
    cam = bpy.context.active_object
    cam.name = "BCCamera"
    cam.data.lens = 62
    scene.camera = cam

    key = bpy.data.lights.new("KeyLight", type="AREA")
    key.energy = 260.0
    key.size = 2.2
    key_obj = bpy.data.objects.new("KeyLight", key)
    key_obj.location = (-2.0, -2.4, 3.0)
    key_obj.rotation_euler = (math.radians(50), 0, math.radians(-38))
    bpy.context.collection.objects.link(key_obj)

    fill = bpy.data.lights.new("FillLight", type="AREA")
    fill.energy = 90.0
    fill.size = 3.0
    fill_obj = bpy.data.objects.new("FillLight", fill)
    fill_obj.location = (2.4, -1.8, 1.8)
    fill_obj.rotation_euler = (math.radians(72), 0, math.radians(52))
    bpy.context.collection.objects.link(fill_obj)

    # 引擎按 Blender 版本降级选择，避免在旧版上因枚举名变更直接报错
    for engine in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH"):
        try:
            scene.render.engine = engine
            break
        except TypeError:
            continue

    scene.render.resolution_x = 640
    scene.render.resolution_y = 800
    scene.render.film_transparent = False
    world = bpy.data.worlds.new("BCWorld") if not bpy.data.worlds else bpy.data.worlds[0]
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.86, 0.88, 0.90, 1.0)
        bg.inputs[1].default_value = 1.0


def render_to(path):
    """渲染单张预览，失败不阻断导出流程。"""
    if not path:
        return
    scene = bpy.context.scene
    os.makedirs(os.path.dirname(path), exist_ok=True)
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = path
    try:
        bpy.ops.render.render(write_still=True)
        print(f"[render] 预览图已输出：{path}")
    except Exception as exc:          # noqa: BLE001
        print(f"[render] 渲染失败（不影响模型导出）：{exc}")


def export_all(obj, out_dir, name_stem="panda_teacher"):
    """导出 .blend 与 .glb（含四段动作）。"""
    os.makedirs(out_dir, exist_ok=True)

    # 场景帧范围按最长动作设定，仅影响 .blend 内的播放条，不影响逐段导出
    scene = bpy.context.scene
    acts = [a for a in bpy.data.actions if a.name in ("idle", "talk", "point_board", "nod")]
    if acts:
        scene.frame_start = 1
        scene.frame_end = int(max(a.frame_range[1] for a in acts))

    blend_path = os.path.join(out_dir, name_stem + ".blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)
    print(f"[save] {blend_path}")

    glb_path = os.path.join(out_dir, name_stem + ".glb")
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    # 骨骼与网格一起导出，否则 Godot 里会丢蒙皮与动画
    arm = bpy.data.objects.get("PandaRig")
    if arm:
        arm.select_set(True)
    bpy.context.view_layer.objects.active = obj

    # 参数分两檔：先试完整参数，若当前 Blender 版本不认某个动画参数，
    # 退回到最小可用集合，保证导出不因参数名差异整体失败。
    full_kwargs = dict(
        filepath=glb_path,
        export_format="GLB",
        use_selection=True,
        export_apply=False,          # 保留形态键，不能 apply 修改器
        export_morph=True,
        export_skins=True,
        export_yup=True,
        export_animations=True,
        export_animation_mode="ACTIONS",   # 每个 Action 导成一段独立动画
        export_frame_range=False,          # 用各自动作自身的帧范围
        export_anim_slide_to_zero=True,    # 每段动画从 0 秒起，便于 Godot 循环
        export_bake_animation=False,       # 不烘焙，保留骨骼关键帧
    )
    minimal_kwargs = dict(
        filepath=glb_path,
        export_format="GLB",
        use_selection=True,
        export_apply=False,
        export_morph=True,
        export_skins=True,
        export_yup=True,
        export_animations=True,
    )
    try:
        bpy.ops.export_scene.gltf(**full_kwargs)
    except TypeError as exc:
        print(f"[export] 完整参数不被接受（{exc}），退回最小参数集")
        bpy.ops.export_scene.gltf(**minimal_kwargs)
    print(f"[export] {glb_path}")


# ---------------------------------------------------------------------------
# 6. 入口
# ---------------------------------------------------------------------------

def parse_args():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="//exports")
    parser.add_argument("--preview", default="//preview/panda_front.png")
    parser.add_argument("--viseme-preview", default="//preview/panda_viseme_C.png",
                        help="渲染一张开启口型 C 的对照图，用于验证形态键生效")
    parser.add_argument("--no-rig", action="store_true")
    parser.add_argument("--turntable", action="store_true",
                        help="额外渲染 3/4 侧、正侧、背面三张，用于确认模型是立体而非正面贴片")
    parser.add_argument("--anim-preview", action="store_true",
                        help="渲染指向板书与讲解两个动作的关键帧，用于核对动作方向")
    return parser.parse_args(argv)


def main():
    args = parse_args()

    clear_scene()
    parts = build_body()
    obj = join_and_apply(parts)
    build_viseme_shapes(obj)

    arm = None
    if not args.no_rig:
        arm = build_rig(obj)

    clips = build_animations(arm)

    setup_scene()

    # 第一张：静默姿态
    render_to(bpy.path.abspath(args.preview))

    # 第二张：把口型 C 拉到 1.0，直观验证形态键确实能驱动嘴部形变
    keys = obj.data.shape_keys
    if keys and "C" in keys.key_blocks and args.viseme_preview:
        keys.key_blocks["C"].value = 1.0
        render_to(bpy.path.abspath(args.viseme_preview))
        keys.key_blocks["C"].value = 0.0

    # 三视角：证明是立体低模而非正面贴片，同时给后续 .glb 的朝向核对留证据
    if args.turntable:
        out_dir = os.path.dirname(bpy.path.abspath(args.preview))
        for name, ang in (("panda_34.png", 38), ("panda_side.png", 90), ("panda_back.png", 180)):
            set_camera_orbit(ang)
            render_to(os.path.join(out_dir, name))
        set_camera_orbit(0)

    # 动作帧快照：抬手方向、低头角度这类问题看图最快
    if args.anim_preview and arm is not None:
        out_dir = os.path.dirname(bpy.path.abspath(args.preview))
        pose_snapshot(arm, clips, "point_board", 40,
                      os.path.join(out_dir, "panda_pose_point.png"))
        pose_snapshot(arm, clips, "point_board", 40,
                      os.path.join(out_dir, "panda_pose_point_side.png"), angle_deg=90)
        pose_snapshot(arm, clips, "talk", 36,
                      os.path.join(out_dir, "panda_pose_talk.png"))

    export_all(obj, bpy.path.abspath(args.out))

    print("[done] 熊猫老师模型生成完毕")
    print(f"       顶点数：{len(obj.data.vertices)}")
    print(f"       形态键：{len(obj.data.shape_keys.key_blocks) if obj.data.shape_keys else 0}")
    if obj.data.shape_keys:
        names = [k.name for k in obj.data.shape_keys.key_blocks]
        print(f"       键名：{names}")
    print(f"       动作：{[c.name for c in clips]}")


if __name__ == "__main__":
    main()
# -*- coding: utf-8 -*-
"""
verify_glb.py — 回读校验：把导出的 GLB 重新导入 Blender，检查结构是否完整。

目的是确认导出告警（"Mesh ... is not valid"）是否真的造成数据损坏，
而不是只看 Blender 的提示就下结论。

检查项：对象类型、三角面数、顶点数、形态键数量与名称、材质数、骨架与蒙皮、
       是否存在零面积面。
"""

import bpy
import sys
import os


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    if not argv:
        print("需要传入 GLB 路径")
        return
    glb_path = argv[0]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb_path)

    print("=" * 60)
    print(f"回读文件：{os.path.basename(glb_path)}")
    print(f"文件大小：{os.path.getsize(glb_path) / 1024:.1f} KB")
    print("=" * 60)

    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]

    for obj in meshes:
        me = obj.data
        zero_area = 0
        for poly in me.polygons:
            if poly.area < 1e-9:
                zero_area += 1

        print(f"对象：{obj.name}")
        print(f"  类型        ：{obj.type}")
        print(f"  顶点 / 三角面：{len(me.vertices)} / {len(me.polygons)}")
        print(f"  材质        ：{[s.material.name for s in obj.material_slots if s.material]}")
        if me.shape_keys:
            names = [k.name for k in me.shape_keys.key_blocks]
            print(f"  形态键({len(names)}) ：{names}")
        else:
            print("  形态键      ：无")
        print(f"  零面积面    ：{zero_area}")
        print(f"  修改器      ：{[m.type for m in obj.modifiers]}")
        print(f"  顶点组      ：{len(obj.vertex_groups)}")

    for arm in arms:
        print(f"骨架：{arm.name}｜骨骼数：{len(arm.data.bones)}")
        print(f"  骨骼名：{[b.name for b in arm.data.bones]}")

    total_verts = sum(len(o.data.vertices) for o in meshes)
    print("-" * 60)
    print(f"合计网格 {len(meshes)} 个｜骨架 {len(arms)} 个｜顶点总数 {total_verts}")
    print("=" * 60)


if __name__ == "__main__":
    main()
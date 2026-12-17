# -*- coding: utf-8 -*-
"""
probe_mesh_valid.py — 复现 glTF 导出器对网格的校验，定位 "not valid" 的真实原因。

导出器内部大致做的是：
    me = obj.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)
    if me.validate(): warning(...)
本脚本用同样的调用拿到副本网格，并用 verbose=True 让 validate 打印它到底
在修复什么（重复点、孤立顶点、越界索引、自交边等）。
"""

import bpy
import sys


def main():
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    blend = argv[0] if argv else ""
    if blend:
        bpy.ops.wm.open_mainfile(filepath=blend)

    obj = bpy.data.objects.get("PandaTeacher")
    if obj is None:
        print("找不到 PandaTeacher 对象")
        return

    dg = bpy.context.evaluated_depsgraph_get()

    print("--- 静止网格本体 ---")
    print(f"顶点 {len(obj.data.vertices)} / 边 {len(obj.data.edges)} / 面 {len(obj.data.polygons)}")
    free_verts = [v.index for v in obj.data.vertices if not any(v.index in e.vertices for e in obj.data.edges)]
    print(f"孤立顶点：{len(free_verts)}")
    print(f"材质槽数：{len(obj.material_slots)}")
    print(f"面材质索引范围：{min((p.material_index for p in obj.data.polygons), default=-1)}"
          f" ~ {max((p.material_index for p in obj.data.polygons), default=-1)}")
    print(f"顶点组数：{len(obj.vertex_groups)}")

    print("--- 导出器同款副本网格 validate ---")
    me = obj.to_mesh(preserve_all_data_layers=True, depsgraph=dg)
    fixed = me.validate(verbose=True)
    print(f"validate 返回值（True 表示有修复）：{fixed}")
    obj.to_mesh_clear()

    print("--- 副本网格再 validate 一次（幂等性检查）---")
    me2 = obj.to_mesh(preserve_all_data_layers=True, depsgraph=dg)
    print(f"第二次：{me2.validate(verbose=False)}")
    obj.to_mesh_clear()


if __name__ == "__main__":
    main()
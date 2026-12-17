"""生成 repo-kp-mcp 的测试 fixture（data root 形态）。

fixture 就是一棵合法的"数据根"：<fixture>/kpo/acc/{index.json, kp-*.json}，
可选 <fixture>/formulas/registry.json。CLI 用 BOARDCRAFT_DATA_ROOT 指过来。

重跑：python tests/make_fixtures.py [--out tests/fixtures]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

def node(kp_id, title, prereq=None, types=None, formulas=None, status="draft",
         reviewer=None, source_refs="default", golden=None, def_text=None):
    n = {
        "schema_version": "1.0.0",
        "kp_id": kp_id,
        "subject": kp_id.split("-")[1],
        "title": title,
        "level": 2,
        "prereq": prereq or [],
        "types": types or ["single_choice", "judgment"],
        "def": def_text or f"【待校】fixture 定义：{title}。用于门禁自测，不是真实考点内容。",
        "formulas": formulas or [],
        "common_errors": [],
        "source_refs": (
            [{"doc": "CPA《会计》教材·第一章", "clause": "第一节", "edition": "待核", "verified": False}]
            if source_refs == "default" else source_refs
        ),
        "render_hints": {"layout": "table", "needs_animation": False},
        "golden_set_id": golden,
        "status": status,
        "rev": 1,
        "reviewer": reviewer,
        "notes": "fixture：T801 门禁自测",
    }
    return n


def write(root: Path, nodes, edges, formulas=None, chapters=None):
    d = root / "kpo" / "acc"
    d.mkdir(parents=True, exist_ok=True)
    chs = chapters or [{"chapter": 1, "title": "fixture 章", "kp_ids": [n["kp_id"] for n in nodes]}]
    index = {"schema_version": "1.0.0", "subject": "acc", "chapters": chs, "edges": edges}
    (d / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for n in nodes:
        (d / f"{n['kp_id']}.json").write_text(
            json.dumps(n, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if formulas is not None:
        f = root / "formulas"
        f.mkdir(parents=True, exist_ok=True)
        (f / "registry.json").write_text(
            json.dumps({"schema_version": "1.0.0", "formulas": formulas}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")


def build(out: Path):
    # 1) 正例：3 个考点，链式前置，索引与 prereq 完全一致
    n1 = node("kp-acc-01-01", "fixture 根考点")
    n2 = node("kp-acc-01-02", "fixture 第二考点", prereq=["kp-acc-01-01"])
    n3 = node("kp-acc-01-03", "fixture 第三考点", prereq=["kp-acc-01-02"])
    write(out / "ok-3kp", [n1, n2, n3],
          [{"from": "kp-acc-01-01", "to": "kp-acc-01-02"},
           {"from": "kp-acc-01-02", "to": "kp-acc-01-03"}])

    # 2) 负例：前置成环（A→B→A），索引 edges 与 prereq 保持一致，确保只触发 KP-01
    a = node("kp-acc-01-01", "环上考点 A", prereq=["kp-acc-01-02"])
    b = node("kp-acc-01-02", "环上考点 B", prereq=["kp-acc-01-01"])
    write(out / "cycle", [a, b],
          [{"from": "kp-acc-01-02", "to": "kp-acc-01-01"},
           {"from": "kp-acc-01-01", "to": "kp-acc-01-02"}])

    # 3) 负例：formula_id 未在注册表登记
    c = node("kp-acc-01-01", "引用未登记公式", types=["calculation"],
             formulas=["acc-not-registered"])
    write(out / "bad-formula", [c], [],
          formulas=[{"schema_version": "1.0.0", "formula_id": "acc-something-else",
                     "kp_ids": ["kp-acc-01-01"], "expr": "1 + 1",
                     "inputs": {}, "citation": "fixture"}] )

    # 4) 负例：reviewed 但 source_refs 为空且无 reviewer
    d = node("kp-acc-01-01", "已复核却无出处", status="reviewed", reviewer=None,
             source_refs=[])
    write(out / "empty-source", [d], [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "fixtures"))
    a = ap.parse_args()
    build(Path(a.out))
    print(f"fixtures 已生成：{a.out}")


if __name__ == "__main__":
    main()

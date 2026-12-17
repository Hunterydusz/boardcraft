"""资产清单与重叠检测（零依赖）—— 回答「技能与 scripts 有没有重复」。

四类资产：
  A. MCP 技能包   <Agent>/skills/repo-*-mcp/skill.json        （传输契约：给 Hermes 调）
  B. 技能资产卡   <生产>/skills/<cat>/skill_*/skill.json      （能力契约：做什么/不许做什么/怎么评）
  C. 生产脚本     <生产>/scripts/*.py                         （唯一实现）
  D. 仓级脚本     <Agent>/scripts/*                          （门禁与运维，不写业务）

用法：
    python scripts/inventory-assets.py            # 自动定位：./production 或 ../BoardCraft-V4
    python scripts/inventory-assets.py --json     # 机读输出
退出码：0 无重叠告警；1 有重叠告警（可挂门禁）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

AGENT = Path(__file__).resolve().parents[1]


def find_production() -> Path:
    """生产线根：仓内 production/ 优先，其次同级 BoardCraft-V4（整合前）。"""
    for cand in (AGENT / "production", AGENT.parent / "BoardCraft-V4"):
        if (cand / "scripts" / "boardcraft.py").is_file():
            return cand
    raise SystemExit("找不到生产线：既没有 production/scripts/boardcraft.py，也没有 ../BoardCraft-V4")


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def scan_mcp(agent: Path):
    out = []
    for d in sorted((agent / "skills").iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        sj = d / "skill.json"
        if not sj.exists():
            out.append({"dir": d.name, "error": "缺 skill.json"})
            continue
        j = load(sj)
        out.append({
            "dir": d.name,
            "name": j.get("name"),
            "tools": [t.get("name") for t in (j.get("tools") or [])],
            "impl": j.get("impl"),          # 约定字段：指回生产实现（当前多数未填）
        })
    return out


def scan_cards(prod: Path):
    out = []
    for cat in sorted((prod / "skills").iterdir()):
        if not cat.is_dir() or cat.name.startswith("_"):
            continue
        for sk in sorted(cat.iterdir()):
            sj = sk / "skill.json"
            if not sj.is_file():
                continue
            j = load(sj)
            ep = (j.get("entrypoint") or {})
            out.append({
                "path": f"skills/{cat.name}/{sk.name}",
                "skill_id": j.get("skill_id"),
                "category": cat.name,
                "module": ep.get("module"),
                "function": ep.get("function"),
                "cli": ep.get("cli"),
                "status": j.get("status"),
            })
    return out


def scan_scripts(prod: Path):
    return sorted(p.name for p in (prod / "scripts").glob("*.py"))


def board_shapes(prod: Path):
    """实测 board.json 的结构：V4 母版（meta/slides）还是 Agent 契约（frames/kp_ids）。"""
    stats = {"total": 0, "meta_slides": 0, "frames": 0, "has_kp_ids": 0, "has_calc": 0}
    for p in (prod / "boards").rglob("*.json"):
        try:
            j = load(p)
        except Exception:
            continue
        if not isinstance(j, dict):
            continue
        stats["total"] += 1
        if "meta" in j and "slides" in j:
            stats["meta_slides"] += 1
        if "frames" in j:
            stats["frames"] += 1
        if j.get("kp_ids") or (j.get("meta") or {}).get("kp_ids"):
            stats["has_kp_ids"] += 1
        if '"calc"' in p.read_text(encoding="utf-8", errors="replace"):
            stats["has_calc"] += 1
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    prod = find_production()
    mcp = scan_mcp(AGENT)
    cards = scan_cards(prod)
    scripts = scan_scripts(prod)
    shapes = board_shapes(prod)

    referenced = {c["module"].split("/")[-1] for c in cards if c.get("module")}
    unreferenced = [s for s in scripts if s not in referenced and s not in {
        # 库/工具，本来就不对应技能卡
        "common.py", "config.py", "deps.py", "llm_client.py", "ir.py", "parsers.py",
        "mp3_duration.py", "textmetrics.py", "bc_entry.py", "build_bc.py",
        "check_all.py", "run_tests.py", "skill_check.py", "license-check.ps1",
        "seed_samples.py", "boardcraft.py",
    }]

    report = {
        "production_root": str(prod),
        "mcp_packages": mcp,
        "skill_cards": cards,
        "scripts": {"count": len(scripts), "referenced_by_cards": sorted(referenced),
                    "unreferenced": unreferenced},
        "board_json": shapes,
    }

    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"生产线根：{prod}")
        print(f"\n[A] MCP 技能包 {len(mcp)} 个")
        for m in mcp:
            print(f"    {m.get('dir'):18s} tools={len(m.get('tools') or [])}  impl={m.get('impl')}")
        print(f"\n[B] 技能资产卡 {len(cards)} 个")
        for c in cards:
            print(f"    {c['skill_id']:26s} -> {c['module']}:{c['function']}")
        print(f"\n[C] 生产脚本 {len(scripts)} 个；被技能卡引用 {len(referenced)} 个；无卡覆盖 {len(unreferenced)} 个")
        print("    无卡覆盖：" + (", ".join(unreferenced) if unreferenced else "（无）"))
        print(f"\n[D] board.json 结构实测：共 {shapes['total']} 份")
        print(f"    meta+slides（V4 母版）{shapes['meta_slides']} 份")
        print(f"    frames（Agent 契约）  {shapes['frames']} 份")
        print(f"    带 kp_ids {shapes['has_kp_ids']} 份；带 calc 块 {shapes['has_calc']} 份")

    warn = []
    if shapes["meta_slides"] and shapes["frames"]:
        warn.append("board.json 存在两套结构（meta/slides 与 frames）——同一文件名、互不兼容")
    if card_modules := [c for c in cards if c.get("module")]:
        dup = {}
        for c in card_modules:
            dup.setdefault(c["module"], []).append(c["skill_id"])
        for mod, ids in dup.items():
            if len(ids) > 1:
                warn.append(f"同一实现被多张技能卡指向：{mod} <- {ids}")

    if shapes["total"] and shapes["has_kp_ids"] == 0:
        # 已知现状，不是错误：属 BC-DEC-ORC-005 §3.4 / T811 的待办，不阻断门禁
        print("\n[INFO] 生产库没有一份 board.json 带 kp_ids —— KML 覆盖门禁（KML-G3）"
              "当前无从判定，待 T811 回填 meta.schema_version/kp_ids 后生效")

    if warn:
        print("\n[WARN]")
        for w in warn:
            print(f"    ! {w}")
        return 1
    print("\n[OK] 四类资产无结构重叠")
    return 0


if __name__ == "__main__":
    sys.exit(main())

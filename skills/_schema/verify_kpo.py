"""KPO 骨架自检（零第三方依赖）—— **历史产物，已不是门禁入口（2026-12-17 起）**。

T801 已交付 `skills/repo-kp-mcp/src/kp_mcp/validate.py`（同一组规则 + 结构层 `S00x` + 细分子码），
KML-G1 的唯一入口是 `pwsh -File skills\\repo-kp-mcp\\tasks.ps1 gate`。
本脚本保留仅供追溯与手工抽查，**不得**再挂 CI、也不得被新代码 import——两套校验并存会漂移。

用法：
    python skills/_schema/verify_kpo.py data/kpo/acc
    python skills/_schema/verify_kpo.py data/kpo/acc --quiet

退出码：0 全部通过；1 存在 ERROR。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

KP_ID_RE = re.compile(r"^kp-(acc|aud|fm|eco|tax|str)-(\d{2})-(\d{2})$")
FORMULA_ID_RE = re.compile(r"^[a-z]{2,3}-[a-z0-9]+(-[a-z0-9]+)*$")
GOLDEN_RE = re.compile(r"^gs-(acc|aud|fm|eco|tax|str)-\d{2}-\d{2}-v\d+$")

REQUIRED = {
    "schema_version", "kp_id", "subject", "title", "level", "prereq",
    "types", "def", "formulas", "common_errors", "source_refs",
    "render_hints", "golden_set_id", "status", "rev",
}
ALLOWED = REQUIRED | {"reviewer", "notes", "provisional"}
TYPES = {"single_choice", "multiple_choice", "calculation", "judgment", "short_answer", "comprehensive"}
# provisional = 暂认放行（BC-DEC-KML-004），与 repo-kp-mcp 的 validate.py 保持同一口径。
# 本脚本已不是门禁入口，但口径相反会误导追溯，故同步维护。
STATUS = {"draft", "provisional", "reviewed", "frozen"}
LAYOUTS = {"one_axis_six_col", "table", "formula_block", "flow", "none"}

report: list[tuple[str, str, str]] = []


def err(code: str, where: str, msg: str) -> None:
    report.append(("ERROR", f"{code} {where}", msg))


def warn(code: str, where: str, msg: str) -> None:
    report.append(("WARN", f"{code} {where}", msg))


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        err("JSON", path.name, f"解析失败：{exc}")
        return None


def check_node(path: Path, node: dict) -> None:
    where = path.name
    missing = REQUIRED - node.keys()
    if missing:
        err("S001", where, f"缺必需字段：{sorted(missing)}")
        return
    extra = node.keys() - ALLOWED
    if extra:
        err("S002", where, f"存在未定义字段：{sorted(extra)}")

    m = KP_ID_RE.match(node["kp_id"])
    if not m:
        err("KP-00", where, f"kp_id 格式非法：{node['kp_id']}")
        return
    if node["kp_id"] + ".json" != path.name:
        err("KP-00b", where, "kp_id 与文件名不一致")
    if m.group(1) != node["subject"]:  # KP-06
        err("KP-06", where, f"subject={node['subject']} 与 kp_id 科目短码 {m.group(1)} 不一致")

    if node["schema_version"] != "1.0.0":
        err("S003", where, f"schema_version 非 1.0.0：{node['schema_version']}")
    if not isinstance(node["title"], str) or not 2 <= len(node["title"]) <= 60:
        err("S004", where, "title 长度须在 2–60")
    if node["level"] not in (1, 2, 3, 4):
        err("S005", where, f"level 越界：{node['level']}")
    if node["status"] not in STATUS:
        err("KP-03a", where, f"status 非法：{node['status']}")
    if node["status"] == "draft" and not node["def"].startswith("【待校】"):
        warn("DOC-01", where, "draft 状态的定义未以【待校】开头，容易被误当成已核表述")

    if not node["types"]:
        err("S006", where, "types 不得为空")
    for t in node["types"]:
        if t not in TYPES:
            err("S006b", where, f"未定义题型：{t}")

    if "calculation" in node["types"] and not node["formulas"]:  # KP-02
        err("KP-02", where, "声明了 calculation 但 formulas 为空")
    for f in node["formulas"]:
        if not FORMULA_ID_RE.match(f):
            err("KP-02b", where, f"formula_id 格式非法：{f}")

    for ce in node["common_errors"]:
        if set(ce) != {"code", "desc", "weight"}:
            err("S007", where, f"common_errors 字段应为 code/desc/weight：{ce}")
        elif ce["weight"] == 0:
            warn("KP-08", where, f"错因 {ce['code']} 权重为 0，无统计时须为 null")

    if node["status"] in ("reviewed", "frozen"):  # KP-03
        if not node["source_refs"]:
            err("KP-03", where, "reviewed/frozen 必须有 source_refs")
        if not node.get("reviewer"):
            err("KP-03c", where, "reviewed/frozen 必须有 reviewer")
        for ref in node["source_refs"]:
            if not ref.get("verified"):
                err("KP-03d", where, f"来源未核实：{ref.get('doc')} {ref.get('clause')}")
    if node["status"] == "provisional":  # KP-03e/f/g 暂认
        pv = node.get("provisional")
        if not isinstance(pv, dict):
            err("KP-03e", where, "provisional 状态必须有 provisional 块")
        else:
            for k in ("decided_by", "decided_at", "ticket"):
                if not str(pv.get(k) or "").strip():
                    err("KP-03e", where, f"provisional.{k} 为空")
        if str(node.get("reviewer") or "").strip():
            err("KP-03f", where, "provisional 条目不得有 reviewer（暂认不是签字）")
        if not node["source_refs"]:
            err("KP-03", where, "provisional 必须有 source_refs")
        if str(node.get("def") or "").startswith("【待校】"):
            err("KP-03g", where, "provisional 的定义不得仍是【待校】占位")
    if node["status"] == "frozen" and not node["golden_set_id"]:
        err("KP-03b", where, "frozen 必须有 golden_set_id")
    if node["golden_set_id"] and not GOLDEN_RE.match(node["golden_set_id"]):
        err("S008", where, f"golden_set_id 格式非法：{node['golden_set_id']}")

    rh = node["render_hints"]
    if "layout" not in rh or rh["layout"] not in LAYOUTS:
        err("S009", where, f"render_hints.layout 非法：{rh.get('layout')}")


def check_index(index: dict, nodes: dict[str, dict]) -> None:
    subject = index["subject"]
    declared: list[str] = []
    for ch in index["chapters"]:
        for kid in ch["kp_ids"]:
            declared.append(kid)
            m = KP_ID_RE.match(kid)
            if not m:
                err("KP-07a", "index.json", f"章节 {ch['chapter']} 内 kp_id 非法：{kid}")
                continue
            if m.group(1) != subject:
                err("KP-07b", "index.json", f"{kid} 科目与索引 subject={subject} 不一致")
            if kid not in nodes:
                err("KP-07c", "index.json", f"索引引用的 {kid} 在磁盘上不存在")
    dupes = {k for k in declared if declared.count(k) > 1}
    if dupes:
        err("KP-07d", "index.json", f"重复登记：{sorted(dupes)}")

    missing = set(nodes) - set(declared)
    if missing:
        err("KP-07e", "index.json", f"节点未登记进索引：{sorted(missing)}")

    edge_set = {(e["from"], e["to"]) for e in index.get("edges", [])}
    prereq_set = {(p, k) for k, n in nodes.items() for p in n["prereq"]}
    if edge_set != prereq_set:
        err("KP-07f", "index.json",
            f"edges 与节点 prereq 不一致；仅索引有 {sorted(edge_set - prereq_set)}，"
            f"仅节点有 {sorted(prereq_set - edge_set)}")

    for e in index.get("edges", []):
        for end in (e["from"], e["to"]):
            if end not in nodes:
                err("KP-01a", "index.json", f"前置边引用了不存在的考点：{end}")
            elif nodes[end]["subject"] != subject:  # KP-01b
                err("KP-01b", "index.json", f"前置边跨科：{end}")

    # KP-01：环检测（DFS）
    graph: dict[str, list[str]] = {k: [] for k in nodes}
    for a, b in edge_set:
        graph.setdefault(b, []).append(a)
    color = {k: 0 for k in graph}

    def dfs(u: str, stack: list[str]) -> bool:
        color[u] = 1
        stack.append(u)
        for v in graph.get(u, []):
            if v not in color:
                continue
            if color[v] == 1:
                cyc = stack[stack.index(v):] + [v]
                err("KP-01", "index.json", "前置依赖成环：" + " → ".join(cyc))
                return True
            if color[v] == 0 and dfs(v, stack):
                return True
        stack.pop()
        color[u] = 2
        return False

    for k in list(graph):
        if color[k] == 0:
            dfs(k, [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", help="科目目录，如 data/kpo/acc")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"ERROR 目录不存在：{root}")
        return 1

    index_path = root / "index.json"
    if not index_path.is_file():
        print(f"ERROR 缺索引文件：{index_path}")
        return 1

    index = load(index_path)
    nodes: dict[str, dict] = {}
    for path in sorted(root.glob("kp-*.json")):
        node = load(path)
        if node is None:
            continue
        check_node(path, node)
        if "kp_id" in node:
            if node["kp_id"] in nodes:
                err("S010", path.name, f"kp_id 重复：{node['kp_id']}")
            nodes[node["kp_id"]] = node

    if index:
        check_index(index, nodes)

    errors = [r for r in report if r[0] == "ERROR"]
    warns = [r for r in report if r[0] == "WARN"]
    if not args.quiet:
        for level, code, msg in report:
            print(f"{level:5} {code:12} {msg}")
    print(f"\n[{root}] 考点 {len(nodes)} 个 · ERROR {len(errors)} · WARN {len(warns)}")
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())

"""KP-01–KP-08 入库校验（零依赖）。

从过渡脚本 `skills/_schema/verify_kpo.py` 迁入并收口为返回值结构，供 MCP 工具与
CLI 共用。编号与 KML §4.3 一致，不新造体系。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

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
# provisional = 暂认放行（BC-DEC-KML-005）：机器初校通过、业主决定先不阻挡开发，
# **未经人工核过**。它不等于 reviewed，不得据以冻结、不得出现在对外交付声明里。
# 加它是因为原来的三态逼着人"要么全签要么全线停"，而现实是签字要排期。
STATUS = {"draft", "provisional", "reviewed", "frozen"}
LAYOUTS = {"one_axis_six_col", "table", "formula_block", "flow", "none"}

SEVERITY = {  # 哪些编号是阻断级（与 KML §4.3 一致：KP-04 / KP-08 只告警）
    "KP-04": "warning",
    "KP-08": "warning",
}


class Report:
    def __init__(self) -> None:
        self.items: List[Dict[str, str]] = []

    def add(self, code: str, where: str, message: str, hint: str = "") -> None:
        severity = SEVERITY.get(code, "error")
        self.items.append({
            "code": code,
            "severity": severity,
            "where": where,
            "message": message,
            "hint": hint,
        })

    @property
    def ok(self) -> bool:
        return not any(i["severity"] == "error" for i in self.items)

    def counts(self) -> Dict[str, int]:
        return {
            "errors": sum(1 for i in self.items if i["severity"] == "error"),
            "warnings": sum(1 for i in self.items if i["severity"] == "warning"),
        }

    def sorted_items(self) -> List[Dict[str, str]]:
        return sorted(self.items, key=lambda i: (i["code"], i["where"], i["message"]))


def check_node(node: Dict[str, Any], filename: str, formula_ids: set, rep: Report) -> None:
    where = filename

    # ---- 结构层：必填 / 未定义字段 ----
    missing = sorted(REQUIRED - node.keys())
    if missing:
        rep.add("S001", where, f"缺必需字段：{missing}", "按 KpNode schema 1.0.0 补齐")
        return
    extra = sorted(node.keys() - ALLOWED)
    if extra:
        rep.add("S002", where, f"存在未定义字段：{extra}", "additionalProperties=false，防止私下加字段绕门禁")

    m = KP_ID_RE.match(str(node["kp_id"]))
    if not m:
        rep.add("S000", where, f"kp_id 格式非法：{node['kp_id']}", "形如 kp-acc-01-02")
        return
    if f"{node['kp_id']}.json" != filename:
        rep.add("KP-06b", where, "kp_id 与文件名不一致", "文件名必须是 <kp_id>.json")
    if m.group(1) != node["subject"]:  # KP-06
        rep.add("KP-06", where, f"subject={node['subject']} 与 kp_id 科目段 {m.group(1)} 不一致")

    if node["schema_version"] != "1.0.0":
        rep.add("S003", where, f"schema_version 非 1.0.0：{node['schema_version']}")
    if not isinstance(node["title"], str) or not 2 <= len(node["title"]) <= 60:
        rep.add("S004", where, "title 长度须在 2–60")
    if node["level"] not in (1, 2, 3, 4):
        rep.add("S005", where, f"level 越界：{node['level']}")
    if node["status"] not in STATUS:
        rep.add("KP-03a", where, f"status 非法：{node['status']}")
    if node["status"] == "draft" and not str(node["def"]).startswith("【待校】"):
        rep.add("DOC-01", where, "draft 的定义未以【待校】开头，容易被误当成已核表述",
                "draft 期一律以【待校】开头")
    if isinstance(node["def"], str) and len(node["def"]) < 10:
        rep.add("S004b", where, "def 过短（<10 字）")

    # ---- 题型 ----
    if not node["types"]:
        rep.add("S006", where, "types 不得为空")
    for t in node["types"]:
        if t not in TYPES:
            rep.add("S006b", where, f"未定义题型：{t}")

    # ---- KP-02 公式 ----
    if "calculation" in node["types"] and not node["formulas"]:
        rep.add("KP-02", where, "声明了 calculation 但 formulas 为空", "要么补公式，要么去掉 calculation 题型")
    for f in node["formulas"]:
        if not FORMULA_ID_RE.match(str(f)):
            rep.add("KP-02b", where, f"formula_id 格式非法：{f}", "形如 acc-deferred-tax")
        elif f not in formula_ids:
            rep.add("KP-02c", where, f"formula_id 未在注册表登记：{f}",
                    "先在 {{data_root}}/formulas/registry.json 登记（T804）")

    # ---- KP-08 错因权重 ----
    for ce in node["common_errors"]:
        if set(ce) != {"code", "desc", "weight"}:
            rep.add("S007", where, f"common_errors 字段应为 code/desc/weight：{ce}")
        elif ce["weight"] == 0:
            rep.add("KP-08", where, f"错因 {ce['code']} 权重为 0", "无统计时须为 null，不得填 0")

    # ---- KP-03 状态门槛 ----
    if node["status"] in ("reviewed", "frozen"):
        if not node["source_refs"]:
            rep.add("KP-03", where, "reviewed/frozen 必须有 source_refs", "无出处的考点不得进入 reviewed")
        if not node.get("reviewer"):
            rep.add("KP-03c", where, "reviewed/frozen 必须有 reviewer")
        for ref in node["source_refs"]:
            if not ref.get("verified"):
                rep.add("KP-03d", where, f"来源未核实：{ref.get('doc')} {ref.get('clause')}")
    # ---- KP-03e/f/g 暂认（provisional）的四条硬约束 ----
    # 核心是第 2 条：暂认条目**不许**有 reviewer。暂认是「先不做人工核」的书面记录，
    # 一旦挂上人名，下游就再也分不清"人核过"和"人同意先不核"了。
    if node["status"] == "provisional":
        pv = node.get("provisional")
        if not isinstance(pv, dict):
            rep.add("KP-03e", where, "provisional 状态必须有 provisional 块",
                    '形如 {"decided_by": 决策人, "decided_at": "YYYY-MM-DD", "ticket": "T802"}')
        else:
            for k in ("decided_by", "decided_at", "ticket"):
                if not str(pv.get(k) or "").strip():
                    rep.add("KP-03e", where, f"provisional.{k} 为空")
        if str(node.get("reviewer") or "").strip():
            rep.add("KP-03f", where, "provisional 条目不得有 reviewer（暂认不是签字）",
                    "人工核过后才写 reviewer 并转 reviewed")
        if not node["source_refs"]:
            rep.add("KP-03", where, "provisional 必须有 source_refs", "暂认也不接受无出处")
        if str(node.get("def") or "").startswith("【待校】"):
            rep.add("KP-03g", where, "provisional 的定义不得仍是【待校】占位",
                    "暂认的前提是已有成稿定义，只是没人核")
    if node["status"] == "frozen" and not node["golden_set_id"]:
        rep.add("KP-03b", where, "frozen 必须有 golden_set_id")
    if node["golden_set_id"] and not GOLDEN_RE.match(str(node["golden_set_id"])):
        rep.add("S008", where, f"golden_set_id 格式非法：{node['golden_set_id']}")

    rh = node["render_hints"]
    if not isinstance(rh, dict) or rh.get("layout") not in LAYOUTS:
        rep.add("S009", where, f"render_hints.layout 非法：{rh.get('layout') if isinstance(rh, dict) else rh}")

    # ---- 前置：存在性与同科 ----
    for p in node["prereq"]:
        pm = KP_ID_RE.match(str(p))
        if not pm:
            rep.add("KP-01c", where, f"prereq 格式非法：{p}")
        elif pm.group(1) != node["subject"]:
            rep.add("KP-01b", where, f"prereq 跨科：{p}")


def find_cycle(nodes: Dict[str, Dict[str, Any]]) -> Optional[List[str]]:
    """返回第一个环的路径（含首尾重复），无环返回 None。"""
    graph: Dict[str, List[str]] = {}
    for kp, n in nodes.items():
        for p in n.get("prereq", []) or []:
            graph.setdefault(kp, []).append(p)
    color: Dict[str, int] = {k: 0 for k in nodes}
    path: List[str] = []
    found: List[str] = []

    def dfs(u: str) -> bool:
        color[u] = 1
        path.append(u)
        for v in graph.get(u, []):
            if v not in color:      # 指向库外节点，先由 KP-01a 报
                continue
            if color[v] == 1:
                found.extend(path[path.index(v):] + [v])
                return True
            if color[v] == 0 and dfs(v):
                return True
        path.pop()
        color[u] = 2
        return False

    for k in sorted(nodes):
        if color[k] == 0 and dfs(k):
            return found
    return None


def check_index(index: Dict[str, Any], nodes: Dict[str, Dict[str, Any]], rep: Report) -> None:
    subject = index.get("subject")
    declared: List[str] = []
    for ch in index.get("chapters", []):
        for kid in ch.get("kp_ids", []):
            declared.append(kid)
            m = KP_ID_RE.match(str(kid))
            if not m:
                rep.add("KP-07a", "index.json", f"章节 {ch.get('chapter')} 内 kp_id 非法：{kid}")
                continue
            if m.group(1) != subject:
                rep.add("KP-07b", "index.json", f"{kid} 科目与 subject={subject} 不一致")
            if kid not in nodes:
                rep.add("KP-07c", "index.json", f"索引引用的 {kid} 在磁盘上不存在")
    dupes = sorted({k for k in declared if declared.count(k) > 1})
    if dupes:
        rep.add("KP-07d", "index.json", f"重复登记：{dupes}")

    missing = sorted(set(nodes) - set(declared))
    if missing:
        rep.add("KP-07e", "index.json", f"节点未登记进索引：{missing}")

    # KP-07f：edges ↔ prereq 完全相等
    edge_set = {(e.get("from"), e.get("to")) for e in index.get("edges", [])}
    prereq_set = {(p, k) for k, n in nodes.items() for p in (n.get("prereq") or [])}
    if edge_set != prereq_set:
        rep.add("KP-07f", "index.json",
                f"edges 与节点 prereq 不一致；仅索引有 {sorted(edge_set - prereq_set)}，"
                f"仅节点有 {sorted(prereq_set - edge_set)}")

    for e in index.get("edges", []):
        for end in (e.get("from"), e.get("to")):
            if end not in nodes:
                rep.add("KP-01a", "index.json", f"前置边引用了不存在的考点：{end}")
            elif end and KP_ID_RE.match(end) and KP_ID_RE.match(end).group(1) != subject:
                rep.add("KP-01b", "index.json", f"前置边跨科：{end}")

    # KP-01：环（须报出具体路径）
    cycle = find_cycle(nodes)
    if cycle:
        rep.add("KP-01", "index.json", "前置依赖成环：" + " → ".join(cycle),
                "删掉环上任一条前置边；环路径已给出，不用再手工找")

    # KP-04：章节内序号连续（只告警）
    for ch in index.get("chapters", []):
        seqs = []
        for kid in ch.get("kp_ids", []):
            m = KP_ID_RE.match(str(kid))
            if m and m.group(2) == f"{int(ch.get('chapter', 0)):02d}":
                seqs.append(int(m.group(3)))
        if seqs and sorted(seqs) != list(range(min(seqs), min(seqs) + len(seqs))):
            rep.add("KP-04", f"index.json#ch{ch.get('chapter')}", f"章节内序号不连续：{sorted(seqs)}")


def validate_subject(index: Dict[str, Any], nodes: Dict[str, Dict[str, Any]],
                     formula_ids: set) -> Report:
    rep = Report()
    for kp_id in sorted(nodes):
        check_node(nodes[kp_id], f"{kp_id}.json", formula_ids, rep)
    check_index(index, nodes, rep)
    return rep

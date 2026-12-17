"""四个工具的落地实现：tree / get / coverage / validate。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .store import StoreError, load_formula_ids, load_subject, list_subjects
from .validate import validate_subject


def _err(code: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "error_code": code, "message": message}


def kp_get_tree(subject: str, include_status: bool = False) -> Dict[str, Any]:
    if not isinstance(subject, str) or not subject:
        return _err("E_INPUT", "subject 必填")
    try:
        index, nodes = load_subject(subject)
    except StoreError as e:
        return _err(e.code, e.message)

    chapters = []
    for ch in index.get("chapters", []):
        entry = {
            "chapter": ch.get("chapter"),
            "title": ch.get("title"),
            "kp_ids": list(ch.get("kp_ids", [])),
        }
        if include_status:
            entry["status"] = {kid: nodes.get(kid, {}).get("status", "missing")
                               for kid in entry["kp_ids"]}
        chapters.append(entry)

    by_status: Dict[str, int] = {}
    for n in nodes.values():
        by_status[n.get("status", "unknown")] = by_status.get(n.get("status", "unknown"), 0) + 1

    return {
        "ok": True,
        "subject": subject,
        "schema_version": index.get("schema_version"),
        "chapters": chapters,
        "stats": {
            "chapters": len(chapters),
            "kps": len(nodes),
            "edges": len(index.get("edges", [])),
            "by_status": by_status,
            "available_subjects": list_subjects(),
        },
    }


def kp_get(kp_id: str) -> Dict[str, Any]:
    if not isinstance(kp_id, str) or not kp_id:
        return _err("E_INPUT", "kp_id 必填")
    parts = kp_id.split("-")
    if len(parts) != 4 or parts[0] != "kp":
        return _err("E_INPUT", f"kp_id 格式非法：{kp_id}（形如 kp-acc-01-02）")
    subject = parts[1]
    try:
        _index, nodes = load_subject(subject)
    except StoreError as e:
        return _err(e.code, e.message)

    node = nodes.get(kp_id)
    if node is None:
        near = sorted(k for k in nodes if k.startswith(f"kp-{subject}-{parts[2]}-"))
        return _err("E_NOTFOUND", f"考点不存在：{kp_id}" + (f"；同章有 {near}" if near else ""))
    return {"ok": True, "node": node}


def kp_coverage(kp_ids: List[str], board_json: str = "") -> Dict[str, Any]:
    """核算覆盖：考点是否在库、状态分布、板书覆盖与 calc 比例（KML-G3）。"""
    if not isinstance(kp_ids, list) or not kp_ids:
        return _err("E_INPUT", "kp_ids 必须是非空数组")

    subjects = sorted({k.split("-")[1] for k in kp_ids if isinstance(k, str) and k.count("-") == 3})
    nodes: Dict[str, Dict[str, Any]] = {}
    for s in subjects:
        try:
            _index, part = load_subject(s)
        except StoreError as e:
            return _err(e.code, e.message)
        nodes.update(part)

    missing = [k for k in kp_ids if k not in nodes]
    found = [k for k in kp_ids if k in nodes]
    by_status: Dict[str, int] = {}
    for k in found:
        st = nodes[k].get("status", "unknown")
        by_status[st] = by_status.get(st, 0) + 1

    out: Dict[str, Any] = {
        "ok": not missing,
        "requested": len(kp_ids),
        "found": len(found),
        "missing": missing,
        "coverage": round(len(found) / len(kp_ids), 4),
        "by_status": by_status,
    }
    if missing:
        out["error_code"] = "E_NOTFOUND"
        out["message"] = f"{len(missing)} 个考点不在库中"

    if board_json:
        out["board"] = _board_coverage(board_json, set(kp_ids))
        b = out["board"]
        if b.get("error_code") and out["ok"]:
            out["ok"] = False
            out["error_code"] = b["error_code"]
            out["message"] = b["message"]
        elif b.get("not_covered_by_board") and out["ok"]:
            # 覆盖门禁（KML-G3）：板书没讲到的考点，覆盖率不能算 100%
            out["ok"] = False
            out["error_code"] = "E_COVERAGE_GAP"
            out["message"] = "板书未覆盖考点：" + "、".join(b["not_covered_by_board"])
    return out


def _board_coverage(board_json: str, requested: set) -> Dict[str, Any]:
    p = Path(board_json).expanduser()
    if not p.is_file():
        return {"error_code": "E_NOTFOUND", "message": f"board.json 不存在：{board_json}"}
    try:
        board = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {"error_code": "E_INPUT", "message": f"board.json 不是合法 JSON：{e}"}

    board_kps = set(board.get("kp_ids") or [])
    numbers = with_calc = 0
    for frame in board.get("frames") or []:
        for el in frame.get("elements") or []:
            if isinstance(el, dict) and "value" in el:
                numbers += 1
                if isinstance(el.get("calc"), dict):
                    with_calc += 1

    uncovered = sorted(requested - board_kps)
    return {
        "board_kp_ids": sorted(board_kps),
        "not_covered_by_board": uncovered,
        "numbers": numbers,
        "numbers_with_calc": with_calc,
        "calc_ratio": round(with_calc / numbers, 4) if numbers else 1.0,
        "board_ok": not uncovered,
    }


def kp_validate(subject: str) -> Dict[str, Any]:
    if not isinstance(subject, str) or not subject:
        return _err("E_INPUT", "subject 必填")
    try:
        index, nodes = load_subject(subject)
    except StoreError as e:
        return _err(e.code, e.message)

    rep = validate_subject(index, nodes, load_formula_ids())
    return {
        "ok": rep.ok,
        "subject": subject,
        "findings": rep.sorted_items(),
        "stats": dict(rep.counts(), kps=len(nodes)),
    }

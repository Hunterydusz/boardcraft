"""L2 质量门禁引擎。

设计约束（对应 BC-DEC-ORC-003 与 BC-ORC-002 §2.5）：
1. 只读：不改被检查的任何文件；
2. 确定性：同输入同输出，报告顺序稳定（按规则编号排序），便于快照比对；
3. 零第三方依赖：只用标准库，避免为一条门禁引入安装成本；
4. trace 缺失即拒绝：不替调用方生成 trace_id。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .rules import (KP_ID_RE, RULES_BY_CODE, RULES_VERSION, SUBJECTS,
                    SUPPORTED_BOARD_SCHEMA)

MAX_TITLE_LEN = 60
MAX_ELEMS_PER_FRAME = 12
EPS = 1e-9

# 顶层必填字段
REQUIRED_TOP = ("schema_version", "board_id", "subject", "kp_ids", "frames")


class LintError(Exception):
    """引擎级错误（不是校验发现），映射到 MCP 的 error_code。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _finding(code: str, path: str, detail: str = "") -> Dict[str, Any]:
    rule = RULES_BY_CODE[code]
    msg = rule["message"] + (f"：{detail}" if detail else "")
    return {
        "code": code,
        "severity": rule["severity"],
        "path": path,
        "message": msg,
        "hint": rule["hint"],
    }


def _num_eq(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) <= EPS
    except (TypeError, ValueError):
        return False


def _resolve_target(target: str) -> Dict[str, Any]:
    """把 target 归一成 {board_path, base_dir, json, tree_dir}。

    支持两种 target：
    - 目录：找同目录的 board.json，并检查是否存在 bom*.json
    - 文件：直接把该文件当板书读
    """
    p = Path(target).expanduser()
    if not p.exists():
        raise LintError("E_NOTFOUND", f"target 不存在：{target}")

    if p.is_dir():
        board = p / "board.json"
        if not board.exists():
            raise LintError("E_NOTFOUND", f"目录内没有 board.json：{target}")
        tree_dir: Optional[Path] = p
    else:
        board = p
        tree_dir = None

    try:
        data = json.loads(board.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise LintError("E_INPUT", f"board.json 不是合法 JSON：{e}") from e

    if not isinstance(data, dict):
        raise LintError("E_INPUT", "board.json 顶层必须是对象")

    return {"board_path": board, "base_dir": board.parent, "json": data, "tree_dir": tree_dir}


def _lint_tree(tree_dir: Optional[Path], findings: List[Dict[str, Any]]) -> None:
    """L210：单一板书文件。"""
    if tree_dir is None:
        return
    boms = sorted(p.name for p in tree_dir.glob("bom*.json"))
    for name in boms:
        findings.append(_finding("L210", str(tree_dir / name), name))


def _lint_board(board: Dict[str, Any], base_dir: Path, findings: List[Dict[str, Any]]) -> Dict[str, int]:
    stats = {"frames": 0, "elements": 0, "numbers": 0, "numbers_with_calc": 0}

    # ---- L001 必填字段 ----
    missing = [k for k in REQUIRED_TOP if k not in board]
    if missing:
        findings.append(_finding("L001", "board.json", "、".join(missing)))
        # 关键字段缺失时不继续往下校验，避免刷出一屏级联错误
        return stats

    # ---- L002 版本 ----
    ver = board.get("schema_version")
    if ver not in SUPPORTED_BOARD_SCHEMA:
        findings.append(_finding("L002", "schema_version", str(ver)))

    # ---- L103 科目 ----
    subject = board.get("subject")
    if subject not in SUBJECTS:
        findings.append(_finding("L103", "subject", str(subject)))

    # ---- L102 考点 ----
    kp_ids = board.get("kp_ids")
    if not isinstance(kp_ids, list) or not kp_ids:
        findings.append(_finding("L102", "kp_ids", "为空或不是数组"))
    else:
        for i, kp in enumerate(kp_ids):
            if not isinstance(kp, str) or not KP_ID_RE.match(kp):
                findings.append(_finding("L102", f"kp_ids[{i}]", str(kp)))

    # ---- L010 帧 ----
    frames = board.get("frames")
    if not isinstance(frames, list) or not frames:
        findings.append(_finding("L010", "frames", "为空或不是数组"))
        frames = []

    # ---- L011 帧序 ----
    if frames:
        orders = []
        for i, f in enumerate(frames):
            order = f.get("order") if isinstance(f, dict) else None
            if not isinstance(order, int):
                findings.append(_finding("L011", f"frames[{i}].order", "不是整数"))
            else:
                orders.append(order)
        if orders and orders != list(range(1, len(frames) + 1)):
            findings.append(_finding("L011", "frames[].order", f"实际 {orders}"))

    # ---- L101 资源 ----
    assets = board.get("assets") or []
    if isinstance(assets, list):
        for i, a in enumerate(assets):
            rel = a.get("path") if isinstance(a, dict) else a
            if not isinstance(rel, str) or not rel:
                findings.append(_finding("L101", f"assets[{i}]", "缺少 path"))
                continue
            if not (base_dir / rel).exists():
                findings.append(_finding("L101", f"assets[{i}].path", rel))

    # ---- 逐帧逐元素 ----
    for fi, frame in enumerate(frames):
        if not isinstance(frame, dict):
            findings.append(_finding("L012", f"frames[{fi}]", "不是对象"))
            continue
        stats["frames"] += 1
        if not frame.get("frame_id"):
            findings.append(_finding("L012", f"frames[{fi}].frame_id", "缺失"))
        title = frame.get("title")
        if not title:
            findings.append(_finding("L012", f"frames[{fi}].title", "缺失"))
        elif isinstance(title, str) and len(title) > MAX_TITLE_LEN:
            findings.append(_finding("L302", f"frames[{fi}].title", f"{len(title)} 字"))

        elems = frame.get("elements")
        if elems is None:
            continue
        if not isinstance(elems, list):
            findings.append(_finding("L012", f"frames[{fi}].elements", "不是数组"))
            continue
        if len(elems) > MAX_ELEMS_PER_FRAME:
            findings.append(_finding("L310", f"frames[{fi}].elements", f"{len(elems)} 个"))

        for ei, el in enumerate(elems):
            if not isinstance(el, dict):
                continue
            stats["elements"] += 1
            epath = f"frames[{fi}].elements[{ei}]"

            text = el.get("text")
            if isinstance(text, str) and not text.strip():
                findings.append(_finding("L301", f"{epath}.text", "空字符串"))

            if "value" not in el:
                continue
            stats["numbers"] += 1

            calc = el.get("calc")
            if not isinstance(calc, dict):
                findings.append(_finding("L201", epath, f"value={el.get('value')}"))
                continue

            stats["numbers_with_calc"] += 1
            if not calc.get("formula_id") or not calc.get("trace_id"):
                findings.append(_finding("L202", f"{epath}.calc", "缺 formula_id 或 trace_id"))

            # L203：steps 末步 / calc.value 必须与元素 value 一致
            steps = calc.get("steps")
            if isinstance(steps, list) and steps:
                last = steps[-1]
                last_val = last.get("result") if isinstance(last, dict) else last
                if not _num_eq(last_val, el.get("value")):
                    findings.append(
                        _finding("L203", f"{epath}.calc.steps[-1]",
                                 f"末步 {last_val} ≠ value {el.get('value')}")
                    )
            elif "value" in calc and not _num_eq(calc.get("value"), el.get("value")):
                findings.append(
                    _finding("L203", f"{epath}.calc.value",
                             f"calc {calc.get('value')} ≠ value {el.get('value')}")
                )

    return stats


def lint(target: str, trace_id: str, rule_level: str = "all") -> Dict[str, Any]:
    """执行一次 lint，返回 MCP 输出结构。"""
    # trace 缺失即拒绝（BC-ORC-002 §2.1：不做"补一个"的猜测）
    if not trace_id or not isinstance(trace_id, str):
        return {
            "ok": False,
            "error_code": "E_INPUT",
            "message": "缺少 trace_id，拒绝执行",
            "findings": [],
            "rules_version": RULES_VERSION,
        }

    if rule_level not in ("all", "L0", "L1", "L2", "L3"):
        return {
            "ok": False,
            "error_code": "E_INPUT",
            "message": f"rule_level 非法：{rule_level}",
            "findings": [],
            "rules_version": RULES_VERSION,
        }

    try:
        resolved = _resolve_target(target)
    except LintError as e:
        return {
            "ok": False,
            "error_code": e.code,
            "message": e.message,
            "findings": [],
            "rules_version": RULES_VERSION,
            "trace_id": trace_id,
        }

    findings: List[Dict[str, Any]] = []
    _lint_tree(resolved["tree_dir"], findings)
    stats = _lint_board(resolved["json"], resolved["base_dir"], findings)

    if rule_level != "all":
        findings = [f for f in findings if RULES_BY_CODE[f["code"]]["band"] == rule_level]

    findings.sort(key=lambda f: (f["code"], f["path"]))
    blocking = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")

    return {
        "ok": blocking == 0,
        "findings": findings,
        "stats": dict(stats, blocking=blocking, warnings=warnings,
                      numbers_without_calc=stats["numbers"] - stats["numbers_with_calc"]),
        "rules_version": RULES_VERSION,
        "trace_id": trace_id,
        "board": str(resolved["board_path"]),
    }

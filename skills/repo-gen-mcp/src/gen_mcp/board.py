"""板书产物：只有一个 `board.json`（BC-DEC-KML-002）。

这条决定不是洁癖。曾经并存 `board.json` 与 `BoardBom` 两套文件，结果：
lint 查一套、calc 查另一套、产线读第三套，谁也说不清"这份板书到底对不对"。
所以本模块把"只能有一份"做成可机检的事实：

- `write_board` 只写 `board.json`；
- `check_single_board` 扫目录，出现 `bom*.json`、`board-*.json` 或第二个板书文件
  一律 `E_MULTI_BOARD`——不跟人解释"这次是例外"。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .script_lint import PLACEHOLDER, extract
from . import script_lint as sl

BOARD_NAME = "board.json"
E_MULTI_BOARD = "E_MULTI_BOARD"
E_BOARD_WRITE = "E_BOARD_WRITE"

_HEADING = re.compile(r"^##\s+(.+?)\s*$")


def _board_id(subject: str, kp_ids: List[str], text: str) -> str:
    """内容寻址：同一份脚本 + 同一组考点 → 同一个 id（重跑不产生"新板书"）。

    不用时间戳做 id，否则每跑一次都像新产物，回归比对立刻失效。
    """
    h = hashlib.sha1()
    h.update(subject.encode("utf-8"))
    h.update("|".join(kp_ids).encode("utf-8"))
    h.update(text.encode("utf-8"))
    return f"bd-{subject}-{h.hexdigest()[:10]}"


def build(subject: str, kp_ids: List[str], script_text: str, *,
          title: str = "", kpo_ref: Optional[Dict[str, Any]] = None,
          adapter: Optional[Dict[str, Any]] = None, degraded: bool = False,
          created_at: str = "") -> Dict[str, Any]:
    """脚本 → board.json 结构。每个 calc 占位变成该页的一个 `calc` 块。

    `calc` 块此刻**没有 value**：值必须由 `repo-calc-mcp` 算出后回填（T809 接线），
    这里硬编码一个数是本模块最不该做的事。
    """
    slides: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for raw_line in (script_text or "").splitlines():
        m = _HEADING.match(raw_line)
        if m:
            cur = {"title": m.group(1), "bullets": [], "calcs": []}
            slides.append(cur)
            continue
        if cur is None:
            cur = {"title": title or "开场", "bullets": [], "calcs": []}
            slides.append(cur)
        line = raw_line.strip()
        if not line:
            continue
        cur["bullets"].append(line)

    # 占位按出现顺序挂到页上；找不到页就补一页"计算"，不静默丢数字
    flat = [(m.group(1), m.group(0)) for m in PLACEHOLDER.finditer(script_text or "")]
    assigned = 0
    for slide in slides:
        for b in list(slide["bullets"]):
            for fm in PLACEHOLDER.finditer(b):
                inputs = next((c.inputs for c in extract(fm.group(0))), {})
                slide["calcs"].append({"formula_id": fm.group(1), "inputs": inputs,
                                       "value": None, "needs_calc": True})
                assigned += 1
    if assigned < len(flat):
        extra = {"title": "计算", "bullets": [], "calcs": [
            {"formula_id": fid, "inputs": next((c.inputs for c in extract(rt)), {}),
             "value": None, "needs_calc": True} for fid, rt in flat[assigned:]]}
        slides.append(extra)

    meta = {
        "schema_version": "1.0.0",
        "board_id": _board_id(subject, kp_ids, script_text or ""),
        "subject": subject,
        "kp_ids": list(kp_ids),
        "title": title or (slides[0]["title"] if slides else ""),
        "created_at": created_at,
        "kpo_ref": kpo_ref or {"kpo_version": None, "digest": None},
        "adapter": (adapter or {}).get("id"),
        "degraded": bool(degraded),
        "needs_calc": bool(flat),
    }
    return {"meta": meta, "slides": slides}


def check_single_board(out_dir: Path) -> Dict[str, Any]:
    """目录里只允许一个板书文件。返回 {ok, code, files}。"""
    d = Path(out_dir)
    if not d.is_dir():
        return {"ok": False, "code": E_BOARD_WRITE, "message": f"目录不存在：{d}", "files": []}
    json_files = sorted(p.name for p in d.glob("*.json"))
    boards = [n for n in json_files if n == BOARD_NAME or n.startswith("board") or n.startswith("bom")]
    extra = [n for n in boards if n != BOARD_NAME]
    if extra:
        return {"ok": False, "code": E_MULTI_BOARD,
                "message": f"出现第二份板书文件：{', '.join(extra)}（BC-DEC-KML-002 只允许 board.json）",
                "files": json_files}
    if BOARD_NAME not in json_files:
        return {"ok": False, "code": E_BOARD_WRITE,
                "message": f"没有 {BOARD_NAME}", "files": json_files}
    return {"ok": True, "code": None, "message": "只有一份 board.json", "files": json_files}


def write(out_dir: Path, board: Dict[str, Any]) -> Dict[str, Any]:
    """写盘：先查目录干净，再写。顺序不能反——写完才发现有多余文件，等于已经污染了产物目录。"""
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    pre = check_single_board(d) if (d / BOARD_NAME).is_file() else {
        "ok": True, "code": None, "message": "首次生成", "files": []}
    stale = [n for n in pre["files"] if n != BOARD_NAME and (n.startswith("board") or n.startswith("bom"))]
    if stale:
        return {"ok": False, "code": E_MULTI_BOARD,
                "message": f"目录已有其它板书文件：{', '.join(stale)}", "path": None}
    p = d / BOARD_NAME
    p.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    post = check_single_board(d)
    return {"ok": post["ok"], "code": post["code"], "message": post["message"],
            "path": str(p), "board_id": board["meta"]["board_id"]}


def lint_script(text: str, no_formula: bool = False) -> Dict[str, Any]:
    """供 gen_board 复用同一套脚本契约，避免两处判断不一致。"""
    return sl.lint(text, no_formula=no_formula)

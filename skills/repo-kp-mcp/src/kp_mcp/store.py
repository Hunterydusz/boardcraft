"""本体存储：纯 JSON 文件，无数据库（BC-KML-001 §4，理由同 repo-wiki-mcp）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .paths import DataRootError, formulas_registry, subject_dir

SUBJECTS = ("acc", "aud", "fm", "eco", "tax", "str")


class StoreError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_json(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise StoreError("E_NOTFOUND", f"文件不存在：{p}") from e
    except json.JSONDecodeError as e:
        raise StoreError("E_INPUT", f"JSON 解析失败：{p.name} —— {e}") from e


def load_subject(subject: str) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """返回 (index, {kp_id: node})。节点按 kp_id 排序，保证输出稳定。"""
    if subject not in SUBJECTS:
        raise StoreError("E_INPUT", f"subject 非法：{subject}（六科短码 acc/aud/fm/eco/tax/str）")
    try:
        d = subject_dir(subject)
    except DataRootError as e:
        raise StoreError(e.code, e.message) from e

    index_path = d / "index.json"
    if not index_path.is_file():
        raise StoreError("E_NOTFOUND", f"科目目录缺 index.json：{d}")

    index = _read_json(index_path)
    nodes: Dict[str, Dict[str, Any]] = {}
    for p in sorted(d.glob("kp-*.json")):
        node = _read_json(p)
        if isinstance(node, dict) and node.get("kp_id"):
            nodes[node["kp_id"]] = node
        else:
            raise StoreError("E_INPUT", f"节点文件缺 kp_id：{p.name}")
    return index, nodes


def load_formula_ids() -> set:
    """读公式注册表；文件不存在视为空注册表（T804 才建）。"""
    p = formulas_registry()
    if not p.is_file():
        return set()
    data = _read_json(p)
    items = data.get("formulas", data) if isinstance(data, dict) else data
    ids = set()
    for it in items:
        if isinstance(it, dict) and it.get("formula_id"):
            ids.add(it["formula_id"])
    return ids


def subject_exists(subject: str) -> bool:
    try:
        return subject_dir(subject).is_dir()
    except DataRootError:
        return False


def list_subjects() -> List[str]:
    return [s for s in SUBJECTS if subject_exists(s)]

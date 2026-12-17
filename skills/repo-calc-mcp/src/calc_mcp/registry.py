"""公式注册表读写（数据根下的 `formulas/registry.json`，唯一事实源，只由本仓写）。

结构约定（BC-KML-001 §7.1）：
- 顶层：`schema_version / subject / subject_name / updated / status / note / formulas`
- 单条：`formula_id / kp_ids / title / expr / inputs / rounding / citation / version / status`
- 单条可选 `history`：历史版本快照数组，每项含 `version / expr / inputs / rounding / citation`。
  `calc_solve` 传 `version` 时优先命中当前版本，未命中则回落到 history —— 这就是
  工单要求的「同 formula_id 可指定历史 version 重放」。

`status` 语义：
- `stub`：只登记了 id 与考点映射，**不得进入 calc_solve**（T802 骨架期遗留）
- `active`：expr 已过白名单解析 + 入参声明一致性 + 准则口径复核，可参与计算
- `retired`：停用，只能按 history 重放
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import safeexpr
from .paths import data_root


class CalcError(Exception):
    """计算层错误，`code` 直接透出给 Hermes。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def registry_path() -> Path:
    return data_root() / "formulas" / "registry.json"


def load_registry() -> Dict[str, Any]:
    """读整份注册表。文件缺失/坏 JSON 一律报错，不做兜底默认值。"""
    p = registry_path()
    if not p.is_file():
        raise CalcError("E_REGISTRY_NOT_FOUND", f"公式注册表不存在：{p}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise CalcError("E_REGISTRY_MALFORMED", f"注册表不是合法 JSON：{e}") from e
    if not isinstance(doc.get("formulas"), list):
        raise CalcError("E_REGISTRY_MALFORMED", "注册表缺少 formulas 数组")
    return doc


def _index(doc: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for f in doc["formulas"]:
        if not isinstance(f, dict) or "formula_id" not in f:
            raise CalcError("E_REGISTRY_MALFORMED", "存在缺少 formula_id 的条目")
        fid = f["formula_id"]
        if fid in out:
            raise CalcError("E_REGISTRY_MALFORMED", f"formula_id 重复：{fid}")
        out[fid] = f
    return out


def find(formula_id: str, version: Optional[str] = None) -> Dict[str, Any]:
    """按 id（+可选 version）取一条可算的定义。

    返回的是「生效快照」：已经摊平了 version 回落，调用方不用自己判断 history。
    额外回填 `_replayed`：true 表示用的是历史版本。
    """
    doc = load_registry()
    idx = _index(doc)
    if formula_id not in idx:
        raise CalcError("E_FORMULA_NOT_FOUND", f"未登记公式：{formula_id}")
    cur = idx[formula_id]

    if not version or version == cur.get("version"):
        if cur.get("status") != "active":
            raise CalcError(
                "E_FORMULA_NOT_ACTIVE",
                f"{formula_id} 当前 status={cur.get('status')}，不得参与计算"
                "（stub 需先过 T804 复核置 active）",
            )
        out = dict(cur)
        out["_replayed"] = False
        return out

    for h in cur.get("history") or []:
        if isinstance(h, dict) and h.get("version") == version:
            merged = {k: v for k, v in cur.items() if k != "history"}
            merged.update({k: h[k] for k in ("expr", "inputs", "rounding", "citation")
                           if k in h})
            merged["version"] = version
            # 重放历史版本不受当前 status 阻断（历史版本本身就是冻结快照）
            merged["status"] = h.get("status", "active")
            merged["_replayed"] = True
            return merged

    raise CalcError(
        "E_VERSION_NOT_FOUND",
        f"{formula_id} 没有 version={version} 的快照"
        f"（当前 {cur.get('version')}，历史 "
        f"{[h.get('version') for h in (cur.get('history') or [])] or '无'}）",
    )


def list_formulas(
    subject: Optional[str] = None, kp_id: Optional[str] = None
) -> Dict[str, Any]:
    """列公式，可按科目 / 考点过滤。`kp_has_formulas` 供上游判断某考点是否计算型。"""
    doc = load_registry()
    rows: List[Dict[str, Any]] = []
    for f in doc["formulas"]:
        if subject and not any(
            k.startswith(f"kp-{subject}-") for k in (f.get("kp_ids") or [])
        ):
            continue
        if kp_id and kp_id not in (f.get("kp_ids") or []):
            continue
        rows.append(
            {
                "formula_id": f["formula_id"],
                "title": f.get("title"),
                "kp_ids": f.get("kp_ids") or [],
                "status": f.get("status"),
                "version": f.get("version"),
                "input_names": sorted((f.get("inputs") or {}).keys()),
                "citation": f.get("citation"),
                "history_versions": [
                    h.get("version") for h in (f.get("history") or []) if isinstance(h, dict)
                ],
                "expr": f.get("expr"),
            }
        )
    return {
        "ok": True,
        "subject": doc.get("subject"),
        "registry_status": doc.get("status"),
        "count": len(rows),
        "formulas": rows,
    }


def kp_has_formulas(kp_id: str) -> bool:
    """某考点是否登记了公式（决定该考点的 golden set 是否强制计算题）。"""
    try:
        doc = load_registry()
    except CalcError:
        return False
    return any(kp_id in (f.get("kp_ids") or []) for f in doc["formulas"])


def audit() -> Dict[str, Any]:
    """KML-G2 的自检：全表逐条跑一遍「能不能算」+「入参声明是否对得上」。

    不做数值测试（那是 cases.json 的活），只保证结构层面没有坏条目。
    """
    doc = load_registry()
    findings: List[Dict[str, str]] = []
    active = 0
    for f in doc["formulas"]:
        fid = f.get("formula_id", "<无 id>")
        status = f.get("status")
        if status == "active":
            active += 1
        try:
            tree = safeexpr.parse(f.get("expr", ""))
        except safeexpr.ExprError as e:
            findings.append({"level": "error", "code": e.code,
                             "message": f"{fid}: {e.message}"})
            continue
        problems = safeexpr.check_against_inputs_spec(tree, f.get("inputs") or {})
        for p in problems:
            findings.append({"level": "error", "code": "E_INPUT_SPEC_MISMATCH",
                             "message": f"{fid}: {p}"})
        # 每个声明入参都要有 type/unit，否则下游没法做单位校验
        for name, spec in (f.get("inputs") or {}).items():
            if not isinstance(spec, dict) or "type" not in spec or "unit" not in spec:
                findings.append({"level": "warn", "code": "E_INPUT_SPEC_INCOMPLETE",
                                 "message": f"{fid}.{name} 缺 type 或 unit"})
        if status not in ("active", "stub", "retired"):
            findings.append({"level": "error", "code": "E_STATUS_INVALID",
                             "message": f"{fid}: 未知 status={status}"})
        if status == "active" and not str(f.get("citation") or "").strip():
            findings.append({"level": "error", "code": "E_CITATION_MISSING",
                             "message": f"{fid}: active 但 citation 为空"})

    errors = [x for x in findings if x["level"] == "error"]
    return {
        "ok": not errors,
        "total": len(doc["formulas"]),
        "active": active,
        "stub": sum(1 for f in doc["formulas"] if f.get("status") == "stub"),
        "findings": findings,
    }

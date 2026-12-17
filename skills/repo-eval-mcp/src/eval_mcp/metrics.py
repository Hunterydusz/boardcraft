"""四分评测：覆盖 / 计算 / 表述 / 跨考点（BC-KML-001 §7.2）。

**关键设计：评测器不算数。**
`calc_accuracy` 的做法是「拿 golden set 里写好的标准值，去比对 artifact 的 calc 块」，
而不是自己再算一遍。理由是：评测器一旦自己算，就会和 T804 的 calc 引擎形成两套
口径，谁错了都说不清；而 golden set 的标准值经过人工复核，比对它就够了。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import store, style

# §7.2 阈值（P2 起生效；此处给出以便看板统一口径）
THRESHOLDS = {
    "coverage": 1.0,
    "calc_accuracy": 1.0,
    "style_score": 0.90,
    "cross_kp_pass": 0.75,
}


def load_artifact(artifact: Any) -> Dict[str, Any]:
    """artifact 可以是 dict，也可以是 board.json 路径（CLI 用）。"""
    if isinstance(artifact, dict):
        return artifact
    if isinstance(artifact, str):
        p = Path(artifact)
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise store.EvalError("E_INPUT", f"artifact 不是合法 JSON：{e}") from e
    raise store.EvalError("E_INPUT", "artifact 必须是对象或存在的 board.json 路径")


def declared_kp_ids(artifact: Dict[str, Any]) -> Set[str]:
    """读 artifact 自己声明的考点。

    允许三种写法（容忍 L1 的历史格式）：顶层 `kp_ids`、`meta.kp_ids`、`meta.kp_id`。
    一个都没声明 → 空集，覆盖率为 0；这是「板书没说清自己讲什么」，该被扣分，
    而不是让评测器猜。
    """
    out: Set[str] = set()

    def take(v: Any) -> None:
        if isinstance(v, str) and v.startswith("kp-"):
            out.add(v)
        elif isinstance(v, list):
            for x in v:
                if isinstance(x, str) and x.startswith("kp-"):
                    out.add(x)

    take(artifact.get("kp_ids"))
    meta = artifact.get("meta") or {}
    if isinstance(meta, dict):
        take(meta.get("kp_ids"))
        take(meta.get("kp_id"))
    return out


def calc_index(artifact: Dict[str, Any]) -> Dict[str, List[float]]:
    """递归收所有带 calc 块的数值：formula_id → [value, ...]。

    形状按 BC-KML-001 §6.3：节点上 `{"value": 200000, "calc": {"formula_id": ...}}`。
    允许同一公式出现多次（不同步骤），比对时「任一次命中」即算命中。
    """
    idx: Dict[str, List[float]] = {}

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            calc = x.get("calc")
            if isinstance(calc, dict) and calc.get("formula_id"):
                val = x.get("value", calc.get("value"))
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    idx.setdefault(str(calc["formula_id"]), []).append(float(val))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(artifact)
    return idx


def _close(actual: float, expected: float, tolerance: float) -> bool:
    return abs(actual - expected) <= max(tolerance, 0.0)


def eval_run(kp_id: str, artifact: Any) -> Dict[str, Any]:
    """对一个考点的板书 artifact 出四分。

    失败项一律带 `item_id` + 失败类型标签（`calc|coverage|style`），
    因为下游 `train_enqueue` 要靠标签挑样本；没有标签的失败等于没结论。
    """
    gs, gs_path = store.load_gs(kp_id)          # 无题集 → E_EVAL_MISSING
    art = load_artifact(artifact)
    text = style.text_of(art)

    required = {kp_id} | set(gs.get("requires_kp_ids") or [])
    declared = declared_kp_ids(art)
    covered = required & declared
    coverage = round(len(covered) / len(required), 4) if required else 0.0
    missing_kp_ids = sorted(required - declared)

    idx = calc_index(art)

    failed: List[Dict[str, str]] = []
    calc_total = 0
    calc_hit = 0
    cross_total = 0
    cross_hit = 0

    for item in gs.get("items") or []:
        item_id = str(item.get("item_id", "?"))
        kp_ids = [str(x) for x in (item.get("kp_ids") or [])]
        exp = item.get("expects") or {}

        # —— 覆盖：这道题涉及的考点，板书有没有声明自己讲到
        missing_here = [k for k in kp_ids if k not in declared]
        if missing_here:
            failed.append({"item_id": item_id, "type": item.get("type", "?"),
                           "reason": "coverage",
                           "detail": f"板书未声明覆盖 {','.join(missing_here)}"})

        # —— 计算：拿标准值比对 calc 块，不自己算
        calc = exp.get("calc") or {}
        if calc:
            calc_total += 1
            fid = str(calc.get("formula_id"))
            want = float(calc.get("value"))
            tol = float(calc.get("tolerance") or 0)
            got = idx.get(fid) or []
            if any(_close(v, want, tol) for v in got):
                calc_hit += 1
            else:
                failed.append({
                    "item_id": item_id, "type": item.get("type", "?"), "reason": "calc",
                    "detail": (f"公式 {fid} 期望 {want}（±{tol}），板书 calc 块为 "
                               f"{got or '缺失'}"),
                })

        # —— 表述：题级必现/禁用
        for term in exp.get("must_terms") or []:
            if term not in text:
                failed.append({"item_id": item_id, "type": item.get("type", "?"),
                               "reason": "style", "detail": f"缺必现表述「{term}」"})
        for term in exp.get("must_not") or []:
            if term in text:
                failed.append({"item_id": item_id, "type": item.get("type", "?"),
                               "reason": "style", "detail": f"出现禁用表述「{term}」"})

        # —— 跨考点：2 个以上考点的综合题
        if len(kp_ids) >= 2:
            cross_total += 1
            if not missing_here:
                cross_hit += 1

    st = style.score(text, gs.get("style_rules") or {})

    result = {
        "ok": True,
        "kp_id": kp_id,
        "gs_id": gs.get("gs_id"),
        "gs_digest": store.digest_of(gs_path)[:12],
        "coverage": coverage,
        "calc_accuracy": round(calc_hit / calc_total, 4) if calc_total else None,
        "style_score": st["score"],
        "cross_kp_pass": round(cross_hit / cross_total, 4) if cross_total else None,
        "failed_items": failed,
        "missing_kp_ids": missing_kp_ids,
        "counts": {
            "items": len(gs.get("items") or []),
            "calc_evaluated": calc_total,
            "cross_evaluated": cross_total,
            "failed": len(failed),
        },
        "style_detail": st,
        "thresholds": THRESHOLDS,
    }
    result["blocked"], result["blocked_reasons"] = _judge(result)
    return result


def _judge(r: Dict[str, Any]) -> "tuple[bool, List[str]]":
    """按 §7.2 阈值判是否放行。None 表示「该维度不适用」，不判阻塞。"""
    reasons: List[str] = []
    if r["coverage"] < THRESHOLDS["coverage"]:
        reasons.append(f"coverage {r['coverage']} < {THRESHOLDS['coverage']}")
    if r["calc_accuracy"] is not None and r["calc_accuracy"] < THRESHOLDS["calc_accuracy"]:
        reasons.append(f"calc_accuracy {r['calc_accuracy']} < {THRESHOLDS['calc_accuracy']}")
    if r["style_score"] < THRESHOLDS["style_score"]:
        reasons.append(f"style_score {r['style_score']} < {THRESHOLDS['style_score']}")
    if r["cross_kp_pass"] is not None and r["cross_kp_pass"] < THRESHOLDS["cross_kp_pass"]:
        reasons.append(f"cross_kp_pass {r['cross_kp_pass']} < {THRESHOLDS['cross_kp_pass']}")
    return bool(reasons), reasons


def list_sets(subject: Optional[str] = None) -> Dict[str, Any]:
    """列已有题集（供 Hermes 先判断「这考点能不能评」，避免盲试）。"""
    rows = []
    for p in store.iter_gs_files():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            rows.append({"file": p.name, "ok": False, "error": "非法 JSON"})
            continue
        if subject and doc.get("subject") != subject:
            continue
        rows.append({
            "kp_id": doc.get("kp_id"),
            "gs_id": doc.get("gs_id"),
            "file": p.name,
            "items": len(doc.get("items") or []),
            "digest": store.digest_of(p)[:12],
        })
    return {"ok": True, "sets": rows, "count": len(rows)}

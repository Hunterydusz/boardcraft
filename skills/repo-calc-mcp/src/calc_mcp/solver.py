"""求解与校验编排。

两条核心纪律（BC-KML-001 §6.3 / T804 工单）：
1. **舍入只在 calc 内生效**：`calc_solve` 返回 `raw`（全精度）与 `value`（按注册表
   `rounding` 舍入后的值）。板书层不得再 round —— `calc_verify` 会把板书层的二次
   舍入痕迹当错误（`E_ROUNDING_LEAK`）拦下，避免「calc 算一次、板书再舍一次」造成
   口径分裂。
2. **模型永不自己出数**：`calc_verify` 只做「拿注册表重算一遍 → 和板书里的数比」，
   不信任板书里的任何中间值。
"""

from __future__ import annotations

import decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import registry, safeexpr
from .paths import DataRootError
from .safeexpr import ExprError, dec

_ROUNDING_MODES = {
    "half_up": decimal.ROUND_HALF_UP,
    "half_even": decimal.ROUND_HALF_EVEN,
    "down": decimal.ROUND_DOWN,
    "up": decimal.ROUND_UP,
}

# 板书宿主块上出现这些键，说明有人在 calc 之外又舍了一次
_EXTRA_ROUND_KEYS = ("round", "rounded", "rounding", "decimals", "round_digits")


def _num(d: decimal.Decimal) -> Any:
    """Decimal → JSON 数字。整数给 int，其余给 float（scale 已在 calc 内定死）。"""
    if d == d.to_integral_value():
        return int(d)
    return float(d)


def _s(d: decimal.Decimal) -> str:
    """Decimal → 精确字符串，去掉无意义的尾随零（`192000.00` → `192000`）。

    对外用这个而不是 quantize 原样字符串：`value_str` 的用途是「给人看/给板比对」，
    尾随零只会让 272324.80 与 272324.8 这两种写法在比对时无谓地不等。
    真要校验 scale 的地方看 `rounding` 字段。
    """
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _quantize(value: decimal.Decimal, spec: Optional[Dict[str, Any]]) -> decimal.Decimal:
    """按注册表的 rounding 规格舍入。未声明规格时原样返回（不做默认舍入）。"""
    if not spec:
        return value
    mode = _ROUNDING_MODES.get(str(spec.get("mode", "half_up")))
    if mode is None:
        raise registry.CalcError(
            "E_ROUNDING_INVALID", f"不支持的舍入模式：{spec.get('mode')}"
        )
    scale = spec.get("scale", 2)
    if not isinstance(scale, int) or scale < 0 or scale > 12:
        raise registry.CalcError("E_ROUNDING_INVALID", f"scale 非法：{scale!r}")
    exp = decimal.Decimal(1).scaleb(-scale)  # 10^-scale
    return value.quantize(exp, rounding=mode)


def _check_inputs(spec: Dict[str, Any], inputs: Dict[str, Any]) -> List[str]:
    """入参校验：缺失 / 类型 / range。返回 warnings（range 越界只告警，不拦）。"""
    if not isinstance(inputs, dict):
        raise registry.CalcError("E_INPUT", "inputs 必须是对象")
    declared = spec.get("inputs") or {}
    missing = [n for n in declared if n not in inputs]
    if missing:
        raise registry.CalcError("E_INPUT_MISSING", f"缺少入参：{', '.join(missing)}")

    warnings: List[str] = []
    for name, ispec in declared.items():
        raw = inputs[name]
        try:
            v = dec(raw)
        except ExprError as e:
            raise registry.CalcError(e.code, f"入参 {name}：{e.message}") from e
        want = (ispec or {}).get("type")
        if want == "number" and not v.is_finite():
            raise registry.CalcError("E_INPUT_TYPE", f"入参 {name} 不是有限数")
        rng = (ispec or {}).get("range")
        if isinstance(rng, list) and len(rng) == 2:
            lo, hi = dec(rng[0]), dec(rng[1])
            if v < lo or v > hi:
                warnings.append(f"入参 {name}={raw} 超出声明范围 [{rng[0]}, {rng[1]}]")
    return warnings


def solve(
    formula_id: str,
    inputs: Dict[str, Any],
    version: Optional[str] = None,
) -> Dict[str, Any]:
    """按注册表算一个公式，返回 steps（每步可单独复算）+ 全精度 raw + 舍入 value。"""
    spec = registry.find(formula_id, version)
    warnings = _check_inputs(spec, inputs)

    try:
        raw_value, steps = safeexpr.evaluate(spec["expr"], inputs)
    except ExprError as e:
        raise registry.CalcError(e.code, e.message) from e

    rounded = _quantize(raw_value, spec.get("rounding"))

    return {
        "ok": True,
        "formula_id": formula_id,
        "title": spec.get("title"),
        "version": spec.get("version"),
        "replayed": bool(spec.get("_replayed")),
        "expr": spec.get("expr"),
        "inputs": inputs,
        "raw": _s(raw_value),
        "value": _num(rounded),
        "value_str": _s(rounded),
        "rounding": spec.get("rounding"),
        "steps": [s.to_dict() for s in steps],
        "citation": spec.get("citation"),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# calc_verify：扫板书里的 calc 块，逐个重算比对
# ---------------------------------------------------------------------------


def _collect_calc_blocks(node: Any, path: str, out: List[Tuple[str, Dict, Dict]]):
    """递归找 `calc` 块。

    约定形状（§6.3）：宿主块带 `value`，子键 `calc` 里带 `formula_id`。
    宿主的 `inputs` / `tolerance` / `raw` 既可在宿主层，也可直接写在 calc 块里，
    两处都认（calc 块内优先）。
    """
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "calc" and isinstance(v, dict) and v.get("formula_id"):
                out.append((f"{path}.calc" if path else "calc", node, v))
            _collect_calc_blocks(v, f"{path}.{k}" if path else k, out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _collect_calc_blocks(v, f"{path}[{i}]", out)


def _as_decimal(v: Any) -> decimal.Decimal:
    try:
        return dec(v)
    except ExprError as e:
        raise registry.CalcError(e.code, e.message) from e


def verify(artifact: Any, formula_id: Optional[str] = None) -> Dict[str, Any]:
    """校验板书里的每一个 calc 块。

    - 重算值与板书 `value` 的差必须在 `tolerance` 内（默认 0，即严格相等）；
    - 板书层若带 `raw`，必须等于全精度重算值（不等说明被二次舍入）；
    - 板书层若出现 `round`/`decimals` 之类的键，直接判 E_ROUNDING_LEAK。
    """
    doc = artifact
    if isinstance(artifact, str):
        p = Path(artifact)
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise registry.CalcError("E_INPUT", f"板书不是合法 JSON：{e}") from e
        else:
            try:
                doc = json.loads(artifact)
            except json.JSONDecodeError as e:
                raise registry.CalcError(
                    "E_INPUT", "artifact 既不是存在的文件路径，也不是合法 JSON 文本"
                ) from e

    if not isinstance(doc, (dict, list)):
        raise registry.CalcError("E_INPUT", "板书必须是对象或数组")

    blocks: List[Tuple[str, Dict, Dict]] = []
    _collect_calc_blocks(doc, "", blocks)

    if formula_id:
        blocks = [b for b in blocks if b[2].get("formula_id") == formula_id]

    if not blocks:
        return {
            "ok": False,
            "error_code": "E_CALC_BLOCK_MISSING",
            "message": (
                f"板书里没有匹配的 calc 块（formula_id={formula_id}）"
                if formula_id
                else "板书里没有任何 calc 块；含数字的板书必须带 calc（§6.3）"
            ),
            "checked": 0,
            "blocks": [],
        }

    results: List[Dict[str, Any]] = []
    for path, host, calc in blocks:
        fid = calc.get("formula_id")
        inputs = calc.get("inputs", host.get("inputs"))
        entry: Dict[str, Any] = {"path": path, "formula_id": fid}

        # 1) 板书层越权舍入
        leaked = [k for k in _EXTRA_ROUND_KEYS if k in host and k != "rounding"]
        if leaked:
            entry.update(
                {
                    "ok": False,
                    "error_code": "E_ROUNDING_LEAK",
                    "message": f"舍入只能在 calc 内生效，宿主块出现了 {leaked}",
                }
            )
            results.append(entry)
            continue

        if inputs is None:
            entry.update(
                {
                    "ok": False,
                    "error_code": "E_INPUT_MISSING",
                    "message": "calc 块未提供 inputs",
                }
            )
            results.append(entry)
            continue

        try:
            sol = solve(fid, inputs, calc.get("version"))
        except (registry.CalcError, DataRootError) as e:
            entry.update({"ok": False, "error_code": e.code, "message": e.message})
            results.append(entry)
            continue

        entry["recomputed"] = sol["value"]
        entry["recomputed_str"] = sol["value_str"]
        entry["raw"] = sol["raw"]

        # 2) 板书 raw 必须是全精度值
        host_raw = host.get("raw", calc.get("raw"))
        if host_raw is not None:
            if _as_decimal(host_raw) != _as_decimal(sol["raw"]):
                entry.update(
                    {
                        "ok": False,
                        "error_code": "E_ROUNDING_LEAK",
                        "message": (
                            f"板书 raw={host_raw} 与全精度重算值 {sol['raw']} 不一致，"
                            "疑似被二次舍入"
                        ),
                    }
                )
                results.append(entry)
                continue

        # 3) `value` 与重算值比对
        if "value" not in host:
            entry.update(
                {
                    "ok": False,
                    "error_code": "E_CALC_MISMATCH",
                    "message": "宿主块缺少 value，无法比对",
                }
            )
            results.append(entry)
            continue

        tol = _as_decimal(host.get("tolerance", calc.get("tolerance", 0)))
        diff = abs(_as_decimal(host["value"]) - _as_decimal(sol["value_str"]))
        entry["diff"] = float(diff)
        entry["tolerance"] = float(tol)
        if diff > tol:
            entry.update(
                {
                    "ok": False,
                    "error_code": "E_CALC_MISMATCH",
                    "message": (
                        f"板书 value={host['value']} 与重算值 {sol['value_str']} "
                        f"相差 {diff}，超出容差 {tol}"
                    ),
                }
            )
        else:
            entry.update({"ok": True})
        results.append(entry)

    failed = [r for r in results if not r.get("ok")]
    return {
        "ok": not failed,
        "checked": len(results),
        "failed": len(failed),
        "blocks": results,
        "error_code": failed[0]["error_code"] if failed else None,
        "message": failed[0]["message"] if failed else "全部 calc 块重算一致",
    }


def verify_inputs_for(formula_id: str, inputs: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """轻量探针：只查入参声明能否覆盖，不计算。给上游做「先探后算」用。"""
    spec = registry.find(formula_id)
    try:
        return True, _check_inputs(spec, inputs)
    except registry.CalcError as e:
        return False, [f"{e.code}: {e.message}"]

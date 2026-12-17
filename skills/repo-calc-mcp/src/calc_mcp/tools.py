"""工具层：把 registry / solver 的异常收敛成 `{ok:false, error_code, message}`。

Hermes 只认错误码，不认 traceback。抛栈会让模型误以为「工具坏了」而不是「数据缺了」。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import registry, solver
from .paths import DataRootError


def _fail(code: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "error_code": code, "message": message}


def calc_solve(
    formula_id: str, inputs: Any, version: Optional[str] = None
) -> Dict[str, Any]:
    """确定性计算。数字只从这里出，模型不许自己算。"""
    if not formula_id:
        return _fail("E_INPUT", "formula_id 不能为空")
    if not isinstance(inputs, dict):
        return _fail("E_INPUT", "inputs 必须是对象")
    try:
        return solver.solve(formula_id, inputs, version)
    except (registry.CalcError, DataRootError) as e:
        return _fail(e.code, e.message)


def calc_verify(artifact: Any, formula_id: Optional[str] = None) -> Dict[str, Any]:
    """重算板书里的每个 calc 块并与板书值比对，同时拦二次舍入。"""
    try:
        return solver.verify(artifact, formula_id)
    except (registry.CalcError, DataRootError) as e:
        return _fail(e.code, e.message)


def calc_list_formulas(
    subject: Optional[str] = None, kp_id: Optional[str] = None
) -> Dict[str, Any]:
    """列可用公式，供上游先判断「这个考点有没有可算的公式」。"""
    try:
        return registry.list_formulas(subject, kp_id)
    except (registry.CalcError, DataRootError) as e:
        return _fail(e.code, e.message)

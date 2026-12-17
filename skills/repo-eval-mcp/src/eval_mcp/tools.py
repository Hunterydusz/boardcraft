"""工具层：把 metrics/store 的异常收敛成 `{ok:false, error_code}`，不向上抛栈。

MCP 消费方（Hermes）只认错误码，不认 traceback；抛栈会让模型误以为「工具坏了」
而不是「数据缺了」。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import metrics, store


def _fail(code: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "error_code": code, "message": message}


def eval_run(kp_id: str, artifact: Any) -> Dict[str, Any]:
    """出一份四分报告。无题集 → E_EVAL_MISSING（T803 负例门禁就查这个）。"""
    if not kp_id:
        return _fail("E_INPUT", "kp_id 不能为空")
    try:
        return metrics.eval_run(kp_id, artifact)
    except store.EvalError as e:
        return _fail(e.code, e.message)
    except store.DataRootError as e:
        return _fail(e.code, e.message)


def eval_validate(subject: Optional[str] = None) -> Dict[str, Any]:
    """结构校验 + 覆盖进度 + 训练集互斥，一次出全。"""
    try:
        out = store.validate_all(subject)
        iso = store.check_isolation()
        out["isolation"] = iso
        if not iso["ok"]:
            out["ok"] = False
            out["findings"].extend(iso["findings"])
        return out
    except store.DataRootError as e:
        return _fail(e.code, e.message)


def eval_list(subject: Optional[str] = None) -> Dict[str, Any]:
    """列题集清单（含 digest），供上游判断能力边界。"""
    try:
        return metrics.list_sets(subject)
    except store.DataRootError as e:
        return _fail(e.code, e.message)

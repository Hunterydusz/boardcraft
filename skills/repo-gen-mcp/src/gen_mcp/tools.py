"""三个工具：`gen_outline` / `gen_script` / `gen_board`。

共同的三条纪律（T806 验收全压在这三条上）：

1. **缺适配器不是失败**：走基座 + `degraded:true` + `E_ADAPTER_MISSING`，链路不许断。
2. **端点不可用时也不断**：降级到确定性模板，并在 `provider.mode=offline` 里写清楚，
   不冒充模型产出。
3. **脚本里的数字只能来自 calc 占位**：`gen_script` 出口就拦，`gen_board` 复用同一套 lint，
   不在两个地方各判一次。
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

from . import board as board_mod
from . import llm, manifest, script_lint

E_BAD_ARGS = "E_BAD_ARGS"


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _adapter_for(subject: str) -> Dict[str, Any]:
    man = manifest.load()
    ad, code = manifest.resolve(subject, man)
    return {"adapter": ad, "adapter_error": code, "manifest_path": man.get("_path")}


def gen_outline(subject: str, kp_ids: List[str], title: str = "") -> Dict[str, Any]:
    """产出教学设计骨架：每考点一个节点 + 三个要点。

    刻意不读考点本体：本包在公开集里也要能跑。要点内容由调用方在 prompt 侧补充，
    http 模式下模型自己会去抓，offline 模式下给确定性占位文本并标明。
    """
    if not subject:
        return {"ok": False, "error_code": E_BAD_ARGS, "message": "subject 必填"}
    if not kp_ids:
        return {"ok": False, "error_code": E_BAD_ARGS, "message": "kp_ids 不能为空"}

    a = _adapter_for(subject)
    provider = llm.from_env()
    warnings: List[str] = []
    if a["adapter_error"]:
        warnings.append(f"{a['adapter_error']}：{subject} 无可用适配器，使用基座")

    nodes = [{"kp_id": k, "heading": f"考点 {k}", "points": ["定义", "常见错误", "例题"]}
             for k in kp_ids]
    mode = "offline"

    if provider.mode == "http":
        prompt = (f"你是 CPA {subject} 讲师。为考点 {', '.join(kp_ids)} 产出教学设计骨架，"
                  f"每考点 3 个要点，只输出 JSON：{{\"title\":...,\"nodes\":[{{\"kp_id\":...,"
                  f"\"heading\":...,\"points\":[...]}}]}}")
        text, code, meta = llm.chat(provider, [{"role": "user", "content": prompt}])
        if code is None:
            import json
            try:
                data = json.loads(text)
                if isinstance(data, dict) and isinstance(data.get("nodes"), list) and data["nodes"]:
                    nodes = data["nodes"]
                    title = title or str(data.get("title") or "")
                    mode = "http"
                else:
                    warnings.append("E_LLM_BAD_OUTPUT：模型输出结构不符，回落模板")
            except json.JSONDecodeError:
                warnings.append("E_LLM_BAD_OUTPUT：模型输出不是 JSON，回落模板")
        else:
            warnings.append(f"{code}：端点调用失败，回落确定性模板")

    return {
        "ok": True,
        "degraded": bool(a["adapter_error"]) or mode == "offline",
        # error_code 只表示"这次调用失败"；适配器缺席是降级原因，单列 adapter_error，
        # 否则调用方没法区分"出错了"和"降级但能用"。
        "error_code": None,
        "adapter_error": a["adapter_error"],
        "adapter": (a["adapter"] or {}).get("id"),
        "provider": {**provider.describe(), "mode": mode},
        "warnings": warnings,
        "outline": {"title": title or f"{subject} 教学设计骨架", "subject": subject,
                    "kp_ids": list(kp_ids), "nodes": nodes},
    }


def _offline_script(subject: str, kp_ids: List[str], calcs: List[Dict[str, Any]],
                    no_formula: bool) -> str:
    """确定性脚本模板。每个 calc 变成一句带占位的话，正文不放任何数字。"""
    lines = [f"## {subject} · {'、'.join(kp_ids)}", "本页覆盖考点的定义与判断口径。"]
    if calcs:
        for c in calcs:
            fid = str(c.get("formula_id") or "").strip()
            inputs = c.get("inputs") or {}
            blob = ",".join(f"{k}={v}" for k, v in inputs.items())
            lines.append(f"按公式计算：{{{{calc:{fid}|{blob}}}}}，结果以该块为准。")
    elif no_formula:
        lines.append("本考点不含计算，结论以准则条文为准。")
    return "\n".join(lines) + "\n"


def gen_script(subject: str, kp_ids: List[str],
               calcs: Optional[List[Dict[str, Any]]] = None,
               no_formula: bool = False,
               outline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """产出讲稿。出口即判契约：要么有 calc 占位，要么显式声明无公式。

    `calcs` 与 `no_formula` 必须二选一。两个都不给就是"没想清楚这个考点算不算数"，
    这时返回 E_NO_CALC_PLACEHOLDER 比默默生成一段没数字的稿子有用。
    """
    if not subject:
        return {"ok": False, "error_code": E_BAD_ARGS, "message": "subject 必填"}
    if not kp_ids:
        return {"ok": False, "error_code": E_BAD_ARGS, "message": "kp_ids 不能为空"}
    calcs = calcs or []
    if not calcs and not no_formula:
        return {"ok": False, "error_code": script_lint.E_NO_CALC_PLACEHOLDER,
                "message": "既未给 calcs，也未声明 no_formula=True：先确定这个考点有没有公式"}
    if calcs and no_formula:
        return {"ok": False, "error_code": script_lint.E_CONTRACT_CONFLICT,
                "message": "calcs 与 no_formula 不能同时给"}

    a = _adapter_for(subject)
    provider = llm.from_env()
    warnings: List[str] = []
    if a["adapter_error"]:
        warnings.append(f"{a['adapter_error']}：{subject} 无可用适配器，使用基座")

    text = _offline_script(subject, kp_ids, calcs, no_formula)
    mode = "offline"

    if provider.mode == "http":
        must = ("正文不得出现任何半角阿拉伯数字（年份/日期除外），数字一律写成 "
                "{{calc:公式id|键=值,...}} 占位") if not no_formula else "本考点无计算，正文不得出现半角阿拉伯数字"
        prompt = (f"你是 CPA {subject} 讲师，为考点 {', '.join(kp_ids)} 写一页讲稿。"
                  f"标题行以 '## ' 开头，其余为要点。硬约束：{must}。"
                  + (f"必须使用这些公式与入参：{calcs}" if calcs else ""))
        out, code, meta = llm.chat(provider, [{"role": "user", "content": prompt}])
        if code is None and out.strip():
            text, mode = out, "http"
        else:
            warnings.append(f"{code or 'E_LLM_BAD_OUTPUT'}：端点未给出可用文本，回落确定性模板")

    lint = script_lint.lint(text, no_formula=no_formula)
    ok = bool(lint["ok"])
    return {
        "ok": ok,
        "degraded": bool(a["adapter_error"]) or mode == "offline",
        "error_code": None if ok else lint["code"],
        "adapter_error": a["adapter_error"],
        "adapter": (a["adapter"] or {}).get("id"),
        "provider": {**provider.describe(), "mode": mode},
        "warnings": warnings + ([] if ok else [lint["message"]]),
        "script": {"subject": subject, "kp_ids": list(kp_ids), "no_formula": bool(no_formula),
                   "text": text, "calcs": lint["calcs"]},
        "lint": lint,
        "outline": outline,
    }


def gen_board(subject: str, kp_ids: List[str], script_text: str, out_dir: str,
              title: str = "", no_formula: bool = False,
              created_at: str = "") -> Dict[str, Any]:
    """产出 `board.json` 并写盘。写盘前后都查"只有一份"，不给自己留例外。"""
    if not out_dir:
        return {"ok": False, "error_code": E_BAD_ARGS, "message": "out_dir 必填"}
    lint = script_lint.lint(script_text, no_formula=no_formula)
    if not lint["ok"]:
        return {"ok": False, "error_code": lint["code"], "message": lint["message"],
                "lint": lint}

    a = _adapter_for(subject)
    b = board_mod.build(subject, kp_ids, script_text, title=title,
                        adapter=a["adapter"], degraded=bool(a["adapter_error"]),
                        created_at=created_at or _now())
    res = board_mod.write(out_dir, b)
    if not res["ok"]:
        return {"ok": False, "error_code": res["code"], "message": res["message"]}
    return {
        "ok": True,
        "degraded": bool(a["adapter_error"]),
        "error_code": None,
        "adapter_error": a["adapter_error"],
        "adapter": (a["adapter"] or {}).get("id"),
        "path": res["path"],
        "board_id": res["board_id"],
        "slides": len(b["slides"]),
        "calcs": sum(len(s["calcs"]) for s in b["slides"]),
        "needs_calc": b["meta"]["needs_calc"],
        "board": b,
    }

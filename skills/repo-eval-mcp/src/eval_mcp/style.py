"""表述规范分：规则打分，不用模型打分（BC-KML-001 §7.2）。

为什么不用模型：用模型评估模型是自我循环，基座一升级「分」也跟着漂，
无法区分「板书变好」还是「评委变松」。规则打分虽然笨，但可复现、可追溯、
可被任何人重算一遍。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

# 阿拉伯数字（含千分位、小数）才算「出现数值」，中文数字不算——
# 板书里的「四类」「五种」是量词，不是金额。
NUM_RE = re.compile(r"[0-9][0-9,]*\.?[0-9]*")


def text_of(obj: Any) -> str:
    """把 artifact 里所有字符串值摊平成一段文本。

    只看字符串，不看键名与结构：评的是「写出来的话」，不是「JSON 长什么样」。
    """
    buf: List[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, str):
            buf.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return "\n".join(buf)


def score(text: str, rules: Dict[str, Any]) -> Dict[str, Any]:
    """按 must_terms / must_not / units 三组规则算分。

    分子：命中必现术语 + 未触禁用表述 + 单位合规
    分母：三组规则的总项数（单位的合规性算 1 项）
    没有任何规则时返回 1.0 且 scored=False，避免「没规则=满分」被误读成「写得好」。
    """
    must_terms: List[str] = list(rules.get("must_terms") or [])
    must_not: List[str] = list(rules.get("must_not") or [])
    units: List[str] = list(rules.get("units") or [])

    has_number = bool(NUM_RE.search(text))

    hit: List[str] = []
    miss: List[str] = []
    for term in must_terms:
        (hit if term in text else miss).append(term)

    forbidden_hit: List[str] = [t for t in must_not if t in text]

    unit_ok = True
    if units and has_number:
        unit_ok = any(u in text for u in units)

    denom = len(must_terms) + len(must_not) + (1 if units else 0)
    if denom == 0:
        return {"score": 1.0, "scored": False, "denominator": 0,
                "hit_terms": [], "miss_terms": [], "forbidden_hits": [], "unit_ok": True}

    # 分子必须与分母逐项对齐：只有分母里真的含「单位合规」这一项时，分子才能为它加分。
    # 早先这里无条件 +1，导致没有 units 规则时分子比分母多 1（2 术语 + 1 禁用 = 3 项，
    # 却算出 4/3 = 1.3333），分数破 1 会让看板色阶与阈值判断全部失真。
    num = len(hit) + (len(must_not) - len(forbidden_hit)) + (1 if (units and unit_ok) else 0)
    return {
        "score": round(num / denom, 4),
        "scored": True,
        "denominator": denom,
        "hit_terms": hit,
        "miss_terms": miss,
        "forbidden_hits": forbidden_hit,
        "unit_ok": unit_ok,
        "has_number": has_number,
    }

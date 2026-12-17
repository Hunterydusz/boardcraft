"""脚本契约：数字必须走 `{{calc:}}` 占位，正文里不许出现裸数字。

这是 T806 唯一的"内容正确性"闸，所以规则要能被一句话说清、且误报要低：

> 正文里的半角阿拉伯数字，除**年份与日期**、**考点编号**外，一律视为裸数字。

为什么放行年份：`《会计法》2024 年修正` 这种是引用性年份，不是算出来的数，
逼它走 calc 只会让人把年份删掉。为什么放行考点编号：`kp-acc-03-02` 是标识符，
题干标题里必然出现，它不属于"算出来的数"。为什么其它数字一个不留：`192000 元` 这类
必然是某条公式的结果，留在正文里就脱离了可复算链路，正是 AC-10/AC-11 要拦的。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

FORMULA_RE = r"[a-z]{2,3}-[a-z0-9]+(?:-[a-z0-9]+)*"
PLACEHOLDER = re.compile(r"\{\{calc:(" + FORMULA_RE + r")(?:\|([^{}]*))?\}\}")
# 年份（1900–2099）与 ISO 日期：允许裸出现，属于引用而非计算
YEAR_OR_DATE = re.compile(r"\b(?:19|20)\d{2}(?:-\d{2}-\d{2})?\b")
# 考点编号是标识符，标题里必然带数字（kp-acc-03-02），不当作正文数字
KPO_REF = re.compile(r"\bkp-[a-z]{2,3}-\d{2}-\d{2}(?:-[a-z0-9]+)*\b")
DIGIT = re.compile(r"[0-9]")

E_PLACEHOLDER_MALFORMED = "E_PLACEHOLDER_MALFORMED"
E_BARE_NUMBER = "E_BARE_NUMBER"
E_NO_CALC_PLACEHOLDER = "E_NO_CALC_PLACEHOLDER"
E_CONTRACT_CONFLICT = "E_CONTRACT_CONFLICT"


@dataclass
class CalcRef:
    formula_id: str
    inputs: Dict[str, Any] = field(default_factory=dict)
    raw: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {"formula_id": self.formula_id, "inputs": self.inputs, "raw": self.raw}


def _parse_inputs(blob: Optional[str]) -> Tuple[Dict[str, Any], List[str]]:
    """`cost=1000000,useful_life=5` → {"cost": 1000000, ...}；不合法就记下来。"""
    out: Dict[str, Any] = {}
    bad: List[str] = []
    if not blob:
        return out, bad
    for part in blob.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            bad.append(f"入参未写成 key=value：{part}")
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if not k:
            bad.append(f"入参名为空：{part}")
            continue
        try:
            out[k] = int(v) if re.fullmatch(r"-?\d+", v) else float(v)
        except ValueError:
            bad.append(f"入参值不是数字：{k}={v}")
    return out, bad


def extract(text: str) -> List[CalcRef]:
    refs: List[CalcRef] = []
    for m in PLACEHOLDER.finditer(text or ""):
        inputs, _bad = _parse_inputs(m.group(2))
        refs.append(CalcRef(formula_id=m.group(1), inputs=inputs, raw=m.group(0)))
    return refs


def lint(text: str, no_formula: bool = False, require_formula: bool = True) -> Dict[str, Any]:
    """返回 {ok, code, message, position, calcs}。`position` 给行号，便于直接改。"""
    text = text or ""
    calcs = extract(text)

    # 1) 占位符自身是否闭合正常：数一下 {{calc: 的出现次数与合法匹配数
    opened = text.count("{{calc:")
    if opened != len(calcs):
        return {"ok": False, "code": E_PLACEHOLDER_MALFORMED,
                "message": f"有 {opened - len(calcs)} 个 {{{{calc:}}}} 占位未闭合或格式不对",
                "position": None, "calcs": [c.as_dict() for c in calcs]}

    # 2) 声明与实际必须一致，否则下游不知道该不该等 calc
    if no_formula and calcs:
        return {"ok": False, "code": E_CONTRACT_CONFLICT,
                "message": "声明 no_formula 却写了 calc 占位：要么删声明，要么删占位",
                "position": None, "calcs": [c.as_dict() for c in calcs]}

    # 3) 剥离占位、考点编号与年份后，正文不许再有半角数字。
    #    这一步排在"缺占位"之前：既没有占位又写了裸数字时，指出"第 N 行这个数没来源"
    #    比笼统说"你没有占位"更能直接改。
    stripped = PLACEHOLDER.sub(" ", text)
    stripped = KPO_REF.sub(" ", stripped)
    stripped = YEAR_OR_DATE.sub(" ", stripped)
    for lineno, line in enumerate(stripped.splitlines(), 1):
        if DIGIT.search(line):
            snippet = line.strip()
            if len(snippet) > 60:
                at = DIGIT.search(line).start()  # type: ignore[union-attr]
                snippet = line[max(0, at - 20): at + 40].strip()
            return {"ok": False, "code": E_BARE_NUMBER,
                    "message": f"第 {lineno} 行出现裸数字（应为 {{{{calc:公式id|入参}}}}）：{snippet}",
                    "position": lineno, "calcs": [c.as_dict() for c in calcs]}

    # 4) 计算型考点必须给数字来源
    if require_formula and not no_formula and not calcs:
        return {"ok": False, "code": E_NO_CALC_PLACEHOLDER,
                "message": "既没声明 no_formula，也没有 calc 占位：计算型考点必须给出数字来源",
                "position": None, "calcs": []}

    return {"ok": True, "code": None, "message": "通过：数字全部来自 calc 占位",
            "position": None, "calcs": [c.as_dict() for c in calcs]}

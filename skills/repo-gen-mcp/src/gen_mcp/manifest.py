"""适配器清单：一个科目对一个适配器；缺了要能说清"缺的是哪个、现在顶不顶得住"。

清单只存**元信息**（适配器 id、状态、评测快照指针），模型名与密钥一律走环境变量。
理由：清单要进公开集（`config/adapters/**` 判 PUBLIC），把模型名写进去等于把
"我们用了哪家、哪个尺寸"变成对外信息；而密钥写进去就是事故。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .paths import find_manifest

SUBJECTS = ("acc", "aud", "fm", "eco", "tax", "str")

# 只有 ready 才敢按"该科目专属适配器"对待；stub/训练中一律当没有，走基座并标 degraded。
READY = "ready"

E_MANIFEST_MISSING = "E_MANIFEST_MISSING"
E_ADAPTER_MISSING = "E_ADAPTER_MISSING"


def load(path: Optional[Path] = None) -> Dict[str, Any]:
    """读清单。读不到不抛异常——缺清单是正常运行态之一（新环境还没配）。"""
    p = path or find_manifest()
    if not p or not Path(p).is_file():
        return {"schema_version": "1.0.0", "base": {}, "adapters": [], "_path": None}
    data = json.loads(Path(p).read_text(encoding="utf-8"))
    data["_path"] = str(Path(p))
    return data


def adapters_by_subject(man: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for a in man.get("adapters") or []:
        s = str(a.get("subject") or "").strip()
        if s:
            out[s] = a
    return out


def resolve(subject: str, man: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """返回 (可用适配器, 错误码)。

    三种情况要分开：
    - 清单里没有这个科目 → E_ADAPTER_MISSING（配置漏了）
    - 有但 status 不是 ready → E_ADAPTER_MISSING（还没训完，等同没有）
    - 有且 ready → 正常返回
    混成一种码的话，运维分不清"该配没配"和"配了还没好"。
    """
    man = man if man is not None else load()
    a = adapters_by_subject(man).get(subject)
    if not a:
        return None, E_ADAPTER_MISSING
    if str(a.get("status") or "").strip() != READY:
        return None, E_ADAPTER_MISSING
    return a, None


def audit(man: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """清单自检：六科是否都有条目、base 是否声明了环境变量名、有无重复科目。"""
    man = man if man is not None else load()
    probs: List[str] = []
    if not man.get("_path"):
        probs.append(f"{E_MANIFEST_MISSING}：找不到 config/adapters/manifest.json")
    base = man.get("base") or {}
    for key in ("endpoint_env", "model_env"):
        if not str(base.get(key) or "").strip():
            probs.append(f"base.{key} 未声明（模型名与端点必须走环境变量，不入库）")

    seen: Dict[str, int] = {}
    rows = []
    for a in man.get("adapters") or []:
        s = str(a.get("subject") or "")
        seen[s] = seen.get(s, 0) + 1
        if s not in SUBJECTS:
            probs.append(f"未知科目短码：{s or '(空)'}")
        if not str(a.get("id") or "").strip():
            probs.append(f"{s}：缺 adapter id")
        rows.append({"subject": s, "id": a.get("id"), "status": a.get("status"),
                     "version": a.get("version"), "ready": a.get("status") == READY})
    for s in SUBJECTS:
        if s not in seen:
            probs.append(f"{s}：清单缺该科目条目")
        elif seen[s] > 1:
            probs.append(f"{s}：重复登记 {seen[s]} 次")
    return {"ok": not probs, "problems": probs, "adapters": rows,
            "manifest": man.get("_path"), "base": base}

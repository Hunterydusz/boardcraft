"""golden set 的读取、结构校验与隔离校验。

三件事：
1. 定位并加载 `data/goldenset/gs-*.json`；找不到 → `E_EVAL_MISSING`（这是 T803 的负例门禁）。
2. 结构校验（GS-xx 规则）：规模下限、id 一致性、rubric/source 完整、公式 id 是否已登记。
3. 与训练集互斥（BC-KML-001 §9.1）：路径级 + digest 级双查。

设计取舍：本模块**不判断会计口径对错**，只判断「题集是否具备可评的形态」。
口径对不对是人工校对（T802）与 golden set 复核的事，机器不该冒充。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import paths

SUBJECTS = ("acc", "aud", "fm", "eco", "tax", "str")
MIN_ITEMS = 8
MIN_CALC_ITEMS = 2

ITEM_ID_RE_PREFIX = "gs-"


class EvalError(Exception):
    """带错误码的失败；server 层转成 error_code 字段。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def digest_of(path: Path) -> str:
    """文件级 sha256，用于与训练集做 digest 互斥校验。"""
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def iter_gs_files() -> List[Path]:
    """所有题集文件，按文件名排序（保证输出稳定）。"""
    d = paths.goldenset_dir()
    if not d.is_dir():
        return []
    return sorted(d.glob("gs-*.json"))


def find_gs_path(kp_id: str) -> Path:
    """按 kp_id 找题集文件：约定文件名 `<gs_id>.json`，gs_id 前缀含 kp 的章-序。

    不做「模糊匹配」——宁可报缺，也不许拿别的考点的题集凑数。
    """
    if not kp_id.startswith("kp-"):
        raise EvalError("E_INPUT", f"kp_id 格式不对：{kp_id}")
    # kp-acc-19-02 → gs-acc-19-02-v*.json
    _, subject, ch, seq = kp_id.split("-")[:4]
    prefix = f"gs-{subject}-{ch}-{seq}-v"
    for p in iter_gs_files():
        if p.name.startswith(prefix):
            return p
    raise EvalError("E_EVAL_MISSING", f"考点 {kp_id} 还没有 golden set（找 {prefix}*.json）")


def load_gs(kp_id: str) -> Tuple[Dict[str, Any], Path]:
    """加载并做最小结构检查；返回 (doc, path)。"""
    p = find_gs_path(kp_id)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise EvalError("E_EVAL_MALFORMED", f"{p.name} 不是合法 JSON：{e}") from e
    if not isinstance(doc, dict):
        raise EvalError("E_EVAL_MALFORMED", f"{p.name} 顶层必须是对象")
    return doc, p


def registered_formula_ids() -> Optional[set]:
    """读公式注册表；注册表不存在时返回 None（表示「无从判断」，不算错）。"""
    p = paths.data_root() / "formulas" / "registry.json"
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    ids = set()
    for f in doc.get("formulas", []) if isinstance(doc, dict) else []:
        if isinstance(f, dict) and f.get("formula_id"):
            ids.add(f["formula_id"])
    return ids


def kp_has_formulas(kp_id: str) -> bool:
    """该考点本体是否登记了公式；决定「计算题 ≥2」是否适用。"""
    parts = kp_id.split("-")
    if len(parts) < 4:
        return False
    p = paths.kpo_dir() / parts[1] / f"{kp_id}.json"
    if not p.is_file():
        return False
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return bool(doc.get("formulas"))


def validate_doc(doc: Dict[str, Any], path: Path) -> List[Dict[str, str]]:
    """结构校验，返回 findings（level=error/warn）。规则码 GS-xx。"""
    out: List[Dict[str, str]] = []

    def err(code: str, msg: str, level: str = "error") -> None:
        out.append({"code": code, "level": level, "message": msg})

    # GS-01 必填字段
    for key in ("schema_version", "gs_id", "kp_id", "subject", "items"):
        if key not in doc:
            err("GS-01", f"缺必填字段 {key}")
    if out:
        return out  # 结构缺到无法继续，直接返回

    if doc["schema_version"] != "1.0.0":
        err("GS-01", f"schema_version 必须为 1.0.0，实际 {doc['schema_version']}")

    gs_id = str(doc["gs_id"])
    kp_id = str(doc["kp_id"])
    subject = str(doc["subject"])

    # GS-02 gs_id / kp_id / subject 三者前缀必须同源
    if subject not in SUBJECTS:
        err("GS-02", f"subject 非法：{subject}")
    if not gs_id.startswith(f"gs-{subject}-"):
        err("GS-02", f"gs_id={gs_id} 与 subject={subject} 不匹配")
    if not kp_id.startswith(f"kp-{subject}-"):
        err("GS-02", f"kp_id={kp_id} 与 subject={subject} 不匹配")
    if gs_id.replace("gs-", "kp-").split("-v")[0] != kp_id:
        err("GS-02", f"gs_id={gs_id} 与 kp_id={kp_id} 不同源")

    # GS-03 文件名必须等于 gs_id.json（否则 find_gs_path 的 prefix 匹配会漂）
    if path.name != f"{gs_id}.json":
        err("GS-03", f"文件名应为 {gs_id}.json，实际 {path.name}")

    items = doc.get("items") or []
    if not isinstance(items, list):
        err("GS-01", "items 必须是数组")
        return out

    # GS-04 规模下限
    if len(items) < MIN_ITEMS:
        err("GS-04", f"题量 {len(items)} < 下限 {MIN_ITEMS}")

    calc_n = sum(1 for it in items if isinstance(it, dict) and it.get("type") == "calculation")
    # GS-05 计算题下限：只对登记了公式的考点强制
    if kp_has_formulas(kp_id):
        if calc_n < MIN_CALC_ITEMS:
            err("GS-05", f"该考点已登记公式，计算题 {calc_n} < 下限 {MIN_CALC_ITEMS}")
    elif calc_n < MIN_CALC_ITEMS:
        err("GS-05", f"未登记公式的考点计算题偏少（{calc_n}），仅提示", level="warn")

    seen = set()
    registry = registered_formula_ids()
    for it in items:
        if not isinstance(it, dict):
            err("GS-06", "items 里有非对象元素")
            continue
        item_id = str(it.get("item_id", ""))
        # GS-06 唯一
        if item_id in seen:
            err("GS-06", f"item_id 重复：{item_id}")
        seen.add(item_id)
        # GS-07 id 同源
        if not item_id.startswith(f"gs-{subject}-"):
            err("GS-07", f"item_id={item_id} 与 subject={subject} 不匹配")
        # GS-08 必须覆盖本考点
        kp_ids = it.get("kp_ids") or []
        if not kp_ids:
            err("GS-08", f"{item_id} 的 kp_ids 为空")
        elif kp_id not in kp_ids:
            err("GS-08", f"{item_id} 的 kp_ids 未包含本考点 {kp_id}")
        # GS-09 评分点
        if not it.get("rubric"):
            err("GS-09", f"{item_id} 缺 rubric")
        # GS-10 难度
        d = it.get("difficulty")
        if not isinstance(d, int) or not (1 <= d <= 5):
            err("GS-10", f"{item_id} difficulty 必须是 1..5 的整数")
        # GS-11 来源
        if not str(it.get("source", "")).strip():
            err("GS-11", f"{item_id} 缺 source")
        # GS-12 引用公式必须已登记
        exp = it.get("expects") or {}
        calc = exp.get("calc") or {}
        fid = calc.get("formula_id")
        if fid and registry is not None and fid not in registry:
            err("GS-12", f"{item_id} 引用未登记公式 {fid}")

    return out


def validate_all(subject: Optional[str] = None) -> Dict[str, Any]:
    """全库校验 + 覆盖进度。覆盖总数从 data/kpo/<subject>/*.json 数出来。"""
    files = iter_gs_files()
    findings: List[Dict[str, str]] = []
    by_kp: List[Dict[str, Any]] = []
    covered = 0

    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            findings.append({"code": "GS-00", "level": "error",
                             "message": f"{p.name} 不是合法 JSON：{e}"})
            continue
        f = validate_doc(doc, p)
        findings.extend(f)
        kp = str(doc.get("kp_id", ""))
        if subject and doc.get("subject") != subject:
            continue
        items = doc.get("items") or []
        calc_n = sum(1 for it in items if isinstance(it, dict) and it.get("type") == "calculation")
        ok = not any(x["level"] == "error" for x in f)
        covered += 1 if ok else 0
        by_kp.append({
            "kp_id": kp,
            "file": p.name,
            "items": len(items),
            "calculations": calc_n,
            "digest": digest_of(p)[:12],
            "ok": ok,
        })

    # 分母：本体里实际存在的考点数
    expected = 0
    subjects = [subject] if subject else list(SUBJECTS)
    for s in subjects:
        d = paths.kpo_dir() / s
        if d.is_dir():
            expected += len([x for x in d.glob("kp-*.json")])

    errors = [x for x in findings if x["level"] == "error"]
    return {
        "ok": not errors,
        "subject": subject or "all",
        "stats": {
            "covered": covered,
            "expected": expected,
            "missing": max(expected - covered, 0),
            "items": sum(x["items"] for x in by_kp),
            "errors": len(errors),
            "warnings": len(findings) - len(errors),
        },
        "by_kp": by_kp,
        "findings": findings,
    }


def check_isolation() -> Dict[str, Any]:
    """golden set 与训练集互斥校验（BC-KML-001 §9.1）。

    两条判据：
    1. 路径级：训练清单里任何 uri 落到 goldenset 目录内 → 泄漏。
    2. digest 级：训练清单登记的 digest 与任一题集文件 digest 相同 → 泄漏。
    训练清单不存在时，视为「暂无训练集」，通过但不假装检查过。
    """
    gs_paths = iter_gs_files()
    gs_digests = {digest_of(p): p.name for p in gs_paths}
    train = paths.train_dir()
    manifest = train / "manifest.json"

    if not train.is_dir() or not manifest.is_file():
        return {"ok": True, "checked": False, "skipped": "训练集清单不存在",
                "findings": []}

    findings: List[Dict[str, str]] = []
    try:
        doc = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {"ok": False, "checked": False,
                "findings": [{"code": "E_DATA_LEAK", "level": "error",
                              "message": f"训练清单不是合法 JSON：{e}"}]}

    gs_dir = paths.goldenset_dir().resolve()
    for f in doc.get("files", []) if isinstance(doc, dict) else []:
        uri = str(f.get("uri", "")) if isinstance(f, dict) else ""
        if not uri:
            continue
        try:
            resolved = (manifest.parent / uri).resolve()
        except OSError:
            continue
        if gs_dir in resolved.parents or resolved == gs_dir:
            findings.append({"code": "E_DATA_LEAK", "level": "error",
                             "message": f"训练清单引用了题集目录内文件：{uri}"})

    for d in doc.get("digests", []) if isinstance(doc, dict) else []:
        if d in gs_digests:
            findings.append({"code": "E_DATA_LEAK", "level": "error",
                             "message": f"训练集 digest 与题集 {gs_digests[d]} 相同"})

    return {"ok": not findings, "checked": True, "findings": findings}

"""技能资产校验：skills/{skill_id}/ 五件套 + 枚举漂移 + 评估集执行。

设计要点：
- **结构校验**：五件套齐全、skill.json 过元 schema、eval_cases.json 过元 schema；
- **漂移校验**：schema.json 里的枚举（布局 / 元素类型 / 卡片状态 / 依赖名）与
  ``board_gen`` / ``deps`` / ``common`` 的真实常量逐项比对，代码改了而技能没改即 ERROR；
- **评估执行**：``--run-eval`` 按 eval_cases.json 跑样例——正向样例必须过、负向样例必须被拦下。

用法::

    python scripts/skill_check.py                # 结构 + 漂移
    python scripts/skill_check.py --run-eval     # 追加跑评估集
    python scripts/skill_check.py --json         # 机读输出

退出码：存在 ERROR → 1；否则 0。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import common

SKILLS_DIR = common.ROOT / "skills"
SKILL_SCHEMA = SKILLS_DIR / "_schema" / "skill.schema.json"
EVAL_SCHEMA = SKILLS_DIR / "_schema" / "eval-cases.schema.json"

REQUIRED_FILES = ("skill.json", "system_prompt.md", "schema.json", "eval_cases.json")
CARD_STATUSES = {"draft", "stable", "needs_review", "archived"}
PLACEHOLDER_RE = re.compile(r"TODO|xxx|待补|待核验")
# 规则正文里「标注待核验」是要求的行为，不算未完成占位；只拦 TODO / 待补 这类真占位
PROMPT_PLACEHOLDER_RE = re.compile(r"TODO|FIXME|XXX|待补")
MIN_PROMPT_CHARS = 200
STAGE_GROUPS = {"render": "RENDER_DEPS", "audio": "AUDIO_DEPS", "compose": "COMPOSE_DEPS"}


# --------------------------------------------------------------------------- #
# 最小 JSON Schema 校验器（只支持本项目用到的关键字，零第三方依赖）
# --------------------------------------------------------------------------- #
_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
}


def _type_ok(value: Any, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    expect = _TYPES.get(name)
    if expect is None:
        return True
    if expect is bool:
        return isinstance(value, bool)
    return isinstance(value, expect)


def _resolve_ref(ref: str, root: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not ref.startswith("#/"):
        return None
    node: Any = root
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, dict) else None


def validate(instance: Any, schema: Dict[str, Any], root: Optional[Dict[str, Any]] = None,
             path: str = "$") -> List[str]:
    """按 schema 校验实例，返回问题列表（空列表表示通过）。"""
    if not isinstance(schema, dict):
        return []
    root = root if root is not None else schema
    issues: List[str] = []

    if "$ref" in schema:
        target = _resolve_ref(str(schema["$ref"]), root)
        if target is None:
            return [f"{path}: 无法解析 $ref `{schema['$ref']}`"]
        return validate(instance, target, root, path)

    declared = schema.get("type")
    if declared is not None:
        names = declared if isinstance(declared, list) else [declared]
        if not any(_type_ok(instance, str(n)) for n in names):
            return [f"{path}: 类型应为 {'/'.join(map(str, names))}，实际 {type(instance).__name__}"]

    if "const" in schema and instance != schema["const"]:
        issues.append(f"{path}: 取值应为 `{schema['const']}`，实际 `{instance}`")

    if "enum" in schema:
        allowed = schema["enum"]
        if instance not in allowed:
            issues.append(f"{path}: 取值 `{instance}` 不在枚举 {allowed} 内")

    if isinstance(instance, str):
        pattern = schema.get("pattern")
        if pattern and not re.search(pattern, instance):
            issues.append(f"{path}: `{instance}` 不匹配 {pattern}")
        if "minLength" in schema and len(instance) < schema["minLength"]:
            issues.append(f"{path}: 长度 {len(instance)} 小于 {schema['minLength']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            issues.append(f"{path}: 元素个数 {len(instance)} 少于 {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            issues.append(f"{path}: 元素个数 {len(instance)} 多于 {schema['maxItems']}")
        items = schema.get("items")
        if isinstance(items, dict):
            for idx, item in enumerate(instance):
                issues.extend(validate(item, items, root, f"{path}[{idx}]"))

    if isinstance(instance, dict):
        for field in schema.get("required", []) or []:
            if field not in instance or instance[field] in ("", None, []):
                issues.append(f"{path}: 缺少必填字段 `{field}`")
        props = schema.get("properties") or {}
        for key, value in instance.items():
            if key in props:
                issues.extend(validate(value, props[key], root, f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                issues.append(f"{path}: 不允许出现字段 `{key}`")

    if "oneOf" in schema:
        matched = [s for s in schema["oneOf"]
                   if not validate(instance, s, root, path)]
        if len(matched) != 1:
            issues.append(f"{path}: 未命中唯一的元素类型（命中 {len(matched)} 种）")

    if "anyOf" in schema:
        if not any(not validate(instance, s, root, path) for s in schema["anyOf"]):
            issues.append(f"{path}: 未满足 anyOf 任一分支")

    return issues


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #
class Report:
    def __init__(self) -> None:
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self.skips: List[str] = []
        self.rows: List[Dict[str, Any]] = []

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def skip(self, msg: str) -> None:
        self.skips.append(msg)


# --------------------------------------------------------------------------- #
# 漂移校验：技能 schema ↔ 代码常量
# --------------------------------------------------------------------------- #
def _consts_of_union(schema: Dict[str, Any], defs: Dict[str, Any]) -> set:
    """从 oneOf 的 $ref 列表里取出每种元素的 type const。"""
    names = set()
    for branch in schema.get("oneOf", []) or []:
        ref = branch.get("$ref", "")
        node = _resolve_ref(ref, {"$defs": defs}) if ref else None
        if node:
            const = (node.get("properties") or {}).get("type", {}).get("const")
            if const:
                names.add(const)
    return names


def _diff(label: str, expected: set, actual: set) -> Optional[str]:
    if expected == actual:
        return None
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    detail = []
    if missing:
        detail.append(f"技能缺 {missing}")
    if extra:
        detail.append(f"技能多 {extra}")
    return f"{label}与代码不一致（{'；'.join(detail)}）"


def _drift_board_generate(schema: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    try:
        import board_gen
    except Exception as exc:  # pragma: no cover - 环境异常时降级为提示
        return [f"[WARN] 无法导入 board_gen 比对常量：{exc}"]
    defs = schema.get("$defs") or {}
    layouts = ((defs.get("slide") or {}).get("properties") or {}).get("layout") or {}
    msg = _diff("板书布局", set(board_gen.VALID_LAYOUTS), set(layouts.get("enum") or []))
    if msg:
        issues.append("[ERROR] " + msg)

    elements = _consts_of_union(defs.get("element") or {}, defs)
    msg = _diff("元素类型", set(board_gen.ELEMENT_TYPES), elements)
    if msg:
        issues.append("[ERROR] " + msg)

    tones = ((defs.get("callout") or {}).get("properties") or {}).get("tone") or {}
    msg = _diff("callout.tone", set(board_gen.CALLOUT_TONES), set(tones.get("enum") or []))
    if msg:
        issues.append("[ERROR] " + msg)

    slide_required = set((defs.get("slide") or {}).get("required") or [])
    msg = _diff("slide 必填字段", set(board_gen.SLIDE_REQUIRED), slide_required)
    if msg:
        issues.append("[ERROR] " + msg)

    meta_required = set(((schema.get("properties") or {}).get("meta") or {}).get("required") or [])
    msg = _diff("meta 必填字段", set(board_gen.META_REQUIRED), meta_required)
    if msg:
        issues.append("[ERROR] " + msg)

    slide_id = ((defs.get("slide") or {}).get("properties") or {}).get("slide_id") or {}
    pattern = slide_id.get("pattern")
    if not pattern or not re.search(pattern, "SLD-001") or re.search(pattern, "S1"):
        issues.append("[ERROR] slide_id 形式应为 SLD-三位数字（与 board_gen.SLIDE_ID_RE 一致）")
    return issues


def _drift_card(schema: Dict[str, Any], skill_id: str) -> List[str]:
    issues: List[str] = []
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    need = {"card_id", "type", "title", "source_id", "status", "created", "updated"}
    missing = sorted(need - required)
    if missing:
        issues.append(f"[ERROR] 卡片必填字段缺 {missing}")

    card_id = props.get("card_id") or {}
    pattern = card_id.get("pattern") or ""
    prefixes = set()
    m = re.search(r"CARD-\(([^)]+)\)", pattern)
    if m:
        prefixes = set(m.group(1).split("|"))
    else:
        m = re.search(r"CARD-([A-Z]{3})-", pattern)
        if m:
            prefixes = {m.group(1)}
    # 题卡只允许 QES 前缀；其它卡片技能必须覆盖全部五类前缀
    expect_prefixes = ({"QES"} if skill_id == "skill_question_bank_build"
                       else set(common.CARD_TYPE_PREFIX.values()))
    msg = _diff("卡片类型前缀", expect_prefixes, prefixes)
    if msg:
        issues.append("[ERROR] " + msg)

    if skill_id == "skill_question_bank_build":
        const = (props.get("type") or {}).get("const")
        if const != "question":
            issues.append("[ERROR] 题卡 type 必须固定为 `question`")
    else:
        types = set((props.get("type") or {}).get("enum") or [])
        msg = _diff("卡片类型", set(common.CARD_TYPE_PREFIX.keys()), types)
        if msg:
            issues.append("[ERROR] " + msg)

    statuses = set((props.get("status") or {}).get("enum") or [])
    msg = _diff("卡片状态", CARD_STATUSES, statuses)
    if msg:
        issues.append("[ERROR] " + msg)
    return issues


def _drift_wiki_refine(schema: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    props = schema.get("properties") or {}
    if (props.get("auto_apply") or {}).get("const") is not False:
        issues.append("[ERROR] auto_apply 必须 const false（技能不得自动落盘）")
    pattern = (props.get("target_path") or {}).get("pattern") or ""
    if "wiki/(contradictions|gaps|entities)/" not in pattern:
        issues.append("[ERROR] target_path 必须限制在 wiki/contradictions|gaps|entities 之下")
    return issues


def _drift_diagnose(schema: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    try:
        import deps
    except Exception as exc:  # pragma: no cover
        return [f"[WARN] 无法导入 deps 比对常量：{exc}"]
    props = schema.get("properties") or {}
    stages = set((props.get("stage") or {}).get("enum") or [])
    msg = _diff("渲染阶段", set(STAGE_GROUPS), stages)
    if msg:
        issues.append("[ERROR] " + msg)
    known = set()
    for const_name in STAGE_GROUPS.values():
        known |= set(getattr(deps, const_name, ()) or ())
    declared = set((((props.get("missing") or {}).get("items")) or {}).get("enum") or [])
    msg = _diff("依赖名", known, declared)
    if msg:
        issues.append("[ERROR] " + msg)
    return issues


def _drift_parse(schema: Dict[str, Any]) -> List[str]:
    """解析技能：schema 声明的引擎名 / 块类型必须覆盖 parsers.py 的真实后端与现实产物。"""
    issues: List[str] = []
    try:
        import parsers
    except Exception as exc:  # pragma: no cover
        return [f"[WARN] 无法导入 parsers 比对常量：{exc}"]

    # 引擎名以 parsers.py 中实际 return 的字面量为准，另加 markitdown（由 get_parser 选择）
    source = (common.ROOT / "scripts" / "parsers.py").read_text(encoding="utf-8")
    engines = set(re.findall(r'engine="([a-z0-9\-]+)"', source)) | {"markitdown"}
    props = schema.get("properties") or {}
    declared = set((props.get("engine") or {}).get("enum") or [])
    msg = _diff("解析引擎名", engines, declared)
    if msg:
        issues.append("[ERROR] " + msg)

    markitdown_exts = set(getattr(parsers, "MARKITDOWN_EXTS", ()) or ())
    if ".pdf" not in markitdown_exts or ".pptx" not in markitdown_exts:
        issues.append("[ERROR] parsers.MARKITDOWN_EXTS 必须覆盖 .pdf 与 .pptx")

    block_item = ((props.get("blocks") or {}).get("items") or {})
    block_props = block_item.get("properties") or {}
    block_types = set((block_props.get("type") or {}).get("enum") or [])
    msg = _diff("IR 块类型", {"heading", "para", "table", "code", "diagram"}, block_types)
    if msg:
        issues.append("[ERROR] " + msg)
    return issues


def _drift_export_pptx(schema: Dict[str, Any]) -> List[str]:
    """PPTX 导出技能：登记契约里的画布常量必须与 board_pptx 一致。"""
    issues: List[str] = []
    try:
        import board_pptx
    except Exception as exc:  # pragma: no cover
        return [f"[WARN] 无法导入 board_pptx 比对常量：{exc}"]
    canvas = ((schema.get("properties") or {}).get("canvas") or {}).get("properties") or {}
    for key, expected in (("width", board_pptx.CANVAS_W), ("height", board_pptx.CANVAS_H)):
        const = (canvas.get(key) or {}).get("const")
        if const != expected:
            issues.append(f"[ERROR] 画布 {key} 应 const {expected}（与 board_pptx 一致），实际 {const}")
    schema_const = ((schema.get("properties") or {}).get("schema") or {}).get("const")
    if schema_const != "boardcraft-pptx-export/v1":
        issues.append("[ERROR] 登记 schema 版本必须 const `boardcraft-pptx-export/v1`")
    return issues


DRIFT_RULES = {
    "skill_board_generate": _drift_board_generate,
    "skill_board_export_pptx": _drift_export_pptx,
    "skill_markdown_parse": _drift_parse,
    "skill_textbook_extract": lambda s: _drift_card(s, "skill_textbook_extract"),
    "skill_question_bank_build": lambda s: _drift_card(s, "skill_question_bank_build"),
    "skill_wiki_refine": _drift_wiki_refine,
    "skill_diagnose_render_error": _drift_diagnose,
}


# --------------------------------------------------------------------------- #
# 单个技能校验
# --------------------------------------------------------------------------- #
def _load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:
        return None, f"{path.name}: JSON 解析失败（{exc}）"


def check_skill(skill_dir: Path, skill_schema: Dict[str, Any], eval_schema: Dict[str, Any],
                run_eval: bool) -> Tuple[List[str], List[str], List[str], Dict[str, Any]]:
    errors: List[str] = []
    warnings: List[str] = []
    skips: List[str] = []
    tag = skill_dir.name

    def err(msg: str) -> None:
        errors.append(f"[{tag}] {msg}")

    def warn(msg: str) -> None:
        warnings.append(f"[{tag}] {msg}")

    for name in REQUIRED_FILES:
        if not (skill_dir / name).is_file():
            err(f"缺少文件 `{name}`")
    if not (skill_dir / "examples").is_dir():
        err("缺少目录 `examples/`")

    skill: Dict[str, Any] = {}
    if (skill_dir / "skill.json").is_file():
        data, problem = _load_json(skill_dir / "skill.json")
        if problem:
            err(problem)
        elif isinstance(data, dict):
            skill = data
            for issue in validate(data, skill_schema):
                err(f"skill.json {issue}")
            if data.get("skill_id") != tag:
                err(f"skill_id `{data.get('skill_id')}` 与目录名 `{tag}` 不一致")
            category = data.get("category")
            parent = skill_dir.parent.name
            if category and category != parent:
                err(f"category `{category}` 与父目录 `{parent}/` 不一致")
        else:
            err("skill.json 顶层必须是对象")

    prompt = skill_dir / "system_prompt.md"
    if prompt.is_file():
        text = prompt.read_text(encoding="utf-8")
        if len(text) < MIN_PROMPT_CHARS:
            warn(f"system_prompt.md 仅 {len(text)} 字，规则可能写得太薄")
        # 规则正文里常以反引号引用禁用词（如「不得出现 `TODO`」），先剥掉代码片段再判占位
        bare = re.sub(r"`[^`]*`", "", text)
        if PROMPT_PLACEHOLDER_RE.search(bare):
            warn("system_prompt.md 含 TODO/待补 之类未处理的占位")

    schema: Dict[str, Any] = {}
    if (skill_dir / "schema.json").is_file():
        data, problem = _load_json(skill_dir / "schema.json")
        if problem:
            err(problem)
        elif isinstance(data, dict):
            schema = data
            if not data.get("type") and not data.get("oneOf") and not data.get("$defs"):
                warn("schema.json 缺少 `type`，可能不是有效 JSON Schema")
        else:
            err("schema.json 顶层必须是对象")

    examples = skill_dir / "examples"
    if examples.is_dir():
        goods = sorted(p.name for p in examples.iterdir() if p.name.startswith("good-"))
        bads = sorted(p.name for p in examples.iterdir() if p.name.startswith("bad-"))
        if not goods:
            warn("examples/ 缺少正向样例（good-*）")
        if not bads:
            warn("examples/ 缺少负向样例（bad-*）")

    cases: List[Dict[str, Any]] = []
    if (skill_dir / "eval_cases.json").is_file():
        data, problem = _load_json(skill_dir / "eval_cases.json")
        if problem:
            err(problem)
        elif isinstance(data, dict):
            for issue in validate(data, eval_schema):
                err(f"eval_cases.json {issue}")
            if data.get("skill_id") != tag:
                err(f"eval_cases.skill_id `{data.get('skill_id')}` 与目录名不一致")
            if skill and data.get("version") != skill.get("version"):
                err(f"eval_cases.version `{data.get('version')}` 与 skill.json "
                    f"`{skill.get('version')}` 不一致")
            cases = [c for c in data.get("cases", []) or [] if isinstance(c, dict)]
        else:
            err("eval_cases.json 顶层必须是对象")

    for case in cases:
        target = case.get("target")
        if case.get("check") != "manual" and target and not (skill_dir / str(target)).is_file():
            err(f"评估用例 `{case.get('id')}` 的 target `{target}` 不存在")

    drift = DRIFT_RULES.get(tag)
    if drift:
        try:
            for issue in drift(schema or {}):
                if issue.startswith("[WARN]"):
                    warn(issue[len("[WARN]"):].strip())
                else:
                    err(issue.replace("[ERROR]", "").strip())
        except Exception as exc:  # pragma: no cover
            warn(f"漂移校验未完成：{exc}")
    else:
        warn("未登记的技能，跳过常量漂移校验（在 DRIFT_RULES 里补规则）")

    stats = {"auto": 0, "manual": 0, "passed": 0, "failed": 0}
    if run_eval:
        for case in cases:
            if case.get("check") == "manual":
                stats["manual"] += 1
                skips.append(f"[{tag}] {case.get('id')} 人工用例：{case.get('note', '')}")
                continue
            stats["auto"] += 1
            status, detail = run_case(skill_dir, schema, case)
            expect = case.get("expect")
            ok = (expect == "pass" and status == "pass") or (expect == "fail" and status == "fail")
            if ok:
                stats["passed"] += 1
            else:
                stats["failed"] += 1
                err(f"评估用例 `{case.get('id')}` 期望 {expect}，实际 {status}"
                    + (f"（{detail}）" if detail else ""))

    row = {"skill_id": tag, "errors": len(errors), "warnings": len(warnings),
           "cases": stats, "version": skill.get("version", ""),
           "status": skill.get("status", "")}
    return errors, warnings, skips, row


# --------------------------------------------------------------------------- #
# 评估执行
# --------------------------------------------------------------------------- #
def run_case(skill_dir: Path, schema: Dict[str, Any], case: Dict[str, Any]) -> Tuple[str, str]:
    """执行单个用例，返回 (pass|fail, 说明)。"""
    kind = case.get("check")
    target = skill_dir / str(case.get("target", ""))
    if not target.is_file():
        return "fail", "样例文件不存在"

    if kind == "board_lint":
        try:
            import board_gen
        except Exception as exc:  # pragma: no cover
            return "fail", f"无法导入 board_gen：{exc}"
        try:
            board = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            return "fail", f"板书 JSON 解析失败：{exc}"
        meta = board.get("meta") or {}
        issues = board_gen.lint_board(
            board,
            set(meta.get("source_card_ids") or []),
            set(meta.get("source_ids") or []),
        )
        errors = [i for i in issues if i.startswith("[ERROR]")]
        return ("pass" if not errors else "fail", "；".join(errors[:3]))

    if kind == "schema":
        try:
            instance = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            return "fail", f"JSON 解析失败：{exc}"
        issues = validate(instance, schema or {})
        return ("pass" if not issues else "fail", "；".join(issues[:3]))

    if kind == "card_frontmatter":
        text = target.read_text(encoding="utf-8")
        meta = common.parse_frontmatter(text)
        issues = _check_card_meta(meta, schema or {})
        return ("pass" if not issues else "fail", "；".join(issues[:3]))

    return "fail", f"未知检查类型 `{kind}`"


def _check_card_meta(meta: Dict[str, str], schema: Dict[str, Any]) -> List[str]:
    props = schema.get("properties") or {}
    issues: List[str] = []
    for field in schema.get("required", []) or []:
        if not meta.get(field):
            issues.append(f"缺少 frontmatter 字段 `{field}`")
    for field in ("type", "status"):
        allowed = (props.get(field) or {}).get("enum")
        if allowed and meta.get(field) and meta[field] not in allowed:
            issues.append(f"`{field}={meta[field]}` 不在 {allowed} 内")
    const = (props.get("type") or {}).get("const")
    if const and meta.get("type") and meta["type"] != const:
        issues.append(f"`type` 必须为 {const}")
    for field in ("card_id", "source_id"):
        pattern = (props.get(field) or {}).get("pattern")
        if pattern and meta.get(field) and not re.search(pattern, meta[field]):
            issues.append(f"`{field}={meta[field]}` 不匹配 {pattern}")
    return issues


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def _skill_dirs() -> List[Path]:
    """收集 ``skills/{category}/{skill_id}/``；摊在 ``skills/`` 根下的技能视为违规。"""
    if not SKILLS_DIR.is_dir():
        return []
    dirs: List[Path] = []
    for cat in sorted(SKILLS_DIR.iterdir()):
        if not cat.is_dir() or cat.name.startswith("_"):
            continue
        for skill in sorted(cat.iterdir()):
            if skill.is_dir() and not skill.name.startswith("_"):
                dirs.append(skill)
    return dirs


def _stray_skill_dirs() -> List[Path]:
    """直接躺在 skills/ 根目录、且带 skill.json 的目录（未归类）。"""
    if not SKILLS_DIR.is_dir():
        return []
    return [p for p in sorted(SKILLS_DIR.iterdir())
            if p.is_dir() and not p.name.startswith("_") and (p / "skill.json").is_file()]


def run(run_eval: bool, as_json: bool) -> int:
    report = Report()
    skill_schema, problem = _load_json(SKILL_SCHEMA)
    if problem or not isinstance(skill_schema, dict):
        report.error(f"读取元 schema 失败：{problem or SKILL_SCHEMA}")
        skill_schema = {}
    eval_schema, problem2 = _load_json(EVAL_SCHEMA)
    if problem2 or not isinstance(eval_schema, dict):
        report.error(f"读取评估元 schema 失败：{problem2 or EVAL_SCHEMA}")
        eval_schema = {}

    dirs = _skill_dirs()
    if not dirs:
        report.error(f"未找到任何技能目录：{SKILLS_DIR}/<category>/<skill_id>/")
    for stray in _stray_skill_dirs():
        report.error(f"技能目录 `skills/{stray.name}/` 未归类，应放到 `skills/<category>/` 下")

    for skill_dir in dirs:
        errors, warnings, skips, row = check_skill(skill_dir, skill_schema, eval_schema, run_eval)
        report.errors.extend(errors)
        report.warnings.extend(warnings)
        report.skips.extend(skips)
        report.rows.append(row)

    payload = {
        "skills": len(dirs),
        "errors": report.errors,
        "warnings": report.warnings,
        "skips": report.skips,
        "rows": report.rows,
        "run_eval": run_eval,
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"技能校验：{len(dirs)} 个技能，评估集{'已执行' if run_eval else '未执行'}")
        for row in report.rows:
            cases = row["cases"]
            tail = ""
            if run_eval:
                tail = (f"，用例 通过 {cases['passed']} / 失败 {cases['failed']}"
                        f" / 人工 {cases['manual']}")
            print(f"  - {row['skill_id']} v{row['version'] or '?'} "
                  f"[{row['status'] or '?'}] ERROR {row['errors']} / WARN {row['warnings']}{tail}")
        for msg in report.errors:
            print(f"  [ERROR] {msg}")
        for msg in report.warnings:
            print(f"  [WARN] {msg}")
        for msg in report.skips:
            print(f"  [SKIP] {msg}")
        print(f"合计：ERROR {len(report.errors)}、WARN {len(report.warnings)}、"
              f"SKIP {len(report.skips)}")
    return 1 if report.errors else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 技能资产校验（skills/ 五件套 + 漂移 + 评估集）")
    parser.add_argument("--run-eval", action="store_true", help="追加执行 eval_cases.json 的自动化用例")
    parser.add_argument("--json", action="store_true", help="输出机读 JSON")
    args = parser.parse_args()
    sys.exit(run(args.run_eval, args.json))


if __name__ == "__main__":
    main()

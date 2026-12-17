"""Bot 清单校验：bots/{bot_id}/bot.json 的结构、权限与覆盖。

三层职责划分（见 `bots/README.md`）：
- **Bot** 只声明「角色 + 挂哪些技能 + 能调哪些命令 + 禁什么」；
- **Skill** 提供方法与契约（`skills/`）；
- **boardcraft CLI** 是执行器。

本脚本校验三件事：
1. 结构与元字段（复用 ``skill_check.validate`` 的最小 JSON Schema 校验器）；
2. **权限**：技能必须 active 且分类在白名单内、命令必须是真实子命令、禁令必须覆盖全局四条；
3. **覆盖**：每个技能分类至少被一个 Bot 使用、没有两个 Bot 挂完全相同的技能集。

用法::

    python scripts/bot_check.py            # 结构 + 权限 + 覆盖
    python scripts/bot_check.py --json     # 机读输出

退出码：存在 ERROR → 1。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import boardcraft
import common
import skill_check

BOTS_DIR = common.ROOT / "bots"
SKILLS_DIR = common.ROOT / "skills"
BOT_SCHEMA = BOTS_DIR / "_schema" / "bot.schema.json"

CATEGORIES = ("extract", "compose", "curate", "diagnose")
# Bot 的禁令必须覆盖这四条全局约束（关键词匹配：Bot 只能更严，不能更松）
REQUIRED_FORBIDDEN = (
    ("raw/", "不得直写 raw/ 原始归档"),
    ("审核", "不得绕过审核"),
    ("stable", "不得自动升 stable"),
    ("SlideMaster", "不得修改 SlideMaster 与 CLI 契约"),
)
MIN_GATES = 2
VALID_CLI = set(boardcraft.COMMANDS) | {"deps"}


# --------------------------------------------------------------------------- #
# 资产索引
# --------------------------------------------------------------------------- #
def skill_index(skills_dir: Path = SKILLS_DIR) -> Dict[str, Dict[str, Any]]:
    """扫描 skills/{category}/{skill_id}/skill.json，返回 skill_id → 元信息。"""
    index: Dict[str, Dict[str, Any]] = {}
    if not skills_dir.is_dir():
        return index
    for cat in sorted(skills_dir.iterdir()):
        if not cat.is_dir() or cat.name.startswith("_"):
            continue
        for skill_dir in sorted(cat.iterdir()):
            meta_path = skill_dir / "skill.json"
            if not skill_dir.is_dir() or not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            index[skill_dir.name] = {
                "category": cat.name,
                "status": meta.get("status", ""),
                "version": meta.get("version", ""),
                "path": skill_dir,
            }
    return index


def bot_dirs(bots_dir: Path = BOTS_DIR) -> List[Path]:
    if not bots_dir.is_dir():
        return []
    return [p for p in sorted(bots_dir.iterdir())
            if p.is_dir() and not p.name.startswith("_")]


def _load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:
        return None, f"{path.name}: JSON 解析失败（{exc}）"


# --------------------------------------------------------------------------- #
# 校验逻辑（数据层，便于单测）
# --------------------------------------------------------------------------- #
def check_bot_data(tag: str, data: Dict[str, Any], schema: Dict[str, Any],
                   skills: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str], Dict[str, Any]]:
    errors: List[str] = []
    warnings: List[str] = []

    def err(msg: str) -> None:
        errors.append(f"[{tag}] {msg}")

    for issue in skill_check.validate(data, schema):
        err(f"bot.json {issue}")

    if data.get("bot_id") != tag:
        err(f"bot_id `{data.get('bot_id')}` 与目录名 `{tag}` 不一致")

    attached = data.get("skills") or []
    if len(attached) != len(set(attached)):
        err("skills 列表有重复项")

    allowed_categories = set(data.get("skill_categories") or [])
    for skill_id in attached:
        meta = skills.get(skill_id)
        if not meta:
            err(f"挂载的技能 `{skill_id}` 不存在（skills/<category>/{skill_id}/）")
            continue
        if meta["status"] != "active":
            err(f"挂载的技能 `{skill_id}` 状态为 `{meta['status']}`，Bot 只能挂 active 技能")
        if meta["category"] not in allowed_categories:
            err(f"技能 `{skill_id}` 属于 `{meta['category']}`，不在本 Bot 的 "
                f"skill_categories {sorted(allowed_categories)} 内")

    for cmd in data.get("cli_allow") or []:
        if cmd not in VALID_CLI:
            err(f"cli_allow 里的 `{cmd}` 不是 boardcraft 的真实子命令")

    forbidden_text = "；".join(data.get("forbidden") or [])
    for keyword, label in REQUIRED_FORBIDDEN:
        if keyword not in forbidden_text:
            err(f"forbidden 未覆盖全局禁令：{label}（缺关键词 `{keyword}`）")

    gates = data.get("gates") or []
    if len(gates) < MIN_GATES:
        err(f"gates 至少 {MIN_GATES} 条，当前 {len(gates)} 条")

    row = {"bot_id": tag, "name": data.get("name", ""), "status": data.get("status", ""),
           "skills": list(attached), "categories": sorted(allowed_categories),
           "cli": list(data.get("cli_allow") or [])}
    return errors, warnings, row


def check_bot(bot_dir: Path, schema: Dict[str, Any],
              skills: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str], Dict[str, Any]]:
    tag = bot_dir.name
    bot_path = bot_dir / "bot.json"
    if not bot_path.is_file():
        return [f"[{tag}] 缺少 `bot.json`"], [], {"bot_id": tag, "skills": [], "status": ""}
    data, problem = _load_json(bot_path)
    if problem:
        return [f"[{tag}] {problem}"], [], {"bot_id": tag, "skills": [], "status": ""}
    if not isinstance(data, dict):
        return [f"[{tag}] bot.json 顶层必须是对象"], [], {"bot_id": tag, "skills": [], "status": ""}
    return check_bot_data(tag, data, schema, skills)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def run(as_json: bool) -> int:
    errors: List[str] = []
    warnings: List[str] = []
    rows: List[Dict[str, Any]] = []

    schema, problem = _load_json(BOT_SCHEMA)
    if problem or not isinstance(schema, dict):
        errors.append(f"读取元 schema 失败：{problem or BOT_SCHEMA}")
        schema = {}

    skills = skill_index()
    if not skills:
        errors.append(f"未找到任何技能：{SKILLS_DIR}/<category>/<skill_id>/")

    dirs = bot_dirs()
    if not dirs:
        errors.append(f"未找到任何 Bot 目录：{BOTS_DIR}/bot-*/bot.json")

    for bot_dir in dirs:
        errs, warns, row = check_bot(bot_dir, schema, skills)
        errors.extend(errs)
        warnings.extend(warns)
        rows.append(row)

    used_categories = set()
    for row in rows:
        used_categories |= set(row["categories"])
    for cat in CATEGORIES:
        if cat not in used_categories and any(m["category"] == cat for m in skills.values()):
            warnings.append(f"[coverage] 分类 `{cat}` 的技能没有被任何 Bot 挂载")

    seen: Dict[Tuple[str, ...], str] = {}
    for row in rows:
        key = tuple(sorted(row["skills"]))
        if not key:
            continue
        if key in seen:
            warnings.append(f"[duplicate] `{row['bot_id']}` 与 `{seen[key]}` 挂了完全相同的技能集，"
                            f"应合并成一个 Bot")
        else:
            seen[key] = row["bot_id"]

    used_skills = {s for row in rows for s in row["skills"]}
    for skill_id in sorted(set(skills) - used_skills):
        warnings.append(f"[unused] 技能 `{skill_id}` 未挂到任何 Bot")

    payload = {"bots": len(dirs), "skills": len(skills), "errors": errors,
               "warnings": warnings, "rows": rows}
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Bot 校验：{len(dirs)} 个 Bot、{len(skills)} 个技能")
        for row in rows:
            print(f"  - {row['bot_id']}「{row['name']}」[{row['status']}] "
                  f"技能 {len(row['skills'])} 个 / 命令 {len(row['cli'])} 条")
        for msg in errors:
            print(f"  [ERROR] {msg}")
        for msg in warnings:
            print(f"  [WARN] {msg}")
        print(f"合计：ERROR {len(errors)}、WARN {len(warnings)}")
    return 1 if errors else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft Bot 清单校验（结构 + 权限 + 覆盖）")
    parser.add_argument("--json", action="store_true", help="输出机读 JSON")
    args = parser.parse_args()
    sys.exit(run(args.json))


if __name__ == "__main__":
    main()

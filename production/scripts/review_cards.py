"""人工核验与卡片状态晋升入口。

纪律（AGENTS 第 5.1.1 / 6 节）：
- 规则分 / LLM 语义分都不等于人工核验；**禁止脚本自动把 draft / needs_review 升 stable**。
- 只有人工回查原始材料、确认要点与硬参数一致后，才通过本脚本逐个显式晋升为 ``stable``。
- 校验不通过的卡片跳过，不改写；动作追加 ``wiki/log.md``；``raw/`` 始终冻结。

用法：
    python scripts/review_cards.py --list                      # 列出待复核 / 草稿卡片
    python scripts/review_cards.py --promote CARD-CON-0007    # 人工核验后晋升单张
    python scripts/review_cards.py --promote A B --dry-run    # 只演练，不写盘
    python scripts/review_cards.py --mark-reviewed CARD-QES-0004 --reviewer dupu
        # 题卡（question）不进 stable 知识层：人工核验后只留 reviewed 戳，status 不变
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from config import Config  # noqa: F401  (保留配置入口)

PLACEHOLDER_RE = re.compile(r"\b(TODO|xxx|待补)\b")
# 待核验：stable 卡片正文不应再保留未核实结论；晋升前必须清除或补证。
UNVERIFIED_RE = re.compile(r"待核验")
PROMOTABLE_TYPES = {"concept", "topic", "comparison", "synthesis"}


class ReviewError(ValueError):
    """卡片不满足晋升条件。"""


def _load_card_entry(card_id: str) -> Optional[Dict[str, Any]]:
    manifest = common.load_json(common.CARD_MANIFEST)
    for c in manifest.get("cards", []):
        if c["card_id"] == card_id:
            return c
    return None


def _validate(path: Path, entry: Dict[str, Any], source_ids: set) -> List[str]:
    """返回阻断晋升的问题清单；空列表表示通过。"""
    text = path.read_text(encoding="utf-8")
    meta, body = common.split_frontmatter(text)
    problems: List[str] = []

    for field in ("card_id", "title", "source_id", "status", "created"):
        if not meta.get(field):
            problems.append(f"缺少 frontmatter 字段 `{field}`")

    source_id = meta.get("source_id", "")
    if source_id and source_id not in source_ids:
        problems.append(f"source_id `{source_id}` 未在来源清单登记")

    ctype = (meta.get("type") or entry.get("type") or "").lower()
    if ctype and ctype not in PROMOTABLE_TYPES:
        problems.append(f"题卡类型 `{ctype}` 不进入 stable 知识层（仅溯源）")

    if PLACEHOLDER_RE.search(body):
        problems.append("正文仍含占位符（TODO/xxx/待补）")
    if UNVERIFIED_RE.search(body):
        problems.append("正文仍含「待核验」未核实结论，晋升前须补证或标注")

    if not body.strip():
        problems.append("正文为空")
    return problems


def promote(card_id: str, source_ids: set, dry_run: bool) -> Dict[str, Any]:
    """核验并晋升单张卡片；返回结果字典。"""
    entry = _load_card_entry(card_id)
    if entry is None:
        return {"card_id": card_id, "ok": False, "reason": "未在卡片清单登记"}

    path = common.ROOT / entry["path"]
    if not path.exists():
        return {"card_id": card_id, "ok": False, "reason": f"卡片文件不存在：{entry['path']}"}

    problems = _validate(path, entry, source_ids)
    if problems:
        return {"card_id": card_id, "ok": False, "reason": "; ".join(problems)}

    if dry_run:
        return {"card_id": card_id, "ok": True, "reason": "dry-run：校验通过，未写盘"}

    text = path.read_text(encoding="utf-8")
    text = re.sub(r"^status: .*$", "status: stable", text, flags=re.MULTILINE)
    text = re.sub(r"^updated: .*$", f"updated: {common.today()}", text, flags=re.MULTILINE)
    # 派生模板会留一句「人工复核前保持 draft」，晋升后不改就会自相矛盾（stable 卡写着 draft）
    # 提示语里不要写「## 溯源」这种带井号的标题串：会让按标题切正文的解析误切
    text = text.replace(
        "> 要点由 LLM 依据原始材料抽取，人工复核前保持 draft。",
        "> 要点由 LLM 依据原始材料抽取，已人工回查卡片底部「溯源」记录的证据范围，状态 stable。",
    )
    path.write_text(text, encoding="utf-8")

    # 清单与卡片正文必须同步：只改正文会让 card-manifest 仍写 draft，
    # 台账统计、--list 与按 status 取卡的脚本全部失真（2026-12-15 修）。
    manifest = common.load_json(common.CARD_MANIFEST)
    for c in manifest.get("cards", []):
        if c["card_id"] == card_id:
            c["status"] = "stable"
            c["updated"] = common.today()
            break
    common.save_json(common.CARD_MANIFEST, manifest)

    common.append_log(
        "review-promote",
        common.rel_posix(path),
        "人工核验通过，晋升 stable",
        "review_cards",
        "要点与硬参数回查原始材料一致；卡片正文与 card-manifest 状态同步写回",
    )
    return {"card_id": card_id, "ok": True, "reason": "已晋升 stable"}


def mark_reviewed(
    card_id: str, reviewer: str, source_ids: set, dry_run: bool
) -> Dict[str, Any]:
    """题卡等「不进 stable」的卡片：人工核验后写 reviewed 戳，status 保持不变。

    题卡在检索里权重低于知识卡（question 0.85 vs 知识卡 1.0），升 stable 会污染
    知识层语义；因此人工核验只留痕，不改状态。校验与晋升同口径（去掉类型白名单）。
    """
    entry = _load_card_entry(card_id)
    if entry is None:
        return {"card_id": card_id, "ok": False, "reason": "未在卡片清单登记"}

    path = common.ROOT / entry["path"]
    if not path.exists():
        return {"card_id": card_id, "ok": False, "reason": f"卡片文件不存在：{entry['path']}"}

    problems = _validate(path, entry, source_ids)
    problems = [p for p in problems if "不进入 stable 知识层" not in p]
    if problems:
        return {"card_id": card_id, "ok": False, "reason": "; ".join(problems)}

    if dry_run:
        return {"card_id": card_id, "ok": True, "reason": "dry-run：校验通过，未写盘"}

    text = path.read_text(encoding="utf-8")
    stamp = f"reviewed: {common.today()}"
    reviewer_line = f"reviewed_by: {reviewer}"
    if re.search(r"^reviewed: .*$", text, flags=re.MULTILINE):
        text = re.sub(r"^reviewed: .*$", stamp, text, flags=re.MULTILINE)
    else:
        # 插到 frontmatter 内的 status 行之后；无 status 行则插在首个 --- 之后
        if re.search(r"^status: .*$", text, flags=re.MULTILINE):
            text = re.sub(r"^(status: .*)$", r"\1\n" + stamp, text, count=1, flags=re.MULTILINE)
        else:
            text = text.replace("---\n", f"---\n{stamp}\n", 1)
    if re.search(r"^reviewed_by: .*$", text, flags=re.MULTILINE):
        text = re.sub(r"^reviewed_by: .*$", reviewer_line, text, flags=re.MULTILINE)
    else:
        text = re.sub(r"^reviewed: .*$", lambda m: f"{m.group(0)}\n{reviewer_line}",
                      text, count=1, flags=re.MULTILINE)
    text = re.sub(r"^updated: .*$", f"updated: {common.today()}", text, flags=re.MULTILINE)
    path.write_text(text, encoding="utf-8")

    common.append_log(
        "review-mark",
        common.rel_posix(path),
        "人工核验留痕（不改 status）",
        "review_cards",
        f"reviewer={reviewer}；状态保持 {entry.get('status', '')}，题卡不进 stable 知识层",
    )
    return {"card_id": card_id, "ok": True, "reason": f"已留痕 reviewed（status 保持 {entry.get('status', '')}）"}


def _reviewed_of(rel_path: str) -> str:
    """读卡片的 reviewed 戳（无则空串），供 --list 显示核验进度。"""
    if not rel_path:
        return ""
    path = common.ROOT / rel_path
    if not path.is_file():
        return ""
    meta, _ = common.split_frontmatter(path.read_text(encoding="utf-8"))
    return meta.get("reviewed", "")


def list_cards(status_filter: Optional[str]) -> List[Dict[str, str]]:
    manifest = common.load_json(common.CARD_MANIFEST)
    out: List[Dict[str, str]] = []
    for c in manifest.get("cards", []):
        status = c.get("status", "")
        if status_filter and status != status_filter:
            continue
        out.append({"card_id": c["card_id"], "type": c.get("type", ""),
                     "status": status, "title": c.get("title", ""), "path": c["path"],
                     "reviewed": _reviewed_of(c.get("path", ""))})
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="人工核验与卡片状态晋升")
    parser.add_argument("--promote", nargs="+", help="要晋升 stable 的 card_id（可多个）")
    parser.add_argument("--mark-reviewed", nargs="+", metavar="CARD_ID",
                        help="人工核验留痕：写 reviewed / reviewed_by，不改 status（题干类题卡用）")
    parser.add_argument("--reviewer", default="manual", help="--mark-reviewed 时记录核验人")
    parser.add_argument("--list", action="store_true", help="列出卡片状态")
    parser.add_argument("--status", help="--list 时按状态过滤：draft / needs_review / stable")
    parser.add_argument("--dry-run", action="store_true", help="只校验演练，不写盘")
    args = parser.parse_args()

    source_manifest = common.load_json(common.SOURCE_MANIFEST)
    source_ids = {s["source_id"] for s in source_manifest.get("sources", [])}

    if args.list:
        rows = list_cards(args.status)
        for r in rows:
            mark = f"  reviewed:{r['reviewed']}" if r.get("reviewed") else ""
            print(f"{r['status']:13s} {r['card_id']}  [{r['type']}]  {r['title'][:30]}{mark}")
        print(f"共 {len(rows)} 张")
        return

    if not args.promote and not args.mark_reviewed:
        parser.error("需提供 --list / --promote / --mark-reviewed")

    failed = 0
    for card_id in args.mark_reviewed or []:
        result = mark_reviewed(card_id, args.reviewer, source_ids, args.dry_run)
        print(f"[{'OK' if result['ok'] else 'SKIP'}] {result['card_id']}  {result['reason']}")
        if not result["ok"]:
            failed += 1

    for card_id in args.promote or []:
        result = promote(card_id, source_ids, args.dry_run)
        flag = "OK" if result["ok"] else "SKIP"
        print(f"[{flag}] {result['card_id']}  {result['reason']}")
        if not result["ok"]:
            failed += 1

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

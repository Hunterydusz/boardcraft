"""生成人工核验清单（Markdown 表格）：哪批卡按哪个 raw 物料核验、卡点在哪。

为什么单独一个脚本：128 张 draft 题卡横跨 7 个来源，人工核验要按来源成批推进，
而不是逐张翻目录找 raw 路径。清单由脚本生成、可重复运行 —— 每核验一批就重跑一次，
``reviewed`` 戳会带上，进度自然可见，不再手工维护一张会过期的表格。

它只读 ``manifests/`` + ``cards/`` + ``raw/``（只取路径与哈希，不读二进制正文），
唯一写入是 ``--out`` 指定的 Markdown 清单（默认 ``docs/review-queue-questions.md``），
不改卡片状态、不碰 raw。

用法::

    python scripts/boardcraft.py review-queue                     # 生成 / 刷新清单
    python scripts/boardcraft.py review-queue --status draft      # 只列某状态（默认 draft）
    python scripts/boardcraft.py review-queue --out docs/x.md     # 换输出路径
"""
from __future__ import annotations

import argparse
import collections
from pathlib import Path
from typing import Any, Dict, List

import common
import review_cards

DEFAULT_OUT = "docs/review-queue-questions.md"

# 清单里“核验依据”一列怎么描述来源，按 category 给操作提示，避免人对着 PDF 翻页找
_HINTS = {
    "question-bank": "该 JSON 按题存条目，可直接按题干关键词比对题干 / 选项 / 答案",
    "slides": "该 PPT 已解析进 parsed/，可按页比对问答与结论",
    "textbooks": "教材类：按章节标题在 parsed/ 文本缓存里检索原文",
}


def _frontmatter_source(card: Dict[str, Any]) -> str:
    ids = card.get("source_ids") or []
    if ids:
        return ids[0]
    path = common.ROOT / card["path"]
    if path.is_file():
        meta, _ = common.split_frontmatter(path.read_text(encoding="utf-8"))
        return meta.get("source_id", "")
    return ""


def _reviewed(card: Dict[str, Any]) -> str:
    path = common.ROOT / card["path"]
    if not path.is_file():
        return ""
    meta, _ = common.split_frontmatter(path.read_text(encoding="utf-8"))
    return meta.get("reviewed", "")


def build(status: str) -> List[Dict[str, Any]]:
    """按来源聚合待核验卡片，附校验结果（能不能直接留痕）。"""
    sources = {s["source_id"]: s for s in common.load_json(common.SOURCE_MANIFEST)["sources"]}
    known = set(sources)
    cards = [c for c in common.load_json(common.CARD_MANIFEST)["cards"] if c["status"] == status]

    groups: Dict[str, List[Dict[str, str]]] = collections.defaultdict(list)
    for card in cards:
        sid = _frontmatter_source(card)
        problems = review_cards._validate(common.ROOT / card["path"], card, known)
        problems = [p for p in problems if "不进入 stable 知识层" not in p]
        groups[sid].append({
            "card_id": card["card_id"],
            "type": card.get("type", ""),
            "title": card.get("title", ""),
            "path": card["path"],
            "reviewed": _reviewed(card),
            "blocked": "; ".join(problems),
        })

    out = []
    for sid, rows in sorted(groups.items()):
        src = sources.get(sid, {})
        out.append({
            "source_id": sid,
            "name": src.get("original_name", "（来源未登记）"),
            "raw_path": src.get("raw_path", "—"),
            "category": src.get("category", ""),
            "page": src.get("source_page") or "（无溯源页）",
            "hint": _HINTS.get(src.get("category", ""), ""),
            "cards": sorted(rows, key=lambda r: r["card_id"]),
        })
    return out


def render(groups: List[Dict[str, Any]], status: str) -> str:
    total = sum(len(g["cards"]) for g in groups)
    done = sum(1 for g in groups for c in g["cards"] if c["reviewed"])
    blocked = sum(1 for g in groups for c in g["cards"] if c["blocked"])

    lines = [
        f"# 人工核验清单（status: {status}）",
        "",
        "> 由 `python scripts/boardcraft.py review-queue` 生成，请勿手工编辑；",
        "> 核验进度以卡片 frontmatter 的 `reviewed` 戳为准，重跑本命令即刷新。",
        "",
        f"合计 **{total}** 张，已留痕 **{done}** 张，待核验 **{total - done}** 张"
        + (f"，被校验拦住 **{blocked}** 张" if blocked else "") + "。",
        "",
        "## 按来源分组",
        "",
        "| 来源 | 物料 | 类别 | 卡片数 | 已留痕 | 核验依据（raw 相对路径） |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for g in groups:
        n = len(g["cards"])
        d = sum(1 for c in g["cards"] if c["reviewed"])
        lines.append(
            f"| `{g['source_id']}` | {g['name']} | {g['category']} | {n} | {d} | `{g['raw_path']}` |"
        )
    lines.append("")

    for g in groups:
        lines.append(f"## {g['source_id']} · {g['name']}")
        lines.append("")
        lines.append(f"- raw：`{g['raw_path']}`")
        lines.append(f"- 溯源页：`{g['page']}`")
        if g["hint"]:
            lines.append(f"- 核验方法：{g['hint']}")
        lines.append(f"- 批量留痕：`python scripts/boardcraft.py review --mark-reviewed "
                     f"{g['cards'][0]['card_id']} ... --reviewer <name>`")
        lines.append("")
        lines.append("| 卡片 | 类型 | 标题 | 已留痕 | 校验卡点 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for c in g["cards"]:
            title = c["title"].replace("|", "\\|")[:34]
            lines.append(
                f"| `{c['card_id']}` | {c['type']} | {title} | {c['reviewed'] or '-'} "
                f"| {c['blocked'] or '-'} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="生成人工核验清单（Markdown）")
    parser.add_argument("--status", default="draft", help="卡片状态过滤（默认 draft）")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"输出路径（默认 {DEFAULT_OUT}）")
    args = parser.parse_args()

    groups = build(args.status)
    text = render(groups, args.status)
    out = Path(args.out)
    if not out.is_absolute():
        out = common.ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")

    total = sum(len(g["cards"]) for g in groups)
    done = sum(1 for g in groups for c in g["cards"] if c["reviewed"])
    print(f"清单已写入 {common.rel_posix(out)}：{len(groups)} 个来源 / {total} 张卡"
          f"（已留痕 {done}）")


if __name__ == "__main__":
    main()

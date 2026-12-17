"""BOM（知识结构化 JSON）→ 卡片 + 板书 JSON 的专用导入通道。

设计见 ``docs/plans/2026-12-13-多格式Inbox规划.md``：
- BOM 已是结构，不再走"文本 → LLM 抽卡"；
- 产物默认写 ``exports/bom-import/<chapter>/``，**不直接污染** ``cards/`` 与 ``boards/``；
- 每张卡/每份板书都带 ``origin: bom``，V4 重新生成板书时不得覆盖；
- 全部为 ``draft``，``stable`` 必须人工核验后晋升。

用法：
    python scripts/bom_import.py --bom ../BOM_Knowledge/samples/2026-会计/ACC26.C17.*.json --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import board_gen  # noqa: E402

SRC_PREFIX = "SRC-BOM"
MAX_BULLETS = 4


def chapter_no(chapter_id: str) -> str:
    hit = re.search(r"\.C(\d{2})", chapter_id or "")
    return hit.group(1) if hit else "00"


def iter_topics(node: Dict[str, Any]):
    for child in node.get("children") or []:
        if child.get("type") == "topic":
            yield child
        else:
            yield from iter_topics(child)


def sections_of(root: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in root.get("children") or [] if s.get("type") == "section"]


def group_children(section: Dict[str, Any]) -> List[Dict[str, Any]]:
    groups = []
    for child in section.get("children") or []:
        if child.get("type") == "topic":
            groups.append({"title": child.get("title", ""), "topics": [child]})
        elif child.get("type") == "group":
            groups.append({"title": child.get("title", ""), "topics": list(iter_topics(child))})
    return groups


def _frontmatter(card_id: str, card_type: str, title: str, source_id: str, tags: List[str]) -> str:
    today = date.today().isoformat()
    return (
        "---\n"
        f"card_id: {card_id}\n"
        f"type: {card_type}\n"
        f"title: {title}\n"
        f"source_id: {source_id}\n"
        f"tags: [{', '.join(tags)}]\n"
        "status: draft\n"
        "origin: bom\n"
        f"created: {today}\n"
        f"updated: {today}\n"
        "---\n"
    )


def card_for_topic(root: Dict[str, Any], sections: List[Dict[str, Any]], card_id: str, source_id: str) -> str:
    lines = []
    for section in sections:
        lines.append(f"- {section.get('title', '')}")
        for group in group_children(section):
            for topic in group["topics"]:
                lines.append(f"  - {topic.get('title', '')}")
    return (
        _frontmatter(card_id, "topic", root.get("title", ""), source_id, ["会计", f"第{chapter_no(root['id'])}章"])
        + f"\n# {root.get('title', '')}\n\n"
        + f"## 章节定位\n第 {chapter_no(root['id'])} 章，共 {len(sections)} 节。\n\n"
        + "## 知识结构\n" + "\n".join(lines) + "\n\n"
        + "## 学习目标\n1. 掌握本章核心概念与处理流程。\n2. 能区分易混项并说明依据。\n\n"
        + "## 大纲要点\n" + "\n".join(f"- {s.get('title', '')}" for s in sections) + "\n\n"
        + f"## 溯源\n- 来源：[{source_id}]（BOM 导入，件号 `{root.get('id')}`）\n"
    )


def card_for_concept(topic: Dict[str, Any], card_id: str, source_id: str, chapter: str) -> str:
    points = [p.strip() for p in topic.get("points") or [] if (p or "").strip()]
    body = "\n".join(f"- {p}" for p in points[:6]) or "- 见教材原文"
    pages = topic.get("pageRange") or {}
    page_text = f"第 {pages.get('from')}–{pages.get('to')} 页" if pages else "见教材"
    return (
        _frontmatter(card_id, "concept", topic.get("title", ""), source_id, ["会计", f"第{chapter}章"])
        + f"\n# {topic.get('title', '')}\n\n"
        + f"## 核心要点\n{body}\n\n"
        + f"## 依据\n- 来源：[{source_id}]（{page_text}）\n- 知识点件号：`{topic.get('id')}`\n"
    )


def board_for_section(section: Dict[str, Any], root: Dict[str, Any], chapter_card: str,
                      concept_ids: Dict[str, str], source_id: str) -> Dict[str, Any]:
    groups = group_children(section)
    nodes: List[Dict[str, Any]] = [{"id": "n0", "label": (section.get("title") or "")[:12]}]
    edges: List[Dict[str, str]] = []
    for gi, group in enumerate(groups[:6], start=1):
        gid = f"g{gi}"
        nodes.append({"id": gid, "label": (group["title"] or f"组 {gi}")[:14]})
        edges.append({"from": "n0", "to": gid})
        for ti, topic in enumerate(group["topics"][:4], start=1):
            nid = f"{gid}{ti}"
            nodes.append({"id": nid, "label": (topic.get("title") or "")[:14]})
            edges.append({"from": gid, "to": nid})

    slides: List[Dict[str, Any]] = [{
        "slide_id": "SLD-001",
        "title": f"{section.get('title', '')} · 结构",
        "layout": "mindmap",
        "elements": [{"type": "diagram", "nodes": nodes, "edges": edges}],
        "pause_after": 1,
    }]
    source_cards = [chapter_card]
    for topic in iter_topics(section):
        cid = concept_ids[topic["id"]]
        source_cards.append(cid)
        points = [p.strip() for p in topic.get("points") or [] if (p or "").strip()][:MAX_BULLETS]
        elements = [{"type": "heading", "text": topic.get("title", ""), "level": 2}]
        elements.extend({"type": "bullet", "text": p[:40], "level": 1, "highlight": False} for p in points)
        slides.append({
            "slide_id": f"SLD-{len(slides) + 1:03d}",
            "title": (topic.get("title") or "")[:16],
            "layout": "list",
            "elements": elements,
            "pause_after": 1,
        })
    return {
        "meta": {
            "title": f"{root.get('title', '')} · {section.get('title', '')}",
            "source_card_ids": source_cards,
            "source_ids": [source_id],
            "created": date.today().isoformat(),
            "version": "v0.1",
            "origin": "bom",
            "bom_chapter": root.get("id"),
        },
        "theme": {"mode": "light", "font": "Microsoft YaHei", "palette": "default"},
        "slides": slides,
    }


def build(bom: Dict[str, Any]) -> Dict[str, Any]:
    root = bom["root"]
    cc = chapter_no(root["id"])
    source_id = f"{SRC_PREFIX}-{root['id'].replace('.', '-')}"
    sections = sections_of(root)
    cards: Dict[str, str] = {}
    concept_ids: Dict[str, str] = {}

    topic_card = f"CARD-TOP-B{cc}"
    cards[topic_card] = card_for_topic(root, sections, topic_card, source_id)
    for index, topic in enumerate(iter_topics(root), start=1):
        cid = f"CARD-CON-B{cc}-{index:03d}"
        concept_ids[topic["id"]] = cid
        cards[cid] = card_for_concept(topic, cid, source_id, cc)

    boards = {}
    for section in sections:
        name = f"{root['id']}.{section['id'].split('.')[-1]}"
        boards[name] = board_for_section(section, root, topic_card, concept_ids, source_id)
    return {"sourceId": source_id, "cards": cards, "boards": boards,
            "mapping": concept_ids, "topicCard": topic_card}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BOM → V4 卡片 + 板书（专用通道）")
    parser.add_argument("--bom", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, default=ROOT / "exports" / "bom-import")
    parser.add_argument("--check", action="store_true", help="用 board_gen.lint_board 校验生成的板书")
    args = parser.parse_args(argv)

    try:
        bom = json.loads(args.bom.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"无法读取 BOM：{exc}", file=sys.stderr)
        return 2

    result = build(bom)
    out = args.outdir / bom["root"]["id"]
    cards_dir, boards_dir = out / "cards", out / "boards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    boards_dir.mkdir(parents=True, exist_ok=True)
    for cid, text in result["cards"].items():
        (cards_dir / f"{cid}.md").write_text(text, encoding="utf-8")
    for name, board in result["boards"].items():
        (boards_dir / f"{name}.json").write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps({
        "chapterId": bom["root"]["id"],
        "sourceId": result["sourceId"],
        "topicCard": result["topicCard"],
        "cards": len(result["cards"]),
        "boards": list(result["boards"]),
        "mapping": result["mapping"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.check:
        known_cards = set(result["cards"])
        known_sources = {result["sourceId"]}
        failed = False
        for name, board in result["boards"].items():
            errors = [i for i in board_gen.lint_board(board, known_cards, known_sources, set())
                      if i.startswith("[ERROR]")]
            print(f"  {name}: {len(board['slides'])} 页, {len(errors)} ERROR")
            failed = failed or bool(errors)
        if failed:
            return 1

    print(f"[完成] {bom['root']['id']}：{len(result['cards'])} 张卡 / {len(result['boards'])} 份板书 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

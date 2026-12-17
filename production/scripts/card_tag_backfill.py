"""给逐窗派生的卡片回填章节标签（确定性，不调 LLM）。

逐窗派生（``wiki_card_gen.py --by-chunk``）只写 ``tags: []``，卡片能检索但没法按章过滤。
本脚本用同一套切窗逻辑（``chapter_split.split_units`` + ``pack_windows``）复算出
「窗口号 → 所属章」，再把 ``[<科目>, <第X章 章名>]`` 写回同名来源的卡片 frontmatter。

用法::

    python scripts/card_tag_backfill.py --source SRC-TXT-9002 --dry-run
    python scripts/card_tag_backfill.py --source SRC-TXT-9002

边界：只改卡片 frontmatter 的 ``tags`` 一行，不动正文与 status；已有人工标签（非空）跳过。
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import chapter_split
import common

CARD_GLOB = "cards/**/*.md"
WINDOW_RE = re.compile(r"依据范围：证据窗口\s*(\d+)")
CHAPTER_RE = re.compile(r"^#{1,4}\s*(第[零一二三四五六七八九十百千]{1,3}章[^\n]*)$", re.M)
# 旧 OCR 章标题尾部的分页统计：「（第285-353页，80193字）」
_PAGE_SUFFIX_RE = re.compile(r"[（(]\s*第?\s*\d+\s*[-–~—至]\s*\d+\s*页[^）)]*[）)]\s*$")
# 章标题里已知的 OCR 单字错认（只改标题，不改正文、不改 raw）
_TITLE_FIX = {"战路": "战略", "享费用": "费用", "涉夕卜": "涉外"}
TAGS_RE = re.compile(r"^tags:\s*.*$", re.M)


def _source(subject_id: str) -> Dict[str, Any]:
    manifest = common.load_json(common.MANIFESTS / "source-manifest.json") or {}
    items = manifest["sources"] if isinstance(manifest, dict) and "sources" in manifest else manifest
    for item in items:
        if item.get("source_id") == subject_id:
            return item
    raise SystemExit(f"来源不存在：{subject_id}")


def window_chapters(source: Dict[str, Any], target: int) -> Dict[int, Optional[str]]:
    """复算切窗，返回「窗口号 → 所属章标题」（章标题取其首次出现的那一窗及之后各窗）。"""
    path = chapter_split._parsed_text_path(source)
    if path is None:
        raise SystemExit("来源没有 parsed 文本，先跑 parse_raw.py")
    text = path.read_text(encoding="utf-8")
    windows = chapter_split.pack_windows(chapter_split.split_units(text), target=target)

    mapping: Dict[int, Optional[str]] = {}
    current: Optional[str] = None
    for win in windows:
        found = CHAPTER_RE.search(win["text"])
        if found:
            title = re.sub(r"\s+", " ", found.group(1)).strip()
            # 旧 OCR 的章标题带分页统计后缀（「第四章战路实施（第285-353页，80193字）」），
            # 直接写进 tags 会把页码当章名，标签就废了；剥掉后缀，章名本身照原文保留。
            title = _PAGE_SUFFIX_RE.sub("", title).strip()
            for wrong, right in _TITLE_FIX.items():
                title = title.replace(wrong, right)
            if title:
                current = title
        mapping[win["index"]] = current
    return mapping


def backfill(source_id: str, subject: str, target: int, dry_run: bool,
             force: bool = False) -> Dict[str, int]:
    mapping = window_chapters(_source(source_id), target)
    root = Path(chapter_split.common.__file__).resolve().parents[1]
    stats = {"scanned": 0, "tagged": 0, "skipped_notags": 0, "skipped_manual": 0, "no_window": 0}

    for card in sorted(root.glob(CARD_GLOB)):
        text = card.read_text(encoding="utf-8")
        if f"source_id: {source_id}" not in text:
            continue
        stats["scanned"] += 1
        m = WINDOW_RE.search(text)
        if not m:
            stats["no_window"] += 1
            continue
        chapter = mapping.get(int(m.group(1)))
        if not chapter:
            stats["skipped_notags"] += 1        # 封面 / 目录窗口，没有章归属
            continue
        tags = [subject, chapter]
        new_line = "tags: [" + ", ".join(tags) + "]"
        tag_m = TAGS_RE.search(text)
        if tag_m and tag_m.group(0).strip() not in ("tags: []", "tags:") and not force:
            stats["skipped_manual"] += 1        # 已有标签不动（--force 时按章重写）
            continue
        if not tag_m:
            stats["skipped_notags"] += 1
            continue
        if not dry_run:
            card.write_text(TAGS_RE.sub(new_line, text, count=1), encoding="utf-8")
        stats["tagged"] += 1
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="按窗口所属章回填卡片章节标签")
    ap.add_argument("--source", required=True, help="来源 ID，如 SRC-TXT-9002")
    ap.add_argument("--subject", default="会计", help="科目标签，默认 会计")
    ap.add_argument("--chunk-target", type=int, default=chapter_split.DEFAULT_TARGET,
                    help="窗宽，须与当初派生时一致（默认 6000）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写盘")
    ap.add_argument("--force", action="store_true", help="连已有标签一起按章重写")
    args = ap.parse_args()

    stats = backfill(args.source, args.subject, args.chunk_target, args.dry_run, args.force)
    print(f"{'[dry-run] ' if args.dry_run else ''}扫描 {stats['scanned']} 张｜已标 {stats['tagged']}"
          f"｜无章归属 {stats['skipped_notags']}｜已有标签 {stats['skipped_manual']}"
          f"｜缺窗口号 {stats['no_window']}")


if __name__ == "__main__":
    main()
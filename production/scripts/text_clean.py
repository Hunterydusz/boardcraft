"""parsed 文本清洗层：去掉 OCR 残留的水印、噪声行、重复页眉。

只作用于 `parsed/`（派生缓存层，可删除重建），**绝不回写 `raw/`**
（AGENTS §2.1 铁律 1：raw 入库即只读）。

为什么需要它：五科旧 OCR 文本里混着引流广告片段，而且常常插在句子中间，
例如「企业与企业之间的一次性交易关系，而是相 高端押题加 VX ：  II  对稳定的长期合作关系」。
这类片段会让分窗切断句子、让证据回查错位，属于源头噪声，不是卡片问题。

用法：
    python scripts/text_clean.py --source SRC-TXT-0057           # 试跑，报告将改多少
    python scripts/text_clean.py --source SRC-TXT-0057 --apply   # 落盘
    python scripts/text_clean.py --all --apply
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List

import common

# 引流 / 押题广告片段：OCR 常见变体都收进来，宁可多删也不留
WATERMARK_RE = re.compile(
    r"(高端押题|押题|加\s*VX|加VX|加\s*微|更多精品网课|ks100211|精品网课|联系客服)"
    r"[^\u4e00-\u9fff]{0,12}[0-9A-Za-z:：]*[^\u4e00-\u9fff]{0,6}"
)
# 判定「噪声行」：汉字占比过低**且**带 OCR 乱码符号（@ ® ° 之类），并且不太长。
# 只按汉字占比判会把系数表整块删掉（财管 6000+ 行数字表），必须加符号条件。
_CJK = re.compile(r"[\u4e00-\u9fff]")
_GARBAGE = re.compile(r"[@®©°¤§¶†‡•◆■□△▲☆★○●]")


def _is_noise_line(s: str) -> bool:
    if not s or len(s) > 40 or _PAGE_ANCHOR.match(s):
        return False
    if len(_CJK.findall(s)) / len(s) >= 0.5:
        return False
    return bool(_GARBAGE.search(s))
_HEADER_MARK = "# 文本清洗："
_PAGE_ANCHOR = re.compile(r"<!-- 第 \d+ 页 -->")


def clean_text(text: str, header_freq: int = 50) -> tuple[str, Dict[str, int]]:
    """返回清洗后的文本与统计：去水印片段 / 删噪声行 / 删重复页眉。"""
    header_line = text.split("\n", 1)[0] if text.startswith("#") else ""
    body = text[len(header_line):].lstrip("\n") if header_line else text

    # 1) 水印片段：先按行删，再删行内残片（避免句子被空白劈开）
    wm_line = re.compile(r"^\s*" + WATERMARK_RE.pattern)
    lines = [ln for ln in body.splitlines() if not wm_line.match(ln)]
    dropped_wm = len(body.splitlines()) - len(lines)
    body = "\n".join(lines)
    body, n_inline = WATERMARK_RE.subn("", body)

    # 2) 重复页眉：同一短行在全文出现很多次（章名页眉、书名页眉）
    lines = body.splitlines()
    seen: Dict[str, int] = {}
    for ln in lines:
        s = ln.strip()
        if 0 < len(s) <= 30 and not _PAGE_ANCHOR.match(s):
            seen[s] = seen.get(s, 0) + 1
    repeat = {s for s, n in seen.items() if n >= header_freq}
    kept = [ln for ln in lines if ln.strip() not in repeat]
    dropped_header = len(lines) - len(kept)

    # 3) 噪声行：短且几乎没有汉字
    final: List[str] = []
    dropped_noise = 0
    for ln in kept:
        if _is_noise_line(ln.strip()):
            dropped_noise += 1
            continue
        final.append(ln)

    out = "\n".join(final)
    if not out.endswith("\n"):
        out += "\n"
    stats = {
        "watermark_lines": dropped_wm,
        "watermark_inline": n_inline,
        "header_lines": dropped_header,
        "noise_lines": dropped_noise,
    }
    mark = (
        f"{_HEADER_MARK}v1｜去水印行 {dropped_wm}｜行内残片 {n_inline}"
        f"｜重复页眉 {dropped_header}｜噪声行 {dropped_noise}"
    )
    return mark + "\n" + out, stats


def clean_file(path: Path, apply: bool = False) -> Dict[str, object]:
    """清洗单个 parsed 文本；已是 v1 的不再重复处理（幂等）。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    if _HEADER_MARK in text[:400]:
        return {"path": str(path), "skipped": True}
    cleaned, stats = clean_text(text)
    if apply:
        path.write_text(cleaned, encoding="utf-8")
    stats["path"] = common.rel_posix(path)
    stats["bytes_before"] = len(text)
    stats["bytes_after"] = len(cleaned)
    return stats


def _targets(source: str | None) -> List[Path]:
    root = common.PARSED
    if source:
        hits = sorted(root.rglob(f"{source}.txt"))
        if not hits:
            raise SystemExit(f"[ERROR] parsed 下找不到 {source}.txt")
        return hits
    return sorted(p for p in root.rglob("*.txt"))


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="parsed 文本清洗（去水印 / 噪声行 / 重复页眉）")
    ap.add_argument("--source", help="只清洗指定 source_id")
    ap.add_argument("--all", action="store_true", help="清洗 parsed 下全部文本")
    ap.add_argument("--apply", action="store_true", help="落盘（默认只报告）")
    args = ap.parse_args(argv)
    if not args.source and not args.all:
        ap.error("需要 --source 或 --all")

    total = 0
    for p in _targets(args.source):
        r = clean_file(p, apply=args.apply)
        if r.get("skipped"):
            print(f"[skip] {r['path']} 已清洗过")
            continue
        total += 1
        print(
            f"[clean] {r['path']}  水印行 {r['watermark_lines']} / 行内 {r['watermark_inline']}"
            f" / 页眉 {r['header_lines']} / 噪声行 {r['noise_lines']}"
            f"  {r['bytes_before']}→{r['bytes_after']} 字符"
        )
    print(f"处理 {total} 份{'（已落盘）' if args.apply else '（预演，加 --apply 落盘）'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
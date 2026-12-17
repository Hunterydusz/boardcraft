"""把超大来源物料切成「证据窗口」，一份大教材不再只喂前 6000 字。

为什么需要它：`wiki_generator.fill_card` 等抽取函数对材料一律 `text[:6000]`
（见 `wiki_generator.py` 的 prompt 组装）。一份 67 万字的官方教材因此只有开头
6000 字进入抽取，后面 99% 的内容对卡片派生是盲区——这是 PIPELINE §8.5 记的
「章节粒度」欠账，也是量产的前置条件。

本脚本只做**可重建的派生切分**：
- 按 Markdown 标题（`## …`）与空行段落把原文切成单元；
- 贪心装箱成不超过 ``--target`` 字（默认 6000）的窗口，不切断段落（单段超长才硬切）；
- 只读 ``parsed/`` 文本缓存，写出 ``parsed/chunks/<source_id>/`` 与一份计划表，
  **不碰 raw、不生成卡片、不改任何 manifest**。

用法::

    python scripts/boardcraft.py chapters --source SRC-TXT-0057          # 看一眼切分结果
    python scripts/boardcraft.py chapters --all --min-chars 6000          # 全库体检，列现状
    python scripts/boardcraft.py chapters --source SRC-TXT-0057 --write   # 落盘 parsed/chunks/
    python scripts/boardcraft.py chapters --all --out docs/source-split-plan.md
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import common

DEFAULT_TARGET = 6000          # 与 fill_card 的 [:6000] 对齐：一个窗口 = 一次抽取
MIN_CHUNK_CHARS = 800          # 低于这个字数的窗口多是前言 / 目录 / 页眉残片，不单独成卡
MERGE_FLOOR = 0.5              # 当前窗口攒到 target 的这个比例，遇标题才切窗（按页切块的 PDF 靠它合并）
DEFAULT_OUT = "docs/source-split-plan.md"

_HEADING = re.compile(r"^(#{1,4})\s+(.*)$")
_WS = re.compile(r"\s+")
# 文件名兜底：去掉不能进路径的字符
_SAFE = re.compile(r"[\\/:*?\"<>|\s]+")


def _norm_chars(text: str) -> int:
    """计字数时忽略空白：与 TTS / 抽取的实际信息量口径一致。"""
    return len(_WS.sub("", text))


def split_units(text: str) -> List[Dict[str, Any]]:
    """切成单元：标题行单独成单元，正文按空行段落切成单元。"""
    units: List[Dict[str, Any]] = []
    buf: List[str] = []

    def flush() -> None:
        if buf:
            units.append({"kind": "para", "text": "\n".join(buf).strip()})
            buf.clear()

    for line in text.splitlines():
        if _HEADING.match(line):
            flush()
            units.append({"kind": "heading", "text": line.strip()})
            continue
        if not line.strip():
            flush()
            continue
        buf.append(line)
    flush()
    return [u for u in units if u["text"]]


def _hard_cut(text: str, target: int) -> List[str]:
    """单段超长时按句末标点尽量切，保证每个窗口不超过 target。"""
    pieces, cur = [], ""
    for sent in re.split(r"(?<=[。；！？；])", text):
        if not sent:
            continue
        if cur and _norm_chars(cur + sent) > target:
            pieces.append(cur)
            cur = sent
        else:
            cur += sent
    if cur:
        pieces.append(cur)
    # 仍超长（无标点长串）则按字符硬切
    out: List[str] = []
    for p in pieces:
        while _norm_chars(p) > target:
            out.append(p[:target])
            p = p[target:]
        if p:
            out.append(p)
    return out


def pack_windows(
    units: List[Dict[str, Any]], target: int = DEFAULT_TARGET, merge_floor: float = MERGE_FLOOR
) -> List[Dict[str, Any]]:
    """贪心装箱：标题起新窗口（但当前窗口太短时并进来），段落累加不越过 target。

    ``merge_floor``：只有当前窗口已攒到 ``target * merge_floor`` 时，遇到标题才切窗。
    按页切块的 PDF 每页只两三百字，若见标题就切，会切出一堆「过小窗口」被逐窗派生跳过；
    攒够再切才能拼出可抽取的窗口（章节标题仍保留在窗口正文里）。
    """
    windows: List[Dict[str, Any]] = []
    cur: List[Dict[str, Any]] = []
    cur_chars = 0
    last_heading = ""

    def close() -> None:
        nonlocal cur, cur_chars
        if not cur:
            return
        heads = [u["text"].lstrip("# ").strip() for u in cur if u["kind"] == "heading"]
        windows.append({
            "index": len(windows) + 1,
            # 无标题的窗口标成「续 X」，读计划表时能看出它属于哪一节，而不是一串无名窗口
            "title": heads[0] if heads else f"续 {last_heading}" if last_heading else f"窗口 {len(windows) + 1}",
            "chars": cur_chars,
            "text": "\n\n".join(u["text"] for u in cur),
        })
        cur, cur_chars = [], 0

    for unit in units:
        n = _norm_chars(unit["text"])
        if unit["kind"] == "heading":
            if cur_chars >= target * merge_floor:
                close()
            last_heading = unit["text"].lstrip("# ").strip()[:40]
        if n > target:
            # 超长段落：若当前窗口里只有标题，标题跟着第一片走，避免「只有标题的空窗」被丢弃
            pieces = _hard_cut(unit["text"], target)
            if cur and all(u["kind"] == "heading" for u in cur):
                head = pieces[0]
                cur.append({"kind": "para", "text": head})
                cur_chars += _norm_chars(head)
                close()
                pieces = pieces[1:]
            else:
                close()
            for piece in pieces:
                windows.append({
                    "index": len(windows) + 1,
                    "title": f"长段切片 {len(windows) + 1}",
                    "chars": _norm_chars(piece),
                    "text": piece,
                })
            continue
        if cur and cur_chars + n > target:
            close()
        cur.append(unit)
        cur_chars += n
    close()
    return windows


def _parsed_text_path(source: Dict[str, Any]) -> Optional[Path]:
    sid = source["source_id"]
    category = source.get("category") or ""
    cand = common.PARSED / category / f"{sid}.txt"
    if cand.is_file():
        return cand
    for p in common.PARSED.rglob(f"{sid}.txt"):
        return p
    return None


def analyze(source: Dict[str, Any], target: int = DEFAULT_TARGET) -> Dict[str, Any]:
    """单个来源的切分结论：总字数、窗口数、首窗覆盖率。"""
    path = _parsed_text_path(source)
    row: Dict[str, Any] = {
        "source_id": source["source_id"],
        "name": source.get("original_name", ""),
        "category": source.get("category", ""),
        "parsed": common.rel_posix(path) if path else "",
    }
    if not path:
        row.update({"chars": 0, "windows": 0, "first_window_ratio": 0.0, "status": "无解析文本"})
        return row
    text = path.read_text(encoding="utf-8", errors="ignore")
    total = _norm_chars(text)
    windows = pack_windows(split_units(text), target)
    row.update({
        "chars": total,
        "windows": len(windows),
        "first_window_ratio": round(min(target, total) / total, 3) if total else 0.0,
        "status": "需切分" if total > target else "单窗够用",
        "detail": windows,
    })
    return row


def write_chunks(row: Dict[str, Any], target: int = DEFAULT_TARGET) -> List[str]:
    """把窗口写到 parsed/chunks/<source_id>/，返回相对路径列表。派生层，可重建。"""
    out_dir = common.PARSED / "chunks" / row["source_id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    for win in row.get("detail", []):
        slug = _SAFE.sub("-", win["title"]).strip("-")[:40] or f"win{win['index']}"
        path = out_dir / f"{win['index']:02d}-{slug}.txt"
        header = (
            f"# {row['source_id']} 窗口 {win['index']}/{len(row['detail'])}｜{win['title']}\n"
            f"# 来源：{row['name']}｜字数 {win['chars']}｜目标窗宽 {target}\n\n"
        )
        path.write_text(header + win["text"], encoding="utf-8")
        written.append(common.rel_posix(path))
    return written


def render_plan(rows: List[Dict[str, Any]], target: int) -> str:
    need = [r for r in rows if r["status"] == "需切分"]
    total_chars = sum(r["chars"] for r in rows)
    lines = [
        "# 来源切分计划（证据窗口）",
        "",
        "> 由 `python scripts/boardcraft.py chapters --all` 生成，请勿手工编辑；重跑即刷新。",
        f"> 窗口宽度 {target} 字，与 `fill_card` 的单次抽取上限一致：一个窗口 = 一次可喂满的抽取。",
        "",
        f"- 已解析来源 **{len(rows)}** 份，合计 **{total_chars:,}** 字",
        f"- 超出单窗、**当前派生只用到首窗**的来源 **{len(need)}** 份"
        + (f"（这些来源的卡片只反映开头 {target} 字，后续内容未进入抽取）" if need else ""),
        "",
        "## 需切分的来源",
        "",
        "| 来源 | 物料 | 字数 | 窗口数 | 首窗覆盖率 | 说明 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in sorted(need, key=lambda x: -x["chars"]):
        name = (r["name"] or "").replace("|", "\\|")[:36]
        lines.append(
            f"| `{r['source_id']}` | {name} | {r['chars']:,} | {r['windows']} | "
            f"{r['first_window_ratio']:.1%} | 逐窗派生可实现全文覆盖 |"
        )
    if not need:
        lines.append("| — | 无 | — | — | — | — |")
    lines.append("")

    lines += [
        "## 单窗够用的来源",
        "",
        f"共 {len(rows) - len(need)} 份，字数均 ≤ {target}，当前整篇抽取已覆盖全文，无需切分。",
        "",
        "## 用法",
        "",
        "```bash",
        "python scripts/boardcraft.py chapters --all              # 刷新本表",
        "python scripts/boardcraft.py chapters --source <SID>     # 看单份切分结果",
        "python scripts/boardcraft.py chapters --source <SID> --write   # 落盘 parsed/chunks/<SID>/",
        "```",
        "",
        "切分只产出派生层文本，**不生成卡片、不动 raw**；逐窗派生卡片仍需人工回查原文后核验。",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def _text_chars(source: Dict[str, Any]) -> int:
    """来源解析文本的字数（跳过空白）；无解析文本记 0。"""
    path = _parsed_text_path(source)
    if not path:
        return 0
    return _norm_chars(path.read_text(encoding="utf-8", errors="ignore"))


def _active_sources() -> List[Dict[str, Any]]:
    manifest = common.load_json(common.SOURCE_MANIFEST)
    return [s for s in manifest.get("sources", []) if s.get("status") == "active"]


def main() -> None:
    parser = argparse.ArgumentParser(description="来源切分：把大物料切成 ≤ 目标字数的证据窗口")
    parser.add_argument("--source", help="只处理指定 source_id")
    parser.add_argument("--all", action="store_true", help="扫描全部 active 来源并出计划表")
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET, help=f"窗口目标字数（默认 {DEFAULT_TARGET}）")
    parser.add_argument("--min-chars", type=int, default=0, help="只报告字数不小于该值的来源")
    parser.add_argument("--write", action="store_true", help="把窗口落盘到 parsed/chunks/")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"--all 时的计划表路径（默认 {DEFAULT_OUT}）")
    args = parser.parse_args()

    if not args.source and not args.all:
        parser.error("需要 --source <SID> 或 --all")

    sources = _active_sources()
    if args.source:
        sources = [s for s in sources if s["source_id"] == args.source]
        if not sources:
            raise SystemExit(f"未找到 active 来源 {args.source}")
    if args.min_chars:
        sources = [s for s in sources if _text_chars(s) >= args.min_chars]

    rows = [analyze(s, args.target) for s in sources]

    if not args.all:
        row = rows[0]
        print(f"{row['source_id']}｜{row['name']}")
        print(f"  字数 {row['chars']:,}｜窗口 {row['windows']}｜首窗覆盖 {row['first_window_ratio']:.1%}｜{row['status']}")
        for win in row.get("detail", [])[:20]:
            print(f"  {win['index']:02d}. {win['title'][:40]}（{win['chars']} 字）")
        if len(row.get("detail", [])) > 20:
            print(f"  …共 {len(row['detail'])} 个窗口")
        if args.write:
            written = write_chunks(row, args.target)
            if written:
                print(f"  已落盘 {len(written)} 个窗口 → parsed/chunks/{row['source_id']}/")
            else:
                print("  无窗口可落盘")
        return

    if args.min_chars:
        rows = [r for r in rows if r["chars"] >= args.min_chars]
    out = Path(args.out)
    if not out.is_absolute():
        out = common.ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_plan(rows, args.target), encoding="utf-8")
    if args.write:
        for r in rows:
            if r["status"] == "需切分":
                write_chunks(r, args.target)
    need = sum(1 for r in rows if r["status"] == "需切分")
    print(f"切分计划已写入 {common.rel_posix(out)}：{len(rows)} 份来源，需切分 {need} 份"
          + ("（窗口已落盘）" if args.write else ""))


if __name__ == "__main__":
    main()

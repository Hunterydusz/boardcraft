"""PDF → 可派生 OCR 文本（本地离线，PP-OCR 模型）。

用途：教材 PDF 的文本层缺 ToUnicode 映射时（pypdf / pdfminer 抽出来是乱码），
先把页面渲成位图再做 OCR，产出一份可被 `parse_raw.py`（text 引擎）与
`chapter_split.py` 消费的 Markdown 文本。

为什么不是 PaddleOCR：本机 Python 3.13 没有 paddlepaddle 轮子，改用
`rapidocr_onnxruntime`（同一套 PP-OCR v4 模型，ONNX Runtime 推理，纯本地、无需 GPU）。

输出约定（与既有 OCR 教材文本保持一致）：
- 头部注释记录页数 / 字数 / 空页 / 低置信行数 / 用时，便于回看；
- 每页前写 `<!-- 第 N 页 -->` 注释（不干扰 `##` 章节切分，但保留页级溯源）；
- 识别到的 `第X章 …` 章节行提升为 `## ` 标题，供 chapter_split 按章切窗。

用法::

    python scripts/ocr_pdf.py --pdf raw/textbooks/x.pdf --out inbox/x-OCR.txt --start 9 --end 12
    python scripts/ocr_pdf.py --pdf raw/textbooks/x.pdf --out inbox/x-OCR.txt          # 全本
    python scripts/ocr_pdf.py --pdf ... --out ... --no-resume                          # 忽略页缓存

页级缓存默认写入 ``parsed/ocr/pages/<pdf 文件名>/NNNN.txt``，中断后重跑会跳过已完成的页。
"""
from __future__ import annotations

import argparse
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

_G: Dict[str, Any] = {}          # 进程内缓存：doc / engine（多进程时每进程各一份）

CHAPTER_RE = re.compile(r"^第[零一二三四五六七八九十百千]{1,3}章[\s、.．:：]*\S")
NOISE_RE = re.compile(r"^[\W_]{2,}$")
_KEY_STRIP_RE = re.compile(r"[\s\u3000、.．:：\-—_·]+")
_TAIL_PAGENO_RE = re.compile(r"[\s\u3000]*[A-Za-z]{0,3}[\s\u3000]*\d{1,4}$")
_TAIL_LETTER_RE = re.compile(r"[\s\u3000]+[A-Za-z]{1,2}$")
_CHAPTER_NO_RE = re.compile(r"^第([零一二三四五六七八九十百千]{1,3})章")
# 盗版书商加在每页的引流水印（四种 OCR 变体），与知识内容无关
_WATERMARK_RE = re.compile(r"(押题|加\s*VX|ks100211)", re.I)
_TOC_LINE_RE = re.compile(r"^第[零一二三四五六七八九十百千]{1,3}[章节]")


def _heading_key(line: str) -> str:
    """标题归一化键：去空白、标点、尾部页码与残留拉丁字母，用于识别跨页重复的页眉。"""
    s = _TAIL_PAGENO_RE.sub("", line)
    s = _TAIL_LETTER_RE.sub("", s)
    s = _KEY_STRIP_RE.sub("", s)
    return re.sub(r"[A-Za-z0-9]", "", s)


def _clean_heading(line: str) -> str:
    """去掉页眉里带的页码 / 残留字母，留下干净的章标题。"""
    s = _TAIL_PAGENO_RE.sub("", line)
    s = _TAIL_LETTER_RE.sub("", s)
    return re.sub(r"[\s\u3000]{2,}", " ", s).strip()


_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(s: str) -> int:
    """中文数字转整数（认 十/百，容 OCR 多写的「一」，如「一十七章」= 17）。"""
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIGIT:
            cur = _CN_DIGIT[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        elif ch == "千":
            total += (cur or 1) * 1000
            cur = 0
    return total + cur


def _int_to_cn(n: int) -> str:
    """整数转中文数字（1..99 足够章号使用）。"""
    digits = "零一二三四五六七八九"
    if n < 10:
        return digits[n]
    tens, ones = divmod(n, 10)
    head = "" if tens == 1 else digits[tens]
    return f"{head}十{digits[ones] if ones else ''}"


def _canon_chapter(line: str) -> Tuple[int, str]:
    """把「第X章 标题」规范成（章号, 「第X章 标题」），顺手洗掉标题里的空格与噪声冒号。"""
    no_m = _CHAPTER_NO_RE.match(line)
    no = _cn_to_int(no_m.group(1)) if no_m else 0
    title = line[no_m.end():] if no_m else line
    title = re.sub(r"[（(]\s*\d+\s*[)）]\s*$", "", title)   # 目录条目尾部的页码「(34)」
    title = re.sub(r"\d+\s*[)）]\s*$", "", title)           # 括号被 OCR 吃掉的情况「无形资产66)」
    title = re.sub(r"[\s\u3000：:·\-—_]+", "", title).rstrip("、，,。.．")
    return no, f"第{_int_to_cn(no) if no else (no_m.group(1) if no_m else '')}章 {title}".strip()


def _render(page: Any, dpi: int) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi)
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    arr = arr.reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:                      # CMYK / RGBA → RGB
        arr = arr[:, :, :3]
    return arr


def _order_lines(items: List[Any]) -> List[str]:
    """按阅读顺序（先纵后横）把检测框拼成行。"""
    rows: List[Tuple[float, float, str]] = []
    for box, text, score in items:
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        rows.append((min(ys), min(xs), (text or "").strip()))
    rows.sort(key=lambda r: (round(r[0] / 12), r[1]))

    lines: List[str] = []
    cur: List[str] = []
    last_bucket = None
    for y, _x, text in rows:
        bucket = round(y / 12)
        if last_bucket is None or bucket == last_bucket:
            cur.append(text)
        else:
            lines.append("".join(cur))
            cur = [text]
        last_bucket = bucket
    if cur:
        lines.append("".join(cur))
    return [ln for ln in (l.strip() for l in lines) if ln and not NOISE_RE.match(ln)]


def _init_worker(pdf: str, dpi: int, threads: int = 0, angle_cls: bool = False) -> None:
    """每个子进程各自持有一份 doc 与 OCR 引擎（ONNX 会话不跨进程共享）。"""
    import os

    if threads:
        os.environ["OMP_NUM_THREADS"] = str(threads)
    import pymupdf
    from rapidocr_onnxruntime import RapidOCR

    _G["doc"] = pymupdf.open(pdf)
    # 教材页面均为正向排版，默认关掉方向分类：单页 8.7s → 5.9s（实测）
    _G["engine"] = RapidOCR(use_angle_cls=angle_cls)
    _G["dpi"] = dpi


def _ocr_page(pno: int) -> Tuple[int, str, int]:
    """单页 OCR：返回（页码，文本，低置信行数）。"""
    img = _render(_G["doc"][pno - 1], _G["dpi"])
    result, _elapse = _G["engine"](img)
    lines = _order_lines(result or [])
    low = sum(1 for it in (result or []) if float(it[2] or 0) < 0.5)
    return pno, "\n".join(lines), low


def ocr_pdf(pdf: Path, out: Path, dpi: int = 200, start: int = 1, end: int = 0,
            min_score: float = 0.5, resume: bool = True, quiet: bool = False,
            workers: int = 1, angle_cls: bool = False) -> Dict[str, Any]:
    import pymupdf                                  # 渲染（新包名，避免 fitz 弃用告警）

    doc = pymupdf.open(str(pdf))
    total = doc.page_count
    last = end if end else total
    last = min(last, total)
    doc.close()

    cache = Path("parsed") / "ocr" / "pages" / re.sub(r"[\\/:*?\"<>|\s]+", "_", pdf.stem)
    if not resume and cache.exists():
        shutil.rmtree(cache, ignore_errors=True)
    cache.mkdir(parents=True, exist_ok=True)

    todo = [p for p in range(start, last + 1)
            if not (resume and (cache / f"{p:04d}.txt").exists())]
    t0 = time.time()
    done = 0
    empty_pages: List[int] = []
    low_conf = 0

    def _absorb(pno: int, text: str, low: int) -> None:
        nonlocal done, low_conf
        (cache / f"{pno:04d}.txt").write_text(text, encoding="utf-8")
        low_conf += low
        done += 1
        if not quiet and done % 10 == 0:
            rate = (time.time() - t0) / done
            print(f"  [{done}/{len(todo)}] 均 {rate:.2f}s/页 | 预计剩 {rate * (len(todo) - done) / 60:.1f} 分钟",
                  flush=True)

    if workers > 1 and len(todo) > 1:
        import multiprocessing as mp
        import os as _os

        threads = max(2, (_os.cpu_count() or 4) // workers)
        with mp.Pool(processes=workers, initializer=_init_worker,
                     initargs=(str(pdf), dpi, threads, angle_cls)) as pool:
            for pno, text, low in pool.imap_unordered(_ocr_page, todo, chunksize=1):
                _absorb(pno, text, low)
    else:
        if todo:                        # 全部已缓存时不必加载模型，直接重组文本
            _init_worker(str(pdf), dpi, 0, angle_cls)
            for pno in todo:
                _, text, low = _ocr_page(pno)
                _absorb(pno, text, low)

    blocks: List[str] = []
    chars_total = 0
    seen_chapters: Dict[str, int] = {}       # 章号 → 首次出现页（页眉与目录都算重复）
    dropped_heads = 0
    dropped_watermarks = 0
    toc_pages: List[int] = []
    pages: List[Tuple[int, List[str], bool]] = []

    for pno in range(start, last + 1):
        page_text = (cache / f"{pno:04d}.txt").read_text(encoding="utf-8")
        kept_lines: List[str] = []
        for ln in page_text.splitlines():
            if _WATERMARK_RE.search(ln):     # 每页一条的引流水印
                dropped_watermarks += 1
                continue
            kept_lines.append(ln)
        page_clean = "\n".join(kept_lines)
        chars_total += len(re.sub(r"\s", "", page_clean))
        if not page_clean.strip():
            empty_pages.append(pno)

        # 目录页：章/节行占比过半 → 页内的「第X章」是目录条目，不当作章标题
        real = [ln for ln in kept_lines if ln.strip()]
        toc_like = bool(real) and sum(1 for ln in real if _TOC_LINE_RE.match(ln.strip())) >= max(3, len(real) * 0.5)
        if toc_like or any(ln.strip() in {"目录", "目　录", "目 录"} for ln in real[:3]):
            toc_like = True
            toc_pages.append(pno)
        pages.append((pno, kept_lines, toc_like))

    # 章名取「全页投票」的最优变体：目录条目与正文页眉都会带上 OCR 噪声（「收入、享费用和利润」），
    # 单看任一处都可能选到带噪声的那条；把每页出现的章名都投一票，重复最多、字数最少的胜出。
    votes: Dict[int, Dict[str, int]] = {}
    for _pno, kept_lines, _toc in pages:
        for ln in kept_lines:
            if CHAPTER_RE.match(ln.strip()) and len(ln.strip()) <= 30:
                no, title = _canon_chapter(_clean_heading(ln.strip()))
                if no and len(title) > len(f"第{_int_to_cn(no)}章"):
                    votes.setdefault(no, {})
                    votes[no][title] = votes[no].get(title, 0) + 1
    best_titles: Dict[int, str] = {}
    for no, counter in votes.items():
        best_titles[no] = min(counter.items(), key=lambda kv: (-kv[1], len(kv[0])))[0]

    for pno, kept_lines, toc_like in pages:
        body: List[str] = []
        for ln in kept_lines:
            if not toc_like and CHAPTER_RE.match(ln) and len(ln) <= 30:
                no, title = _canon_chapter(_clean_heading(ln))
                key = str(no) if no else _heading_key(ln)   # 章号归一化：1/一/一十七/十七 视为同章
                if key in seen_chapters:     # 页眉重复章名：只留首现
                    dropped_heads += 1
                    continue
                seen_chapters[key] = pno
                body.append(f"## {best_titles.get(no, title)}")
            elif toc_like and CHAPTER_RE.match(ln) and len(ln) <= 40:
                # 目录条目同样是 OCR 文本，按投票胜出的规范章名改写，保留尾部页码
                no, _title = _canon_chapter(_clean_heading(ln))
                tail = re.search(r"[（(]?\s*\d+\s*[)）]?\s*$", ln)
                page_no = tail.group(0).strip() if tail else ""
                body.append(f"{best_titles.get(no, ln)} {page_no}".strip())
            else:
                body.append(ln)
        blocks.append(f"<!-- 第 {pno} 页 -->\n" + "\n".join(body))

    header = [
        f"# OCR 规范化教材：{pdf.name}",
        f"# 页数：{last - start + 1}｜范围：{start}-{last}｜字数：{chars_total}",
        f"# OCR 审验：空页 {len(empty_pages)}｜低置信行 {low_conf}｜页眉去重 {dropped_heads}"
        f"｜去水印 {dropped_watermarks}｜目录页 {len(toc_pages)}｜章标题 {len(seen_chapters)}"
        f"｜dpi {dpi}｜引擎 rapidocr_onnxruntime(PP-OCR)｜并发 {workers}",
        f"# 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(header) + "\n\n".join(blocks) + "\n", encoding="utf-8")

    return {"pages": last - start + 1, "chars": chars_total,
            "empty_pages": len(empty_pages), "low_conf": low_conf,
            "seconds": round(time.time() - t0, 1), "out": str(out)}


def main() -> None:
    ap = argparse.ArgumentParser(description="PDF → OCR 文本（本地 PP-OCR，供逐窗派生）")
    ap.add_argument("--pdf", required=True, type=Path, help="源 PDF 路径")
    ap.add_argument("--out", required=True, type=Path, help="输出 .txt（通常放 inbox/）")
    ap.add_argument("--dpi", type=int, default=200, help="渲染精度，默认 200（150 更快、200 更准）")
    ap.add_argument("--start", type=int, default=1, help="起始页（含）")
    ap.add_argument("--end", type=int, default=0, help="结束页（含），0 表示到末页")
    ap.add_argument("--min-score", type=float, default=0.5, help="低于该置信度的行计入审验统计")
    ap.add_argument("--no-resume", action="store_true", help="丢弃页缓存，从头重跑")
    ap.add_argument("--workers", type=int, default=1, help="并发进程数（>1 时每进程分到的 ONNX 线程会被稀释，实测单进程更快）")
    ap.add_argument("--angle-cls", action="store_true", help="启用 0/180° 方向分类（正版教材正向排版可不开）")
    args = ap.parse_args()

    if not args.pdf.exists():
        raise SystemExit(f"PDF 不存在：{args.pdf}")
    stats = ocr_pdf(args.pdf, args.out, dpi=args.dpi, start=args.start, end=args.end,
                    min_score=args.min_score, resume=not args.no_resume,
                    workers=args.workers, angle_cls=args.angle_cls)
    print(f"[完成] {stats['pages']} 页｜{stats['chars']} 字｜空页 {stats['empty_pages']}"
          f"｜低置信行 {stats['low_conf']}｜{stats['seconds']}s → {stats['out']}")


if __name__ == "__main__":
    main()
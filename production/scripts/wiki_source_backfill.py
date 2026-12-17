"""补齐缺失的 `wiki/sources/` 来源摘要页（结构化抽取，不调 LLM）。

背景：`bc ingest` 落库时会顺带生成来源摘要页，但历史批次（尤其是后期补登记的分章物料）
存在「有来源登记、没有摘要页」的断层。本脚本只做一件事：把这类缺口按统一模板补齐，
页面内容全部来自可机器核验的事实，不写原文里没有的论断。

两种页面形态（按证据强度自动选择，不混用）：

- ``text``：`parsed/` 有非空解析文本 → 从原文抽取结构（标题行、字数、首段摘录、章节行），
  摘要段只做「结构陈述」，不解释含义；
- ``no-text``：解析文本为空（图片型 PDF 无文本层 / 旧版 `.doc` 无后端）→ 只登记元数据
  （体积、哈希、页数、章节定位），明确写「本页不含语义摘要，待 OCR 或人工读图」，
  绝不用文件名冒充内容摘要。

铁律对应：
- 不改 `raw/`（只读 `raw_path` 与 `parsed/` 缓存）；
- 不臆造结论：页面所有描述都能回指到文件本身（字节数、页数、抽取字数、哈希）；
- `manifests/source-manifest.json` 由本脚本回写 `source_page` 字段（脚本写清单，符合分层约定）。

用法：
    python scripts/wiki_source_backfill.py                  # 补全部缺口
    python scripts/wiki_source_backfill.py --dry-run        # 只报缺口不写盘
    python scripts/wiki_source_backfill.py --source SRC-TXT-0108
    python scripts/wiki_source_backfill.py --limit 5 --force
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import common

SOURCES_DIR = common.WIKI / "sources"

# 章级文件名：`第一章 总论.pdf` / `第二十三章 财务报告.pdf`（章名里可能夹全角空格）
_CHAPTER_RE = re.compile(r"^第([一二三四五六七八九十百零〇]+)章[\s　]*(.+?)$")

# raw 路径里属于「结构层」而非「科目层」的目录名，解析科目时要跳过
_STRUCT_DIRS = {
    "raw", "textbooks", "slides", "question-bank", "assets", "mindmaps",
    "简略思维导图", "教材", "讲义", "题库", "素材",
}

# 抽取要点里最多列多少条原文标题行（防止页面变成目录复读）
MAX_HEADING_LINES = 12

# OCR 缓存目录（派生层，gitignore）：图片型 PDF 的识别文本落这里，可删可重建
OCR_CACHE_DIR = common.PARSED / "ocr"

# 分章导图所在目录的科目名 → 整册教材名里的关键词（用于给页面挂「正文证据」指针）
_SUBJECT_KEYWORD = {
    "会计": "（会计）",
    "审计": "（审计）",
    "税法": "（税法）",
    "经济法": "（经济法）",
    "财管": "（财务成本管理）",
    "财务成本管理": "（财务成本管理）",
    "战略": "（公司战略与风险管理）",
    "公司战略与风险管理": "（公司战略与风险管理）",
}
# 本脚本生成页的标记：force 只覆盖带此标记的页，绝不动人工/LLM 写的页
GENERATED_MARK = "generated_by: wiki_source_backfill.py"


# --------------------------------------------------------------------------- #
# 文件名 → 章节定位
# --------------------------------------------------------------------------- #
def parse_chapter_info(original_name: str, raw_path: str) -> Dict[str, str]:
    """从「文件名 + raw 目录」解析章节定位，解析不出就返回空串（不猜）。"""
    stem = Path(original_name).stem.strip()
    info: Dict[str, str] = {"chapter_no": "", "chapter_name": "", "subject": "", "series": ""}
    match = _CHAPTER_RE.match(stem)
    if match:
        info["chapter_no"] = match.group(1)
        info["chapter_name"] = match.group(2).strip()
    parts = list(Path(raw_path).parts)
    # series 先判：路径里出现 mindmaps 说明是思维导图系列
    if any(p.lower() == "mindmaps" for p in parts):
        info["series"] = "mindmaps"
    # 科目取第一个不在结构层白名单里的目录（如 …/简略思维导图/会计/第一章 总论.pdf → 会计）
    for part in parts:
        if part.lower() in _STRUCT_DIRS:
            continue
        if part.lower().endswith((".pdf", ".doc", ".docx", ".pptx", ".md", ".txt")):
            continue
        info["subject"] = part
        break
    return info


def _chapter_label(info: Dict[str, str]) -> str:
    """拼出「会计 · 第一章 总论」这类可读定位；缺项就省略，不补默认值。"""
    parts: List[str] = []
    if info.get("subject"):
        parts.append(info["subject"])
    chapter = ""
    if info.get("chapter_no"):
        chapter = f"第{info['chapter_no']}章"
        if info.get("chapter_name"):
            chapter += f" {info['chapter_name']}"
    elif info.get("chapter_name"):
        chapter = info["chapter_name"]
    if chapter:
        parts.append(chapter)
    return " · ".join(parts)


# --------------------------------------------------------------------------- #
# 事实采集
# --------------------------------------------------------------------------- #
def _pdf_page_count(path: Path) -> Optional[int]:
    """读 PDF 页数（只用于登记事实）；pypdf 不可用或读失败返回 None。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415 - 可选依赖，缺了不影响补页
    except Exception:
        return None
    try:
        return len(PdfReader(str(path)).pages)
    except Exception:
        return None


def _text_headings(text: str) -> List[str]:
    """抽取疑似标题行：短行、以「第X章/第X节/一、/（一）」开头或全为短句，最多 N 条。"""
    heads: List[str] = []
    pattern = re.compile(r"^(第[一二三四五六七八九十百零〇]+[章节]|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）)")
    for raw in text.splitlines():
        line = raw.strip()
        if not (4 <= len(line) <= 40):
            continue
        if pattern.match(line):
            if line not in heads:
                heads.append(line)
        if len(heads) >= MAX_HEADING_LINES:
            break
    return heads


def _ocr_labels(text: str, limit: int = 16) -> List[str]:
    """从 OCR 文本里挑导图分支标签：短行、不带句末标点、不是页码/页眉噪声。"""
    labels: List[str] = []
    for raw in text.splitlines():
        line = raw.strip().strip("·•|_—")
        if not (3 <= len(line) <= 18):
            continue
        if line.startswith("#") or line.startswith("## 第"):
            continue
        if re.search(r"[。，；：、！？]$", line):
            continue
        if re.fullmatch(r"[\d\s\.\-—/]+", line):
            continue
        if line in labels:
            continue
        labels.append(line)
        if len(labels) >= limit:
            break
    return labels


def _first_paragraph(text: str) -> str:
    """取首个像正文的段落（≥40 字），截断 200 字，作为原文摘录。"""
    for block in re.split(r"\n\s*\n", text):
        line = " ".join(block.split())
        if len(line) >= 40:
            return line[:200] + ("…" if len(line) > 200 else "")
    return ""


# --------------------------------------------------------------------------- #
# OCR（只对无文本层的图片型 PDF；结果缓存到 parsed/ocr/，不进 git）
# --------------------------------------------------------------------------- #
def ocr_available() -> bool:
    """OCR 依赖是否齐备：pymupdf 渲染 + rapidocr_onnxruntime 识别。"""
    try:
        import pymupdf  # noqa: F401, PLC0415
        from rapidocr_onnxruntime import RapidOCR  # noqa: F401, PLC0415
        return True
    except Exception:
        return False


def ocr_pdf(path: Path, dpi: int = 200) -> str:
    """逐页渲染 PDF 并 OCR，返回按页拼接的文本（每页前加「## 第 N 页」）。"""
    import numpy as np  # noqa: PLC0415 - 仅在 OCR 分支需要
    import pymupdf  # noqa: PLC0415
    from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415

    engine = RapidOCR()
    doc = pymupdf.open(str(path))
    chunks: List[str] = []
    try:
        for index, page in enumerate(doc, start=1):
            pix = page.get_pixmap(dpi=dpi)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            result, _ = engine(img[:, :, :3])
            lines = [item[1] for item in (result or [])]
            if lines:
                chunks.append(f"## 第 {index} 页\n" + "\n".join(lines))
    finally:
        doc.close()
    return "\n\n".join(chunks)


def ocr_text(source: Dict[str, Any], refresh: bool = False) -> str:
    """取来源的 OCR 文本：优先 parsed/ocr/<SID>.txt 缓存，缺了就现场识别并写缓存。"""
    cache = OCR_CACHE_DIR / f"{source['source_id']}.txt"
    if cache.exists() and not refresh:
        return cache.read_text(encoding="utf-8", errors="replace")
    raw = common.ROOT / source["raw_path"] if source.get("raw_path") else None
    if not raw or raw.suffix.lower() != ".pdf" or not raw.exists():
        return ""
    text = ocr_pdf(raw)
    if text.strip():
        OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(text, encoding="utf-8")
    return text


def related_cards(card_manifest: Dict[str, Any], source_id: str, chapter_name: str) -> List[Dict[str, str]]:
    """找关联卡片：先按 source_id 精确挂载，再按「标题含本章名」兜底（标注为标题匹配）。"""
    cards = card_manifest.get("cards", [])
    exact = [c for c in cards if c.get("source_id") == source_id]
    if exact:
        return [{"card_id": c.get("card_id", ""), "title": c.get("title", ""),
                 "path": c.get("path", ""), "via": "同来源挂载"} for c in exact[:5]]
    if not chapter_name or len(chapter_name) < 3:
        return []
    loose = [c for c in cards if chapter_name in (c.get("title") or "")]
    return [{"card_id": c.get("card_id", ""), "title": c.get("title", ""),
             "path": c.get("path", ""), "via": "标题含本章名"} for c in loose[:5]]


def evidence_links(subject: str, manifest: Dict[str, Any]) -> List[str]:
    """找同科目的整册教材与整科导图来源，给分章材料挂正文证据指针（找不到就返回空）。"""
    keyword = _SUBJECT_KEYWORD.get(subject, "")
    if not keyword:
        return []
    lines: List[str] = []
    for source in manifest.get("sources", []):
        if source.get("status") != "active":
            continue
        name = source.get("original_name") or ""
        if keyword not in name:
            continue
        is_book = "官方教材" in name
        is_map = "思维导图" in name
        if not (is_book or is_map):
            continue
        text = common.source_text(source)
        chars = len(text.strip()) if text else 0
        kind = "整册教材" if is_book else "整科导图"
        lines.append(
            f"{kind} `{source['source_id']}`（{name}，已解析 {chars:,} 字）"
        )
        if len(lines) >= 2:
            break
    return lines


# --------------------------------------------------------------------------- #
# 页面渲染
# --------------------------------------------------------------------------- #
def _frontmatter(source: Dict[str, Any], page_kind: str) -> str:
    return (
        "---\n"
        f"source_id: {source['source_id']}\n"
        f"original_name: {source['original_name']}\n"
        f"category: {source.get('category', '')}\n"
        f"imported_at: {source.get('imported_at', '')}\n"
        f"status: {source.get('status', 'active')}\n"
        f"page_kind: {page_kind}\n"
        "generated_by: wiki_source_backfill.py（结构化抽取，未经 LLM 改写）\n"
        "---\n"
    )


def render_no_text_page(source: Dict[str, Any], facts: Dict[str, Any],
                        cards: List[Dict[str, str]]) -> str:
    """无文本层材料页：只登记元数据与章节定位，明确声明缺语义摘要。"""
    info = facts["chapter"]
    label = _chapter_label(info) or source["original_name"]
    size = facts.get("bytes", 0)
    pages = facts.get("pages")
    pages_text = f"{pages} 页" if pages else "页数未读取（pypdf 不可用或读取失败）"
    body = [
        f"# 来源摘要：{source['original_name']}",
        "",
        f"- 原始文件：`{source['raw_path']}`",
        f"- 分类：{source.get('category', '')}",
        f"- 哈希：`{source.get('sha256', '')}`",
        f"- 解析状态：{source.get('parse_status', '未解析')}（抽取字数 0）",
        f"- 文件体积：{size:,} 字节；{pages_text}",
        f"- 章节定位：{label}",
        "",
        "## 内容摘要",
        facts["no_text_reason"],
        "",
        "## 提取要点",
    ]
    bullets = [f"章节定位：{label}"]
    if info.get("series") == "mindmaps":
        bullets.append("材料类型：简略思维导图（图片型 PDF，无文本层）")
    bullets.append("文本层：抽取 0 字，当前无法自动生成语义摘要")
    bullets.extend(f"关联卡片：{c['card_id']} {c['title']}（{c['via']}）" for c in cards)
    if not cards:
        bullets.append("关联卡片：暂无（本材料未直接挂载卡片）")
    body.extend(f"- {b}" for b in bullets)
    body += ["", "## 正文证据"]
    evidence = facts.get("evidence") or []
    if evidence:
        body.append("本材料本身无文本层，正文以同科目已解析来源为准：")
        body.append("")
        body.extend(f"- {e}" for e in evidence)
    else:
        body.append("暂无同科目整册教材来源可指（补登后重跑本脚本即可回填）。")
    body += [
        "",
        "## 待办",
        "- 如需语义摘要：OCR 本文件或人工读图后补写「内容摘要」段；补齐前本页只作为溯源与章节定位入口",
    ]
    return _frontmatter(source, "no-text") + "\n" + "\n".join(body) + "\n"


def render_text_page(source: Dict[str, Any], facts: Dict[str, Any],
                     cards: List[Dict[str, str]]) -> str:
    """有解析文本的材料页：结构陈述 + 原文摘录，不做语义解释。"""
    info = facts["chapter"]
    label = _chapter_label(info) or source["original_name"]
    chars = facts.get("chars", 0)
    body = [
        f"# 来源摘要：{source['original_name']}",
        "",
        f"- 原始文件：`{source['raw_path']}`",
        f"- 分类：{source.get('category', '')}",
        f"- 哈希：`{source.get('sha256', '')}`",
        f"- 解析引擎：{source.get('parse_engine', '未知')}；解析字数：{chars:,}",
        f"- 章节定位：{label}",
        "",
        "## 内容摘要",
        f"该材料解析后共 {chars:,} 字。以下为原文结构陈述（标题行与首段原文摘录），不含解释性论断：",
        "",
    ]
    heads = facts.get("headings") or []
    if heads:
        body.append("检测到的标题行：")
        body.extend(f"- {h}" for h in heads)
        body.append("")
    first = facts.get("first_paragraph") or ""
    if first:
        body += ["首段原文摘录：", "", f"> {first}", ""]
    body.append("## 提取要点")
    bullets = [f"章节定位：{label}", f"解析字数：{chars:,} 字", f"标题行：{len(heads)} 条"]
    bullets.extend(f"关联卡片：{c['card_id']} {c['title']}（{c['via']}）" for c in cards)
    if not cards:
        bullets.append("关联卡片：暂无（本材料未直接挂载卡片）")
    body.extend(f"- {b}" for b in bullets)
    evidence = facts.get("evidence") or []
    if evidence:
        body += ["", "## 正文证据"]
        body.extend(f"- {e}" for e in evidence)
    return _frontmatter(source, "text") + "\n" + "\n".join(body) + "\n"


def render_ocr_page(source: Dict[str, Any], facts: Dict[str, Any],
                    cards: List[Dict[str, str]], summary: Optional[Dict[str, Any]] = None) -> str:
    """OCR 页：有 Agent 撰写的摘要就写明来源与校验要求，没有就只报 OCR 字数与标题线索。"""
    info = facts["chapter"]
    label = _chapter_label(info) or source["original_name"]
    chars = facts.get("chars", 0)
    body = [
        f"# 来源摘要：{source['original_name']}",
        "",
        f"- 原始文件：`{source['raw_path']}`",
        f"- 分类：{source.get('category', '')}",
        f"- 哈希：`{source.get('sha256', '')}`",
        f"- 解析状态：无文本层 → OCR 抽取 {chars:,} 字（引擎 rapidocr，200 dpi）",
        f"- 章节定位：{label}",
        "",
        "## 内容摘要",
    ]
    if summary and summary.get("summary"):
        body.append(summary["summary"])
        body.append("")
        body.append("> 摘要依据 OCR 文本撰写（非教材正文原句）；OCR 可能丢字、串行，"
                    "引用前须回看原图或整册教材核对。")
    else:
        body.append(f"该件为图片型 PDF，已 OCR 抽取 {chars:,} 字，但尚未撰写语义摘要；"
                    "下列标题行可用于了解导图分支结构。")
    heads = facts.get("headings") or []
    body += ["", "## 提取要点"]
    points = (summary or {}).get("points") or heads[:MAX_HEADING_LINES]
    if points:
        body.extend(f"- {p}" for p in points)
    else:
        body.append("- OCR 未识别出可用标题行")
    if cards:
        body.extend(f"- 关联卡片：{c['card_id']} {c['title']}（{c['via']}）" for c in cards)
    else:
        body.append("- 关联卡片：暂无（本材料未直接挂载卡片）")
    evidence = facts.get("evidence") or []
    body += ["", "## 正文证据"]
    if evidence:
        body.append("导图无正文，正文以同科目已解析来源为准：")
        body.append("")
        body.extend(f"- {e}" for e in evidence)
    else:
        body.append("暂无同科目整册教材来源可指（补登后重跑本脚本即可回填）。")
    return _frontmatter(source, "ocr-text") + "\n" + "\n".join(body) + "\n"


# --------------------------------------------------------------------------- #
# 缺口收集与主流程
# --------------------------------------------------------------------------- #
def _page_path(source_id: str) -> Path:
    return SOURCES_DIR / f"{source_id}.md"


def collect_missing(manifest: Dict[str, Any], include_archived: bool = False,
                    force: bool = False) -> List[Dict[str, Any]]:
    """收集「清单里 active、但 wiki/sources 没有页」的来源（archived 页在 _archive/，默认不算缺口）。

    ``force=True`` 时把已有页的来源也纳入（用于覆盖重写，模板或章节解析改过之后重跑）。
    """
    missing: List[Dict[str, Any]] = []
    for source in manifest.get("sources", []):
        if not include_archived and source.get("status") == "archived":
            continue
        if force:
            missing.append(source)
            continue
        page = source.get("source_page") or ""
        if page and not page.startswith("_archive") and (common.ROOT / page).exists():
            continue
        if _page_path(source["source_id"]).exists():
            continue
        missing.append(source)
    return missing


def _collect_facts(source: Dict[str, Any], use_ocr: bool = False) -> Tuple[str, Dict[str, Any]]:
    """判定页面形态并采集事实：返回 (page_kind, facts)。"""
    text = common.source_text(source)
    chapter = parse_chapter_info(source.get("original_name", ""), source.get("raw_path", ""))
    raw = common.ROOT / source["raw_path"] if source.get("raw_path") else None
    facts: Dict[str, Any] = {
        "chapter": chapter,
        "bytes": raw.stat().st_size if raw and raw.exists() else 0,
        "pages": _pdf_page_count(raw) if raw and raw.suffix.lower() == ".pdf" else None,
    }
    if text.strip():
        facts.update({
            "chars": len(text.strip()),
            "headings": _text_headings(text),
            "first_paragraph": _first_paragraph(text),
        })
        return "text", facts
    suffix = raw.suffix.lower() if raw else ""
    # 图片型 PDF：给了 --ocr 且依赖齐备才识别，识别不出仍退回 no-text（不伪造内容）
    if suffix == ".pdf" and use_ocr and ocr_available():
        ocr = ocr_text(source)
        if ocr.strip():
            facts.update({
                "chars": len(ocr.strip()),
                "headings": _ocr_labels(ocr),
                "first_paragraph": _first_paragraph(ocr),
            })
            return "ocr-text", facts
    if suffix == ".pdf":
        facts["no_text_reason"] = (
            "该 PDF 无文本层（图片型导出/扫描件），现有解析后端抽取字数为 0，"
            "因此本页不含语义摘要，只登记可机器核验的元数据与章节定位。"
        )
    elif suffix == ".doc":
        facts["no_text_reason"] = (
            "该文件是旧版 Word 二进制（`.doc`），内建解析后端不支持，抽取字数为 0。"
            "需另存为 `.docx` 后重跑 `bc parse` 才能补语义摘要。"
        )
    else:
        facts["no_text_reason"] = (
            f"该文件（{suffix or '无扩展名'}）未产出解析文本，抽取字数为 0；"
            "本页只登记元数据，语义摘要待可解析后补写。"
        )
    return "no-text", facts


def backfill(dry_run: bool = False, only_source: str = "", limit: int = 0,
             force: bool = False, use_ocr: bool = False,
             summaries: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """补页主流程，返回统计。`force` 时覆盖已存在的页（默认跳过）。

    ``use_ocr`` 让图片型 PDF 走 OCR；``summaries`` 是 {source_id: {summary, points}}，
    用于把 Agent 依据 OCR 文本撰写的摘要写进页面（不传就只报 OCR 字数与标题线索）。
    """
    manifest = common.load_json(common.SOURCE_MANIFEST)
    card_manifest = common.load_json(common.CARD_MANIFEST)
    summaries = summaries or {}
    missing = collect_missing(manifest, force=force)
    if only_source:
        missing = [s for s in missing if s["source_id"] == only_source]
    if limit > 0:
        missing = missing[:limit]

    stats = {"text": 0, "ocr-text": 0, "no-text": 0, "skipped": 0, "protected": 0,
             "written": 0, "summarized": 0}
    for source in missing:
        page = _page_path(source["source_id"])
        if page.exists():
            if not force:
                stats["skipped"] += 1
                continue
            # force 只覆盖本脚本生成的页；人工/LLM 写的页不动，避免把摘要换成模板
            if GENERATED_MARK not in page.read_text(encoding="utf-8", errors="replace"):
                stats["protected"] += 1
                continue
        kind, facts = _collect_facts(source, use_ocr=use_ocr)
        facts["evidence"] = evidence_links(facts["chapter"].get("subject", ""), manifest)
        cards = related_cards(card_manifest, source["source_id"],
                              facts["chapter"].get("chapter_name", ""))
        if kind == "text":
            content = render_text_page(source, facts, cards)
        elif kind == "ocr-text":
            summary = summaries.get(source["source_id"])
            if summary and summary.get("summary"):
                stats["summarized"] += 1
            content = render_ocr_page(source, facts, cards, summary)
        else:
            content = render_no_text_page(source, facts, cards)
        stats[kind] += 1
        if dry_run:
            continue
        SOURCES_DIR.mkdir(parents=True, exist_ok=True)
        page.write_text(content, encoding="utf-8")
        source["source_page"] = common.rel_posix(page)
        stats["written"] += 1

    if not dry_run and stats["written"]:
        common.save_json(common.SOURCE_MANIFEST, manifest)
        common.append_log(
            "source-page-backfill",
            f"{stats['written']} 个来源",
            "补齐缺失的 wiki/sources 摘要页",
            "wiki_source_backfill.py",
            f"text={stats['text']} / ocr-text={stats['ocr-text']} / no-text={stats['no-text']}"
            f" / 含摘要={stats['summarized']}",
        )
    return stats


def _load_summaries(path: str) -> Dict[str, Any]:
    """读取 Agent 代写摘要 JSON：{source_id: {summary, points[]}}，字段缺失即报错。"""
    if not path:
        return {}
    data = common.load_json(Path(path))
    result: Dict[str, Any] = {}
    for sid, item in data.items():
        if not isinstance(item, dict):
            raise SystemExit(f"摘要 JSON 结构不对：{sid} 不是对象")
        summary = str(item.get("summary", "")).strip()
        if not summary:
            raise SystemExit(f"摘要 JSON 缺 summary：{sid}")
        points = [str(p).strip() for p in item.get("points", []) if str(p).strip()]
        result[sid] = {"summary": summary, "points": points}
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="补齐缺失的 wiki/sources 来源摘要页（结构化抽取）")
    parser.add_argument("--dry-run", action="store_true", help="只统计缺口，不写盘")
    parser.add_argument("--source", default="", help="只补指定 source_id")
    parser.add_argument("--limit", type=int, default=0, help="最多补几页（0=全部）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的页")
    parser.add_argument("--ocr", action="store_true",
                        help="图片型 PDF 走 OCR（需 pymupdf + rapidocr-onnxruntime）")
    parser.add_argument("--summary-json", default="",
                        help="Agent 撰写的摘要 JSON（{source_id: {summary, points}}）")
    args = parser.parse_args()
    if args.ocr and not ocr_available():
        print("OCR 依赖缺失：pip install pymupdf rapidocr-onnxruntime")
        return 2
    stats = backfill(dry_run=args.dry_run, only_source=args.source,
                     limit=args.limit, force=args.force, use_ocr=args.ocr,
                     summaries=_load_summaries(args.summary_json))
    mode = "预演" if args.dry_run else "补页"
    print(f"{mode}完成：{stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

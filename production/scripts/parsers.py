"""二进制物料解析器（可插拔后端）。

把 ``raw/`` 中的 PDF / PPTX 抽取为纯文本，落到派生层 ``parsed/``；
**不回写 raw**，原始二进制保持冻结。后端缺失时返回 ``needs-lib``，由调用方记录并提示安装。

支持后端：
- PPTX：``python-pptx``（已装即用）；抽取每页文本框与表格文本；
- PDF：依次尝试 ``pypdf`` → ``pymupdf(fitz)`` → ``pdfplumber``，均未装则 ``needs-lib``；
- 通用：``markitdown``（可选后端）把 PDF / PPTX / DOCX / XLSX 转 Markdown，
  保留 PPTX 备注页（讲稿）与表格结构，再复用 Markdown 块解析生成统一 IR。
  引擎由 ``get_parser(path, engine=...)`` 选择：``auto``（内建优先、缺库时 markitdown 兜底）、
  ``builtin``（只用内建）、``markitdown``（强制走 markitdown）。

新增格式：在 ``PARSERS`` 注册表按扩展名挂载新的 Parser 即可。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# 屏蔽 pypdf 关于损坏 pointing object 的告警噪声（不影响文本抽取）
logging.getLogger("pypdf").setLevel(logging.ERROR)

# markitdown 可接管的扩展名（其余格式仍走内建解析器）
MARKITDOWN_EXTS = (".pdf", ".pptx", ".docx", ".xlsx", ".xls")


def _module_available(module: str) -> bool:
    """延迟探测模块是否可导入；缺包返回 False 而非抛错。"""
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


@dataclass
class ParsedResult:
    """解析结果。"""

    text: str
    status: str  # parsed | empty | needs-lib | failed
    engine: str = ""
    note: str = ""
    doc: Optional[dict] = None  # 统一文档 IR（见 scripts/ir.py）


class BaseParser:
    """解析器接口：``supported`` 声明能否处理，``parse`` 返回纯文本。"""

    ext: str = ""

    def supported(self) -> bool:
        raise NotImplementedError

    def parse(self, path: Path) -> ParsedResult:
        raise NotImplementedError


class PptxParser(BaseParser):
    ext = ".pptx"

    def supported(self) -> bool:
        try:
            import pptx  # noqa: F401
            return True
        except ImportError:
            return False

    def parse(self, path: Path) -> ParsedResult:
        from pptx import Presentation

        prs = Presentation(str(path))
        blocks: list[str] = []
        for idx, slide in enumerate(prs.slides, start=1):
            slide_text: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        slide_text.append(t)
                if shape.has_table:
                    for row in shape.table.rows:
                        cells = [c.text.strip() for c in row.cells]
                        slide_text.append(" | ".join(cells))
            if slide_text:
                blocks.append(f"## 幻灯片 {idx}\n" + "\n".join(slide_text))
        text = "\n\n".join(blocks).strip()
        if not text:
            return ParsedResult(text="", status="empty", engine="python-pptx", note="未抽取到文本")
        return ParsedResult(text=text, status="parsed", engine="python-pptx")


class PdfParser(BaseParser):
    ext = ".pdf"

    def supported(self) -> bool:
        return any(
            self._has(mod) for mod in ("pypdf", "fitz", "pdfplumber")
        )

    @staticmethod
    def _has(module: str) -> bool:
        import importlib.util

        return importlib.util.find_spec(module) is not None

    def parse(self, path: Path) -> ParsedResult:
        if self._has("pypdf"):
            return self._via_pypdf(path)
        if self._has("fitz"):
            return self._via_pymupdf(path)
        if self._has("pdfplumber"):
            return self._via_pdfplumber(path)
        return ParsedResult(text="", status="needs-lib", note="未安装 PDF 解析库：pip install pypdf")

    @staticmethod
    def _via_pypdf(path: Path) -> ParsedResult:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(f"## 第 {i} 页\n{p}" for i, p in enumerate(pages, 1) if p)
        status = "parsed" if text.strip() else "empty"
        return ParsedResult(text=text, status=status, engine="pypdf")

    @staticmethod
    def _via_pymupdf(path: Path) -> ParsedResult:
        import fitz

        doc = fitz.open(str(path))
        pages = []
        for i, page in enumerate(doc, 1):
            t = page.get_text().strip()
            if t:
                pages.append(f"## 第 {i} 页\n{t}")
        doc.close()
        text = "\n\n".join(pages)
        status = "parsed" if text.strip() else "empty"
        return ParsedResult(text=text, status=status, engine="pymupdf")

    @staticmethod
    def _via_pdfplumber(path: Path) -> ParsedResult:
        import pdfplumber

        pages = []
        with pdfplumber.open(str(path)) as pdf:
            for i, page in enumerate(pdf.pages, 1):
                t = (page.extract_text() or "").strip()
                if t:
                    pages.append(f"## 第 {i} 页\n{t}")
        text = "\n\n".join(pages)
        status = "parsed" if text.strip() else "empty"
        return ParsedResult(text=text, status=status, engine="pdfplumber")


def _parse_mermaid(text: str):
    """把 mermaid 子集解析成 (kind, nodes, edges)；无法解析返回 None。

    支持：flowchart/graph 的 ``A[标签] --> B[标签]`` 与 ``A --> B``；mindmap 缩进树。
    """
    import re

    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    head = lines[0].strip().lower()
    node_re = re.compile(r"([A-Za-z0-9_]+)\s*(?:\[([^\]]*)\]|\(([^)]*)\)|\{([^}]*)\})?")
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def label_of(raw: str, fallback: str) -> str:
        hit = node_re.fullmatch(raw.strip())
        if not hit:
            return raw.strip()[:20] or fallback
        text_ = next((g for g in hit.groups()[1:] if g), "")
        return (text_ or hit.group(1)).strip()[:20]

    if head.startswith(("flowchart", "graph")):
        for line in lines[1:]:
            if "-->" not in line:
                continue
            left, right = line.split("-->", 1)
            left_id = node_re.match(left.strip()).group(1) if node_re.match(left.strip()) else left.strip()
            right_id = node_re.match(right.strip()).group(1) if node_re.match(right.strip()) else right.strip()
            nodes.setdefault(left_id, {"id": left_id, "label": label_of(left, left_id)})
            nodes.setdefault(right_id, {"id": right_id, "label": label_of(right, right_id)})
            edges.append({"from": left_id, "to": right_id})
        return ("flowchart", list(nodes.values()), edges) if nodes else None

    if head == "mindmap":
        stack: list[tuple[int, str]] = []
        for index, line in enumerate(lines[1:], start=1):
            indent = len(line) - len(line.lstrip())
            label = line.strip()[:20]
            node_id = f"n{index}"
            nodes[node_id] = {"id": node_id, "label": label}
            while stack and stack[-1][0] >= indent:
                stack.pop()
            if stack:
                edges.append({"from": stack[-1][1], "to": node_id})
            stack.append((indent, node_id))
        return ("mindmap", list(nodes.values()), edges) if nodes else None
    return None


def _mermaid_block(text: str, line: int = 0):
    import ir

    parsed = _parse_mermaid(text)
    if not parsed:
        return ir.code(text, lang="mermaid", line=line)
    kind, nodes, edges = parsed
    return ir.diagram(kind, nodes, edges, line=line)


def build_markdown_doc(text: str, name: str, source: str = "markdown"):
    """把 Markdown 文本切成 IR 块并组装 doc；无有效块返回 None。

    供 ``MarkdownParser``（.md 原文）与 ``MarkItDownParser``（markitdown 转换产物）共用，
    保证两条路径产出同一套块结构与 ``parsed/*.txt`` 渲染口径。
    """
    import re

    import ir

    lines = text.splitlines()
    blocks = []
    buf: list[str] = []
    buf_line = 0

    def flush() -> None:
        nonlocal buf
        if buf:
            blocks.append(ir.para(" ".join(x.strip() for x in buf if x.strip()), line=buf_line + 1))
            buf = []

    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if stripped.startswith("```"):
            flush()
            lang = stripped[3:].strip()
            j = i + 1
            body = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                body.append(lines[j])
                j += 1
            blocks.append(_mermaid_block("\n".join(body), line=i + 1) if lang.lower() == "mermaid"
                          else ir.code("\n".join(body), lang=lang, line=i + 1))
            i = j + 1
            continue
        if heading:
            flush()
            blocks.append(ir.heading(heading.group(2), len(heading.group(1)), line=i + 1))
            i += 1
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if any(set(c) - set("-: ") for c in cells):
                    rows.append(cells)
                i += 1
            if rows:
                blocks.append(ir.table(rows, line=i))
            continue
        if not stripped:
            flush()
            i += 1
            continue
        if not buf:
            buf_line = i
        buf.append(raw)
        i += 1
    flush()

    if not blocks:
        return None
    return ir.build_doc(name, source, blocks)


class MarkdownParser(BaseParser):
    ext = ".md"

    def supported(self) -> bool:
        return True

    def parse(self, path: Path) -> ParsedResult:
        doc = build_markdown_doc(path.read_text(encoding="utf-8", errors="replace"), path.stem)
        if doc is None:
            return ParsedResult(text="", status="empty", engine="markdown", note="空 Markdown")
        return ParsedResult(text=doc["text"], status="parsed", engine="markdown", doc=doc)


class TextParser(BaseParser):
    ext = ".txt"

    def supported(self) -> bool:
        return True

    def parse(self, path: Path) -> ParsedResult:
        import ir

        blocks = []
        for index, chunk in enumerate(path.read_text(encoding="utf-8", errors="replace").split("\n\n")):
            text = chunk.strip()
            if text:
                blocks.append(ir.para(text, block=index + 1))
        if not blocks:
            return ParsedResult(text="", status="empty", engine="text", note="空文本")
        doc = ir.build_doc(path.stem, "text", blocks)
        return ParsedResult(text=doc["text"], status="parsed", engine="text", doc=doc)


class DocxParser(BaseParser):
    ext = ".docx"

    def supported(self) -> bool:
        try:
            import docx  # noqa: F401
            return True
        except ImportError:
            return False

    def parse(self, path: Path) -> ParsedResult:
        import ir
        from docx import Document

        document = Document(str(path))
        blocks = []
        for index, para in enumerate(document.paragraphs, start=1):
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name or "").lower()
            if style.startswith("heading"):
                level = "".join(ch for ch in style if ch.isdigit()) or "1"
                blocks.append(ir.heading(text, int(level), para=index))
            else:
                blocks.append(ir.para(text, para=index))
        for t_index, table in enumerate(document.tables, start=1):
            rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
            if rows:
                blocks.append(ir.table(rows, para=f"table-{t_index}"))
        if not blocks:
            return ParsedResult(text="", status="empty", engine="python-docx", note="未抽取到文本")
        doc = ir.build_doc(path.stem, "docx", blocks)
        return ParsedResult(text=doc["text"], status="parsed", engine="python-docx", doc=doc)


class XlsxParser(BaseParser):
    ext = ".xlsx"

    def supported(self) -> bool:
        try:
            import openpyxl  # noqa: F401
            return True
        except ImportError:
            return False

    def parse(self, path: Path) -> ParsedResult:
        import openpyxl

        import ir

        workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        blocks = []
        for sheet in workbook.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if cell is None else str(cell).strip() for cell in row]
                if any(cells):
                    rows.append(cells)
            if rows:
                blocks.append(ir.table(rows, sheet=sheet.title))
        workbook.close()
        if not blocks:
            return ParsedResult(text="", status="empty", engine="openpyxl", note="空工作簿")
        doc = ir.build_doc(path.stem, "xlsx", blocks)
        return ParsedResult(text=doc["text"], status="parsed", engine="openpyxl", doc=doc)


class MermaidParser(BaseParser):
    ext = ".mmd"

    def supported(self) -> bool:
        return True

    def parse(self, path: Path) -> ParsedResult:
        import ir

        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            return ParsedResult(text="", status="empty", engine="mermaid", note="空图")
        block = _mermaid_block(text, line=1)
        doc = ir.build_doc(path.stem, "mermaid", [block])
        kind = "diagram" if block["type"] == "diagram" else "code"
        return ParsedResult(text=doc["text"], status="parsed", engine="mermaid",
                            note="" if kind == "diagram" else "无法解析为图，按代码块保留", doc=doc)


class MarkItDownParser(BaseParser):
    """markitdown 通用后端：PDF / PPTX / DOCX / XLSX → Markdown → 统一 IR。

    与内建解析器的差别：markitdown 会保留 PPTX 备注页（讲稿）、表格结构与标题层级，
    更适合后续卡片派生；转换结果交给 ``build_markdown_doc`` 复用同一套块解析，
    因此 ``parsed/*.txt`` 的渲染口径与 .md 来源一致。
    """

    def __init__(self, ext: str) -> None:
        self.ext = ext.lower()

    def supported(self) -> bool:
        return _module_available("markitdown")

    def parse(self, path: Path) -> ParsedResult:
        try:
            from markitdown import MarkItDown
        except Exception as exc:  # 依赖被半装坏时按缺库处理
            return ParsedResult(text="", status="needs-lib", note=f"markitdown 不可用：{exc}")

        try:
            converted = MarkItDown().convert(str(path), **self._convert_kwargs())
        except Exception as exc:  # 单文件转换失败不抛给上层统计口径之外
            fallback = self._fallback_on_resource_limit(exc, path)
            if fallback is not None:
                return fallback
            return ParsedResult(text="", status="failed", engine="markitdown",
                                note=f"{type(exc).__name__}: {exc}"[:200])

        md_text = (getattr(converted, "text_content", "") or "").strip()
        if not md_text:
            return ParsedResult(text="", status="empty", engine="markitdown", note="未抽取到文本")

        doc = build_markdown_doc(md_text, path.stem, source="markitdown")
        if doc is None:
            return ParsedResult(text="", status="empty", engine="markitdown", note="转换结果无有效块")
        return ParsedResult(text=doc["text"], status="parsed", engine="markitdown", doc=doc)

    # -- 内部：PDF 限流与回退 -------------------------------------------------
    @staticmethod
    def _pdf_limits():
        """按环境变量放宽 markitdown 的 PDF 输入上限；未配置则沿用库默认（128MB）。

        教材电子书常有 300MB+ 的图片型 PDF，默认上限会直接拒收。放宽只是允许读取，
        并不改变「抽不出文本就记 empty」的口径；显存/内存风险由调用方自行承担。
        """
        raw = os.getenv("BOARDCRAFT_MARKITDOWN_PDF_MB", "").strip()
        if not raw:
            return None
        try:
            from markitdown._pdf_limits import PdfLimits

            megabytes = max(1, int(raw))
            return PdfLimits(max_input_bytes=megabytes * 1024 * 1024)
        except Exception:  # 旧版 markitdown 没有该钩子
            return None

    def _convert_kwargs(self) -> dict:
        if self.ext != ".pdf":
            return {}
        limits = self._pdf_limits()
        return {"pdf_limits": limits} if limits is not None else {}

    def _fallback_on_resource_limit(self, exc: Exception, path: Path) -> Optional[ParsedResult]:
        """markitdown 因资源上限拒收时，退回内建解析器，保持大批电子书仍能出文本。"""
        if "ResourceLimitExceeded" not in type(exc).__name__:
            return None
        builtin = PARSERS.get(self.ext)
        if builtin is None or isinstance(builtin, MarkItDownParser) or not builtin.supported():
            return None
        result = builtin.parse(path)
        note = "markitdown 超出资源上限，已回退内建解析"
        result.note = f"{result.note}；{note}" if result.note else note
        return result


PARSERS: dict[str, BaseParser] = {
    ".pptx": PptxParser(),
    ".pdf": PdfParser(),
    ".md": MarkdownParser(),
    ".markdown": MarkdownParser(),
    ".txt": TextParser(),
    ".docx": DocxParser(),
    ".xlsx": XlsxParser(),
    ".xls": XlsxParser(),
    ".mmd": MermaidParser(),
    ".mermaid": MermaidParser(),
}


def get_parser(path: Path, engine: str = "auto") -> Optional[BaseParser]:
    """按扩展名与解析引擎取解析器；无对应解析器返回 None。

    - ``builtin``：只用内建后端（python-pptx / pypdf 系 / python-docx / openpyxl）；
    - ``markitdown``：可接管的扩展名强制走 markitdown，其余仍回退内建；
    - ``auto``：内建后端可用就用内建（保持既有缓存口径），内建缺库时用 markitdown 兜底。
    """
    ext = path.suffix.lower()
    engine = (engine or "auto").lower()
    builtin = PARSERS.get(ext)

    if engine == "markitdown":
        if ext in MARKITDOWN_EXTS and _module_available("markitdown"):
            return MarkItDownParser(ext)
        return builtin
    if engine == "builtin":
        return builtin
    if builtin is not None and builtin.supported():
        return builtin
    if ext in MARKITDOWN_EXTS and _module_available("markitdown"):
        return MarkItDownParser(ext)
    return builtin

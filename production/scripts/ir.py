"""统一文档 IR：解析器输出的结构化中间层。

设计约束（见 docs/plans/2026-12-13-多格式Inbox规划.md）：
- ``text`` 保持旧的纯文本兼容；
- ``doc`` 是 ``parsed/<source_id>.doc.json`` 的内容：块序列 + 锚点；
- 解析器只还原结构，不做理解；锚点必须能回指原文位置。

块类型：``heading`` / ``para`` / ``table`` / ``diagram`` / ``code``。
锚点字段按来源不同：``page``（PDF）、``slide``（PPTX）、``line``（md/txt）、
``para``（docx）、``sheet``（xlsx）、``block``（mermaid）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

BLOCK_TYPES = {"heading", "para", "table", "diagram", "code"}


def heading(text: str, level: int = 1, **anchor: Any) -> Dict[str, Any]:
    return {"type": "heading", "level": max(1, min(6, int(level))), "text": text.strip(), "anchor": anchor}


def para(text: str, **anchor: Any) -> Dict[str, Any]:
    return {"type": "para", "text": text.strip(), "anchor": anchor}


def table(rows: List[List[str]], **anchor: Any) -> Dict[str, Any]:
    return {"type": "table", "rows": rows, "anchor": anchor}


def diagram(kind: str, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], **anchor: Any) -> Dict[str, Any]:
    return {"type": "diagram", "kind": kind, "nodes": nodes, "edges": edges, "anchor": anchor}


def code(text: str, lang: str = "", **anchor: Any) -> Dict[str, Any]:
    return {"type": "code", "lang": lang, "text": text, "anchor": anchor}


def build_doc(source_id: str, engine: str, blocks: List[Dict[str, Any]], text: Optional[str] = None) -> Dict[str, Any]:
    return {
        "source_id": source_id,
        "engine": engine,
        "blocks": blocks,
        "text": text if text is not None else to_text(blocks),
    }


def to_text(blocks: List[Dict[str, Any]]) -> str:
    """IR → 兼容旧消费方的纯文本（保留标题层级与表格可读性）。"""
    lines: List[str] = []
    for block in blocks:
        kind = block.get("type")
        if kind == "heading":
            lines.append("#" * block.get("level", 1) + " " + block.get("text", ""))
        elif kind == "para":
            lines.append(block.get("text", ""))
        elif kind == "table":
            for row in block.get("rows", []):
                lines.append(" | ".join(str(cell) for cell in row))
        elif kind == "diagram":
            labels = [node.get("label", node.get("id", "")) for node in block.get("nodes", [])]
            lines.append("[图] " + " → ".join(labels))
        elif kind == "code":
            lines.append(block.get("text", ""))
        lines.append("")
    return "\n".join(lines).strip()


def validate_doc(doc: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    if not doc.get("source_id"):
        errors.append("缺少 source_id")
    if not doc.get("engine"):
        errors.append("缺少 engine")
    blocks = doc.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        errors.append("blocks 必须是非空数组")
        return errors
    for index, block in enumerate(blocks, start=1):
        kind = block.get("type")
        if kind not in BLOCK_TYPES:
            errors.append(f"第 {index} 块类型非法：{kind}")
            continue
        if kind in ("heading", "para") and not (block.get("text") or "").strip():
            errors.append(f"第 {index} 块文本为空")
        if kind == "table" and not block.get("rows"):
            errors.append(f"第 {index} 块是空表格")
        if kind == "diagram" and not block.get("nodes"):
            errors.append(f"第 {index} 块没有节点")
        if not isinstance(block.get("anchor"), dict):
            errors.append(f"第 {index} 块缺少 anchor")
    return errors


def stats(doc: Dict[str, Any]) -> Dict[str, int]:
    counts = {kind: 0 for kind in BLOCK_TYPES}
    for block in doc.get("blocks") or []:
        kind = block.get("type")
        if kind in counts:
            counts[kind] += 1
    counts["blocks"] = len(doc.get("blocks") or [])
    counts["chars"] = len(doc.get("text") or "")
    return counts

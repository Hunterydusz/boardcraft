"""环节④：RAG 取依据 → 按 SlideMaster 契约生成板书 JSON。

职责（遵守 AGENTS.md 第 4 节与 templates/slide-master.md）：
- 输入：检索主题词（--topic）或指定卡片（--card <card_id>）；
- 依据只来自命中的业务卡片 / wiki，不引入未登记的新准则结论；
- 解析卡片「核心要点 / 易错点 / 板书建议」段落，映射为 slides/elements；
- 规则降级生成：无 LLM 也能产出合法板书 JSON；要点单板 ≤6，溢出拆板；
- 产物落 ``boards/<slug>.json``，供 TTS 脚本与 Manim 渲染下游使用。

用法：
    python scripts/board_gen.py --topic "收入确认五步法"
    python scripts/board_gen.py --card CARD-TOP-0029 --out boards/revenue.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import common
import textmetrics
from rag_retriever import RagRetriever

VALID_LAYOUTS = {"one-axis-six-col", "list", "compare-table", "timeline", "mindmap"}
MAX_BULLETS = 6
BOARDS_DIR = common.ROOT / "boards"

# 段落标题关键词 → 抽取类别
POINT_HEADINGS = ("核心要点", "要点", "知识要点")
PITFALL_HEADINGS = ("易错点", "易错", "注意事项")
TIP_HEADINGS = ("板书生成建议", "板书建议", "讲解建议")
ASSET_HEADINGS = ("素材引用", "配图", "素材")

# 素材引用写法：
#   - 素材：raw/assets/a.png｜caption：流程图｜source：SRC-AST-0001
#   - ![图注](raw/assets/a.png)
_ASSET_MD_RE = re.compile(r"!\[(?P<caption>[^\]]*)\]\((?P<path>[^)]+)\)")
_ASSET_FIELD_RE = re.compile(r"(?P<path>raw/assets/[\w./-]+)")

# 可抽取为对比表的前缀主题（保守：仅税率 / 分档 / 限额类列举）
TABLE_PREFIXES = ("税率", "适用税率", "概率区间", "扣除限额", "限额", "档次")
EQ_RE = re.compile(r"[＝=]")
ARROW_RE = re.compile(r"→|->|➜|⇒")
CIRCLED_RE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]")
FLOW_PREFIXES = ("流程", "闭环", "步骤", "步法")
MAX_DIAGRAM_NODES = 6
LONG_BULLET = 40  # 超过该字数的要点按分号/逗号二次拆条，避免单板长句被压缩到不可读
AXIS_MIN_ITEMS = 3  # one-axis-six-col 横轴并列条目下限
AXIS_MAX_CHARS = 10  # 横轴并列条目字数上限（过宽横排会被右边界裁切）


# -- 卡片解析 ---------------------------------------------------------------


def _parse_asset_ref(line: str) -> Optional[Dict[str, str]]:
    """解析一条素材引用 bullet，返回 {asset_path, caption, source_id}；无法识别返回 None。"""
    m = _ASSET_MD_RE.search(line)
    if m:
        path = m.group("path").strip()
        caption = m.group("caption").strip()
    else:
        fm = _ASSET_FIELD_RE.search(line)
        if not fm:
            return None
        path = fm.group("path").strip()
        cap = re.search(r"caption：([^｜|]*)", line)
        caption = cap.group(1).strip() if cap else ""
    src = re.search(r"source：(SRC-[A-Z]+-\d+)", line)
    source_id = src.group(1).strip() if src else ""
    if not path:
        return None
    return {"asset_path": path, "caption": caption, "source_id": source_id}


def _split_sections(body: str) -> Dict[str, Any]:
    """按二级标题切分正文，返回 {points, pitfalls, tip, assets}；板书建议单独在 tip。"""
    sections: Dict[str, Any] = {"points": [], "pitfalls": [], "tip": [], "assets": []}
    current = ""
    for line in body.splitlines():
        heading = re.match(r"^##\s+(.*)$", line.strip())
        if heading:
            current = heading.group(1).strip()
            continue
        bullet = re.match(r"^-\s+(.*)$", line.strip())
        if bullet:
            if any(k in current for k in ASSET_HEADINGS):
                ref = _parse_asset_ref(bullet.group(1).strip())
                if ref:
                    sections["assets"].append(ref)
            elif any(k in current for k in POINT_HEADINGS):
                sections["points"].append(bullet.group(1).strip())
            elif any(k in current for k in PITFALL_HEADINGS):
                sections["pitfalls"].append(bullet.group(1).strip())
        elif line.strip() and any(k in current for k in TIP_HEADINGS):
            sections["tip"].append(line.strip())
    return sections


def _load_card(card_id: str) -> Optional[Dict[str, Any]]:
    manifest = common.load_json(common.CARD_MANIFEST)
    for c in manifest["cards"]:
        if c["card_id"] == card_id:
            path = common.ROOT / c["path"]
            meta, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
            return {"entry": c, "meta": meta, "body": body}
    return None


def _retrieve_cards(topic: str, top_k: int) -> List[Dict[str, Any]]:
    retriever = RagRetriever()
    hits = retriever.search(topic, top_k=top_k)
    cards: List[Dict[str, Any]] = []
    seen = set()
    for hit in hits:
        cid = hit.get("card_id")
        if cid and cid not in seen:
            seen.add(cid)
            loaded = _load_card(cid)
            if loaded:
                loaded["hit"] = hit
                cards.append(loaded)
    return cards


# -- 板书拼装 ---------------------------------------------------------------


def _chunks(items: List[str], size: int) -> List[List[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)] or []


def _budget_chunks(items: List[str], height_fn, title: str,
                   limit: int = MAX_BULLETS) -> List[List[str]]:
    """按**纵向预算**切页：既受条数上限约束，也受字宽折行后的高度约束。

    与 ``board_pptx`` 共用 ``textmetrics`` 的字宽与行高口径，避免生成器以为放得下、
    渲染器却判越界（1280×720 画布只有约 480px 正文高度，6 条长句就会溢出）。
    """
    if not items:
        return []
    budget = textmetrics.body_budget(title) - textmetrics.heading_height(title, 2)
    chunks: List[List[str]] = []
    cur: List[str] = []
    used = 0.0
    for item in items:
        h = height_fn(item)
        if cur and (used + h > budget or len(cur) >= limit):
            chunks.append(cur)
            cur, used = [], 0.0
        cur.append(item)
        used += h
    if cur:
        chunks.append(cur)
    return chunks


def _axis_collectable(texts: List[str]) -> bool:
    """是否适合 one-axis-six-col 横轴并列：3~6 条且每条为短环节（去标点后 ≤ 上限字数）。"""
    if not (AXIS_MIN_ITEMS <= len(texts) <= MAX_BULLETS):
        return False
    cleaned = [re.sub(r"[、，,；;：:。\s]+", "", t) for t in texts]
    return all(0 < len(c) <= AXIS_MAX_CHARS for c in cleaned)


def _diagram_layout(diagram: Dict[str, Any]) -> str:
    """流程链线性 → timeline；存在出度 ≥2 的枢纽节点 → mindmap 放射。"""
    out_degree: Dict[str, int] = {}
    for edge in diagram.get("edges", []):
        out_degree[edge["from"]] = out_degree.get(edge["from"], 0) + 1
    if any(v >= 2 for v in out_degree.values()):
        return "mindmap"
    return "timeline"


def _split_outside_parens(text: str, seps: str = "；;") -> List[str]:
    """按括号外的指定分隔符切分；括号内的分隔符不作为边界，避免拆断括号定义。"""
    parts: List[str] = []
    cur, depth = "", 0
    for ch in text:
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth -= 1
        if ch in seps and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


# 并列枚举拆条阈值：达到字数、且括号外顿号分出 ≥2 个带括号的并列项才拆。
PARALLEL_MIN = 60
PARALLEL_MAX_ITEM = 45
# 裸短词枚举（无括号、无分句）拆条阈值：目录/科目一类顿号短词列举
BARE_ENUM_MIN = 4
BARE_ENUM_MAX_ITEM = 14
# callout（易错点框）单条字数上限：框体窄，阈值比普通 bullet 更低
CALLOUT_MAX = 28


def _split_parallel_items(text: str) -> Optional[List[str]]:
    """「前缀：A（…）、B（…）、C（…）」枚举拆成引导条 + 各并列项；不满足则返回 None。

    保守条件：总长 ≥60、括号外顿号分出 ≥2 项、过半项带括号、每项 2~45 字；
    括号内顿号不拆，普通短词列举（无括号、无枚举前缀）不触发。
    """
    if len(text) < PARALLEL_MIN:
        return None
    m = re.match(r"^(.*?[：:])(.+)$", text)
    if not m:
        return None
    prefix = m.group(1).strip(" ，,；;：:")
    body = m.group(2).strip()
    items = [p.strip(" ，,、；;：:") for p in _split_outside_parens(body, "、") if p.strip()]
    if len(items) < 2:
        return None
    if sum(("（" in i or "(" in i) for i in items) < len(items) / 2:
        return None
    if any(not (2 <= len(i) <= PARALLEL_MAX_ITEM) for i in items):
        return None
    if prefix:
        items[0] = prefix + "：" + items[0]
    return items


def _split_bare_enum(text: str) -> Optional[List[str]]:
    """「引导：A、B、C…」或「引导，包括 A、B、C…」裸短词列举拆成引导条 + 各并列项。

    保守条件：顿号分出 ≥4 项、每项 2~12 字、项内无逗号/分句；括号内顿号不切。
    用于教材目录、考试科目一类纯短词枚举；带分句的描述句不触发。
    """
    if len(text) < 30:
        return None
    m = re.match(r"^(.*?[：:])(.+)$", text)
    lead = ""
    body = text
    if m:
        lead = m.group(1).strip(" ，,；;：:")
        body = m.group(2).strip()
    else:
        mi = re.match(r"^(.*?(?:包括|包含|下设|设))(.+)$", text)
        if mi:
            lead = mi.group(1).strip(" ，,；;：:")
            body = mi.group(2).strip()
    items = [p.strip(" ，,、；;：:") for p in _split_outside_parens(body, "、") if p.strip()]
    if len(items) < BARE_ENUM_MIN:
        return None
    if any(not (2 <= len(i) <= BARE_ENUM_MAX_ITEM) or re.search(r"[，,；;]", i) for i in items):
        return None
    if lead:
        items[0] = lead + "：" + items[0]
    return items


def _split_long_bullets(items: List[str], max_len: int = LONG_BULLET) -> List[str]:
    """超长要点多级拆条：先括号外分号分句，仍超长再按顿号并列枚举拆；括号内不切。

    逗号/词内顿号列举不拆；无枚举结构的连贯长句交渲染侧折行兜底；过短残片并入前一条。
    已抽取为表/公式/链的长句不经过这里。``max_len`` 控制触发拆分的单条字数阈值。

    注意：这里**不补回「标签：」前缀**（与 `_split_callout_items` 不同）。bullet 由渲染侧折行承载，
    补前缀只会把每行拉长、屏幕更挤（实测 clarity 略降），故保持原句片段。
    """
    out: List[str] = []
    for text in items:
        text = (text or "").strip()
        if not text:
            continue
        # 枚举结构（带括号并列项 / 裸短词列举）识别前置：满足结构即拆，不等超长门槛。
        parallel = _split_parallel_items(text) or _split_bare_enum(text)
        if parallel:
            out.extend(parallel)
            continue
        if len(text) <= max_len:
            out.append(text)
            continue
        parts = [p.strip(" ，,；;：:") for p in _split_outside_parens(text)]
        for sub in parts:
            parallel = _split_parallel_items(sub) or _split_bare_enum(sub)
            if parallel:
                out.extend(parallel)
                continue
            if len(sub) < 2 and out:
                out[-1] += "，" + sub
            elif sub:
                out.append(sub)
    return out


def _label_of(text: str) -> tuple:
    """拆出易错点的「标签：明细」结构；无冒号标签则返回 ("", 原文)。

    标签限定 2–16 字、不含句读，避免把「正确表述：……」这类半句误当标签。
    """
    m = re.match(r"^([^：:，,。；;]{2,16})[：:](.+)$", text or "")
    if not m:
        return "", (text or "").strip()
    return m.group(1).strip(), m.group(2).strip()


def _split_callout_items(items, max_len: int = CALLOUT_MAX) -> List[str]:
    """易错点框拆短：超框宽时按「标签：明细」拆句，**每条都带上标签**，不产生无主语残句。

    拆句顺序：分号 → 逗号；两块以上才拆，拆不开（无句读分界）保留整条交渲染折行。
    每条都补回标签前缀，避免「房产税征税范围易错：农村房屋不征」之后跟一条光秃秃的
    「仅城市、县城……纳入征税」——那会同时伤可读性与覆盖度评估。
    """
    out: List[str] = []
    for raw in items:
        text = (raw or "").strip(" ，,；;：:")
        if not text:
            continue
        if len(_norm(text)) <= max_len:
            out.append(text)
            continue
        label, detail = _label_of(text)
        pieces: List[str] = []
        for sep in ("；;", "，,"):
            parts = [p.strip(" ，,、；;：:") for p in _split_outside_parens(detail, sep)
                     if p.strip()]
            if len(parts) >= 2:
                pieces = parts
                break
        if len(pieces) < 2:
            out.append(text)
            continue
        for part in pieces:
            piece = f"{label}：{part}" if label else part
            if len(_norm(piece)) < 4 and out:
                out[-1] += "，" + part
            else:
                out.append(piece)
    return out


def _norm(text: str) -> str:
    """归一化要点文本用于去重：去空白与常见标点。"""
    return re.sub(r"[\s，。、；：,.!?！？;：（）()【】\[\]\"'’“”—\-]", "", text or "")
def _dedup(items: List[str], seen: set) -> List[str]:
    out: List[str] = []
    for it in items:
        key = _norm(it)
        if key and key not in seen:
            seen.add(key)
            out.append(it)
    return out


def _split_clauses(text: str) -> List[str]:
    return [c.strip() for c in re.split(r"[；;]", text) if c.strip()]


def _extract_table(point: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """把「主题：键1值1；键2值2；…」的分号列举保守抽成对比表。

    返回 (table, leftover)：不成表时 table 为 None、leftover 为原句；
    入表后无法辨识为档位/税率的分句拼回 leftover，交回 bullet 避免丢信息。
    """
    m = re.match(r"^([^：:]{2,12})[：:](.+)$", point)
    if not m:
        return None, point
    prefix, rest = m.group(1).strip(), m.group(2).strip()
    if not any(k in prefix for k in TABLE_PREFIXES):
        return None, point
    clauses = _split_clauses(rest)
    if len(clauses) < 2:
        return None, point
    rows: List[List[str]] = []
    skipped: List[str] = []
    for clause in clauses:
        km = re.match(r"^(\d+(?:\.\d+)?%|零税率|征收率)\s*(.*)$", clause)
        if km:
            key, val = km.group(1), km.group(2)
        else:
            parts = re.split(r"[，,：:]", clause, maxsplit=1)
            key, val = parts[0], parts[1] if len(parts) > 1 else ""
            if len(key) > 8:
                skipped.append(clause)  # 混合分句，保留回 bullet
                continue
        val = re.sub(r"^适用于?", "", val).strip()
        rows.append([key.strip(), (val or "—").strip()])
    if len(rows) < 2:
        return None, point
    col2 = "适用范围" if "税率" in prefix else "内容"
    table = {"type": "table", "columns": [prefix, col2], "rows": rows}
    return table, "；".join(skipped)


def _extract_formulas(point: str) -> List[Dict[str, Any]]:
    """从干净等式子句抽 formula；描述与等式混排的长句不强行转换，返回空列表。"""
    out: List[Dict[str, Any]] = []
    for clause in _split_clauses(point):
        if not EQ_RE.search(clause):
            continue
        if len(clause) > 40:  # 混排描述句，保守保留为 bullet
            continue
        lm = re.match(r"^([^：:]{2,16})[：:](.+)$", clause)
        if lm:
            label, expr = lm.group(1).strip(), lm.group(2).strip()
        else:
            label, expr = "", clause
        if EQ_RE.search(expr):
            expr = expr.rstrip("。；;，, ")
            out.append({"type": "formula", "label": label, "latex": expr})
    return out


def _clean_node(text: str) -> str:
    """清洗流程节点：去括号 → 取冒号后段 → 截逗号描述 → 去引导词前缀，截断到 8 字。"""
    node = re.sub(r"[（(].*?[）)]", "", text or "")
    if "：" in node or ":" in node:
        node = re.split(r"[:：]", node)[-1]
    node = re.split(r"[，,]", node)[0]
    node = re.sub(r"^(主线为|章节地图为|章节地图|流程为|风险管理流程闭环|预算主线为|主线|流程|闭环)\s*", "", node.strip())
    return node.strip(" ，,。.:：、；;（）()")[:8]


def _node_valid(label: str) -> bool:
    """流程节点应为短词：2~6 字，且不是带描述的长句或分支对照。"""
    if not (2 <= len(label) <= 6):
        return False
    if re.search(r"投资收益|损益|意见|错报|风险|内部|方法|标准|只有一条|或", label):
        return False
    return True


def _build_diagram(names: List[str]) -> Dict[str, Any]:
    nodes = [{"id": f"n{i + 1}", "label": name} for i, name in enumerate(names)]
    edges = [{"from": f"n{i + 1}", "to": f"n{i + 2}"} for i in range(len(names) - 1)]
    return {"type": "diagram", "nodes": nodes, "edges": edges}


def _extract_diagram(point: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """把流程链保守抽成 diagram 节点链；不满足返回 (None, 原句)，残句回退 bullet。

    三分支（按优先级）：箭头链 → 圈编号步骤 → 流程前缀顿号短步骤；
    并列词语、混排描述不抽，避免把普通要点错当成流程。
    """
    clauses = _split_clauses(point)
    flow_idx: Optional[int] = None
    names: List[str] = []

    def _valid(parts: List[str], min_nodes: int) -> Optional[List[str]]:
        cleaned = [_clean_node(p) for p in parts]
        cleaned = [p for p in cleaned if _node_valid(p)]
        return cleaned if min_nodes <= len(cleaned) <= MAX_DIAGRAM_NODES else None

    for i, clause in enumerate(clauses):
        if ARROW_RE.search(clause):
            names = _valid(ARROW_RE.split(clause), 3)
        elif CIRCLED_RE.search(clause):
            names = _valid(re.findall(r"[①-⑩]\s*([^①-⑩；;]+)", clause), 2)
        else:
            m = re.match(r"^([^：:]{2,12})[：:](.+)$", clause)
            if m and any(k in m.group(1) for k in FLOW_PREFIXES):
                clean = re.sub(r"[（(].*?[）)]", "", m.group(2))
                names = _valid(clean.split("、"), 3)
            else:
                names = []
        if names:
            flow_idx = i
            break

    if flow_idx is None:
        return None, point
    leftover = "；".join(c for j, c in enumerate(clauses) if j != flow_idx)
    return _build_diagram(names), leftover


def _extract_elements(
    points: List[str],
) -> Tuple[List[str], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """返回 (剩余 bullet, 表元素, 公式元素, 流程节点元素)；被完整抽取的分句不再进 bullet。"""
    remaining: List[str] = []
    tables: List[Dict[str, Any]] = []
    formulas: List[Dict[str, Any]] = []
    diagrams: List[Dict[str, Any]] = []
    for point in points:
        table, leftover = _extract_table(point)
        if table:
            tables.append(table)
            if leftover:
                remaining.append(leftover)
            continue
        diagram, dleft = _extract_diagram(point)
        if diagram:
            diagrams.append(diagram)
            if dleft:
                remaining.append(dleft)
            continue
        formulas_hit = _extract_formulas(point)
        # 仅当整句等式子句干净、无残留描述时才转为公式，否则保留 bullet 防丢信息。
        if formulas_hit and len(_split_clauses(point)) == len(formulas_hit):
            formulas.extend(formulas_hit)
            continue
        remaining.append(point)
    return remaining, tables, formulas, diagrams


def _build_slides(
    title: str,
    sections: Dict[str, List[str]],
    tables: Optional[List[Dict[str, Any]]] = None,
    formulas: Optional[List[Dict[str, Any]]] = None,
    diagrams: Optional[List[Dict[str, Any]]] = None,
    assets: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    slides: List[Dict[str, Any]] = []
    tip = " ".join(sections["tip"])
    tables = tables or []
    formulas = formulas or []
    diagrams = diagrams or []
    assets = assets or []

    point_chunks = _budget_chunks(sections["points"], textmetrics.bullet_height, title)
    for idx, chunk in enumerate(point_chunks, start=1):
        elements: List[Dict[str, Any]] = [{"type": "heading", "text": title, "level": 2}]
        for text in chunk:
            elements.append({"type": "bullet", "text": text, "level": 1, "highlight": False})
        layout = "one-axis-six-col" if _axis_collectable(chunk) else "list"
        slides.append(
            {
                "slide_id": f"SLD-{idx:03d}",
                "title": title if len(point_chunks) == 1 else f"{title}（{idx}/{len(point_chunks)}）",
                "layout": layout,
                "elements": elements,
                "speaker_notes": tip if idx == 1 else "",
                "pause_after": 2,
            }
        )

    # 对比表独立板（compare-table 布局）
    base = len(slides)
    for tidx, table in enumerate(tables, start=1):
        table_title = table["columns"][0] if table.get("columns") else "对比表"
        slides.append(
            {
                "slide_id": f"SLD-{base + tidx:03d}",
                "title": table_title,
                "layout": "compare-table",
                "elements": [
                    {"type": "heading", "text": table_title, "level": 2},
                    table,
                ],
                "speaker_notes": "",
                "pause_after": 2,
            }
        )

    # 公式独立板（list 布局，单板 ≤3 条）
    if formulas:
        base = len(slides)
        f_chunks = _chunks(formulas, 3)
        for fidx, fchunk in enumerate(f_chunks, start=1):
            f_elements: List[Dict[str, Any]] = [{"type": "heading", "text": "核心公式", "level": 2}]
            f_elements.extend(fchunk)
            f_title = "核心公式" if len(f_chunks) == 1 else f"核心公式（{fidx}/{len(f_chunks)}）"
            slides.append(
                {
                    "slide_id": f"SLD-{base + fidx:03d}",
                    "title": f_title,
                    "layout": "list",
                    "elements": f_elements,
                    "speaker_notes": "",
                    "pause_after": 2,
                }
            )

    # 流程节点独立板（拓扑分派 timeline 横向链 / mindmap 放射，单板 ≤1 条节点链）
    if diagrams:
        base = len(slides)
        for didx, diagram in enumerate(diagrams, start=1):
            d_layout = _diagram_layout(diagram)
            d_title = "流程主线" if len(diagrams) == 1 else f"流程主线（{didx}/{len(diagrams)}）"
            slides.append(
                {
                    "slide_id": f"SLD-{base + didx:03d}",
                    "title": d_title,
                    "layout": d_layout,
                    "elements": [
                        diagram,
                    ],
                    "speaker_notes": "",
                    "pause_after": 2,
                }
            )

    # 素材独立板（list 布局，单板 ≤3 张；图片由渲染层按 asset_path 实景加载）
    if assets:
        base = len(slides)
        a_chunks = _chunks(assets, 3)
        for aidx, achunk in enumerate(a_chunks, start=1):
            a_elements: List[Dict[str, Any]] = [{"type": "heading", "text": "配图素材", "level": 2}]
            for ref in achunk:
                el: Dict[str, Any] = {
                    "type": "asset",
                    "asset_path": ref["asset_path"],
                    "caption": ref.get("caption", ""),
                }
                if ref.get("source_id"):
                    el["source_id"] = ref["source_id"]
                a_elements.append(el)
            a_title = "配图素材" if len(a_chunks) == 1 else f"配图素材（{aidx}/{len(a_chunks)}）"
            slides.append(
                {
                    "slide_id": f"SLD-{base + aidx:03d}",
                    "title": a_title,
                    "layout": "list",
                    "elements": a_elements,
                    "speaker_notes": "",
                    "pause_after": 2,
                }
            )

    if sections["pitfalls"]:
        pit_chunks = _budget_chunks(sections["pitfalls"], textmetrics.callout_height, "易错点提示")
        base = len(slides)
        for pidx, chunk in enumerate(pit_chunks, start=1):
            pit_elements: List[Dict[str, Any]] = [{"type": "heading", "text": "易错点提示", "level": 2}]
            for text in chunk:
                pit_elements.append({"type": "callout", "text": text, "tone": "warn"})
            pit_title = "易错点提示" if len(pit_chunks) == 1 else f"易错点提示（{pidx}/{len(pit_chunks)}）"
            slides.append(
                {
                    "slide_id": f"SLD-{base + pidx:03d}",
                    "title": pit_title,
                    "layout": "list",
                    "elements": pit_elements,
                    "speaker_notes": "注意以下易错表述，避免与准则口径混淆。" if pidx == 1 else "",
                    "pause_after": 3,
                }
            )
    return slides, tip


def build_board(source_cards: List[Dict[str, Any]], topic: str, merge: bool = False) -> Dict[str, Any]:
    if not source_cards:
        raise SystemExit("未检索到可用卡片，按 AGENTS 4.3 返回「未覆盖」，不用常识补全。")

    primary = source_cards[0]
    meta_card = primary["meta"]
    title = meta_card.get("title") or topic

    # 默认只取主卡要点；--merge 时再并入其余 concept/topic 命中卡（题卡始终仅溯源）。
    pool = source_cards if merge else source_cards[:1]
    merged: Dict[str, Any] = {"points": [], "pitfalls": [], "tip": [], "assets": []}
    seen_points, seen_pitfalls, seen_assets = set(), set(), set()
    for card in pool:
        ctype = (card["meta"].get("type") or card["entry"].get("type") or "").lower()
        sec = _split_sections(card["body"])
        # 题卡为单题解析，夹带答案与 OCR 噪声，只保留溯源，不并入主题板书要点
        if ctype == "question":
            continue
        merged["points"] += _dedup(sec["points"], seen_points)
        merged["pitfalls"] += _dedup(sec["pitfalls"], seen_pitfalls)
        for ref in sec.get("assets", []):
            if ref["asset_path"] not in seen_assets:
                seen_assets.add(ref["asset_path"])
                merged["assets"].append(ref)
        if sec["tip"]:
            merged["tip"].append(" ".join(sec["tip"]))
    merged["tip"] = [" ".join(merged["tip"])]

    remaining, tables, formulas, diagrams = _extract_elements(merged["points"])
    merged["points"] = _split_long_bullets(remaining)
    # 易错点框体窄，按更低阈值拆条：分号分句 + 并列枚举拆，避免单框长句被压缩到不可读。
    merged["pitfalls"] = _split_callout_items(merged["pitfalls"])

    slides, _ = _build_slides(
        title, merged, tables=tables, formulas=formulas,
        diagrams=diagrams, assets=merged["assets"],
    )

    source_card_ids = [c["entry"]["card_id"] for c in source_cards]
    source_ids: List[str] = []
    for c in source_cards:
        for sid in c["entry"].get("source_ids", []):
            if sid not in source_ids:
                source_ids.append(sid)

    return {
        "meta": {
            "title": title,
            "source_card_ids": source_card_ids,
            "source_ids": source_ids,
            "created": common.today(),
            "version": "v0.1",
        },
        "theme": {"mode": "light", "font": "Microsoft YaHei", "palette": "default"},
        "slides": slides,
    }


# -- 契约自检 ---------------------------------------------------------------


# -- SlideMaster 契约常量 -----------------------------------------------------

ELEMENT_TYPES = {"heading", "bullet", "formula", "table", "diagram", "callout", "asset"}
CALLOUT_TONES = {"warn", "tip", "key"}
META_REQUIRED = ["title", "source_card_ids", "source_ids", "created", "version"]
SLIDE_REQUIRED = ["slide_id", "title", "layout", "elements"]
SLIDE_ID_RE = re.compile(r"^SLD-\d{3}$")
PLACEHOLDER_RE = re.compile(r"TODO|xxx|待补|待核验")
# 布局 → 必须出现的元素类型（模板 4.3：layout 与元素类型匹配）
LAYOUT_ELEMENT = {"compare-table": "table", "timeline": "diagram", "mindmap": "diagram"}
# 单板元素密度上限：要点 ≤6（硬约束），要点+提示 ≤8（过密告警）
MAX_SLIDE_ELEMENTS = 8
# 板内硬参数（百分比口径）；年限/比例噪声大，本阶段只比对税率类百分比
PARAM_PCT_RE = re.compile(r"\d+(?:\.\d+)?%")


def _load_registered_values() -> set:
    """从 entity-manifest 读取已登记参数取值集合（供一致性比对）；无清单返回空集。"""
    manifest = common.load_json(common.ENTITY_MANIFEST)
    values: set[str] = set()
    for ent in manifest.get("entities", []):
        if ent.get("status") == "needs_review":
            continue  # 待复核实体不参与一致性比对，避免误报
        for p in ent.get("params", []):
            val = str(p.get("value", "")).strip()
            if val:
                values.add(val)
    return values


def _collect_texts(board: Dict[str, Any]) -> List[str]:
    """汇总板内所有可见文本（标题/要点/提示/表格/公式/流程节点）。"""
    texts: List[str] = []
    for slide in board.get("slides") or []:
        for el in slide.get("elements") or []:
            if el.get("text"):
                texts.append(str(el["text"]))
            if el.get("label"):
                texts.append(str(el["label"]))
            for row in el.get("rows") or []:
                if isinstance(row, list):
                    texts.extend(str(c) for c in row)
                elif isinstance(row, dict):
                    texts.extend(str(v) for v in row.values())
            for node in el.get("nodes") or []:
                if isinstance(node, dict):
                    texts.append(str(node.get("label") or node.get("name") or ""))
    return texts


def _lint_board(board: Dict[str, Any], known_cards: set, known_sources: set,
                registered_values: Optional[set] = None) -> List[str]:
    """板书 JSON 对照 SlideMaster 契约校验，返回问题列表（[ERROR]/[WARN] 前缀）。"""
    issues: List[str] = []
    meta = board.get("meta") or {}

    # 1. meta 层：必填字段 + 溯源登记
    for field in META_REQUIRED:
        if not meta.get(field):
            issues.append(f"[ERROR] meta 缺少必填字段 `{field}`")
    for cid in meta.get("source_card_ids", []) or []:
        if cid not in known_cards:
            issues.append(f"[ERROR] 引用卡片 `{cid}` 未在卡片清单登记")
    for sid in meta.get("source_ids", []) or []:
        if sid not in known_sources:
            issues.append(f"[ERROR] 引用来源 `{sid}` 未在来源清单登记")

    # theme 可选；若给出 mode 须合法
    theme = board.get("theme") or {}
    if theme.get("mode") and theme["mode"] not in ("light", "dark"):
        issues.append(f"[ERROR] 非法 theme.mode `{theme['mode']}`，允许 light/dark")

    slides = board.get("slides")
    if not slides:
        issues.append("[ERROR] 板书缺少 slides")
        return issues

    for idx, slide in enumerate(slides, start=1):
        sid = slide.get("slide_id", f"#{idx}")
        for field in SLIDE_REQUIRED:
            if not slide.get(field):
                issues.append(f"[ERROR] {sid} 缺少字段 `{field}`")
        if not SLIDE_ID_RE.match(str(sid)):
            issues.append(f"[ERROR] {sid} 编号格式错误，应为 `SLD-001` 形式")
        elif sid != f"SLD-{idx:03d}":
            issues.append(f"[WARN] {sid} 编号未按顺序连续（期望 `SLD-{idx:03d}`）")

        layout = slide.get("layout")
        if layout and layout not in VALID_LAYOUTS:
            issues.append(f"[ERROR] {sid} 非法布局 `{layout}`，允许：{sorted(VALID_LAYOUTS)}")

        elements = slide.get("elements") or []
        if not isinstance(elements, list):
            issues.append(f"[ERROR] {sid} elements 不是数组")
            continue

        types = [e.get("type") for e in elements]
        # 布局 ↔ 元素类型匹配
        required_el = LAYOUT_ELEMENT.get(layout)
        if required_el and required_el not in types:
            issues.append(f"[ERROR] {sid} 布局 `{layout}` 缺少 `{required_el}` 元素")

        bullets = [e for e in elements if e.get("type") == "bullet"]
        callouts = [e for e in elements if e.get("type") == "callout"]
        if len(bullets) > MAX_BULLETS:
            issues.append(f"[ERROR] {sid} 单板要点 {len(bullets)} 个，超过上限 {MAX_BULLETS}")
        if len(bullets) + len(callouts) > MAX_SLIDE_ELEMENTS:
            issues.append(f"[WARN] {sid} 单板元素 {len(bullets) + len(callouts)} 个偏密（要点+提示 ≤{MAX_SLIDE_ELEMENTS}）")

        # one-axis 横轴条目应为短词，过长应降级 list
        if layout == "one-axis-six-col":
            for b in bullets:
                cleaned = re.sub(r"[、，,；;：:。\s]+", "", b.get("text", ""))
                if len(cleaned) > AXIS_MAX_CHARS:
                    issues.append(f"[WARN] {sid} 横轴条目过长（{len(cleaned)} 字），应拆条或降级 list：{cleaned[:18]}")

        for el in elements:
            etype = el.get("type")
            if etype not in ELEMENT_TYPES:
                issues.append(f"[ERROR] {sid} 未知元素类型 `{etype}`")
                continue
            text = (el.get("text") or "").strip()

            # 文本类元素非空 + 占位符
            if etype in ("heading", "bullet", "callout"):
                if not text:
                    issues.append(f"[ERROR] {sid} {etype} 元素文本为空")
                if PLACEHOLDER_RE.search(text):
                    issues.append(f"[WARN] {sid} {etype} 含占位/待核验残留：{text[:18]}")

            if etype == "heading" and "level" not in el:
                issues.append(f"[WARN] {sid} heading 缺 `level`")
            if etype == "bullet":
                if "level" not in el:
                    issues.append(f"[WARN] {sid} bullet 缺 `level`")
                if "highlight" not in el:
                    issues.append(f"[WARN] {sid} bullet 缺 `highlight`")
            if etype == "callout":
                tone = el.get("tone")
                if tone and tone not in CALLOUT_TONES:
                    issues.append(f"[ERROR] {sid} callout 非法 tone `{tone}`，允许 {sorted(CALLOUT_TONES)}")

            if etype == "table":
                if len(el.get("columns") or []) < 2:
                    issues.append(f"[ERROR] {sid} 对比表列数不足 2 列")
                if not el.get("rows"):
                    issues.append(f"[ERROR] {sid} 对比表无数据行")
            if etype == "formula" and not (el.get("latex") or el.get("label")):
                issues.append(f"[ERROR] {sid} 公式元素缺 latex/label")
            if etype == "diagram":
                nodes = el.get("nodes") or []
                if len(nodes) < 2:
                    issues.append(f"[ERROR] {sid} 流程图节点不足 2 个")
                node_ids = {n.get("id") for n in nodes}
                for edge in el.get("edges") or []:
                    if edge.get("from") not in node_ids or edge.get("to") not in node_ids:
                        issues.append(f"[ERROR] {sid} 流程图边引用了不存在的节点")
            if etype == "asset":
                rel = (el.get("asset_path") or "").strip()
                if not rel:
                    issues.append(f"[WARN] {sid} asset 元素缺 `asset_path`")
                elif ".." in Path(rel).parts:
                    issues.append(f"[ERROR] {sid} asset 路径越界（含 `..`）：{rel}")
                elif not rel.startswith(("raw/assets/", "assets/")):
                    issues.append(f"[WARN] {sid} asset 路径不在 raw/assets/ 之下：{rel}")
                else:
                    probe = f"raw/{rel}" if rel.startswith("assets/") else rel
                    if not (common.ROOT / probe).exists():
                        issues.append(f"[WARN] {sid} asset 素材文件不存在：{rel}")
                ref_src = (el.get("source_id") or "").strip()
                if ref_src and ref_src not in known_sources:
                    issues.append(f"[ERROR] {sid} asset 引用来源 `{ref_src}` 未在来源清单登记")

    # 硬参数 ↔ entities 一致性（#53）：仅比对税率/征收率语境下的百分比口径；
    # 概率区间、扣除限额、题目计算值等句子不纳入，避免裸数字噪声。
    # 未登记的税率参数标 WARN（待核验），不臆断为错误；语义键冲突 ERROR 待扩展。
    if registered_values is None:
        registered_values = _load_registered_values()
    if registered_values:
        tax_context = ("税率", "征收率", "零税率")
        board_pcts: set[str] = set()
        for text in _collect_texts(board):
            for sent in re.split(r"[。；;\n]", str(text)):
                if any(k in sent for k in tax_context):
                    board_pcts.update(PARAM_PCT_RE.findall(sent))
        for v in sorted(board_pcts):
            if v not in registered_values:
                issues.append(f"[WARN] 板内税率参数 `{v}` 未在 entities 登记表收录，待核验")

    return issues


# 兼容旧名：生成器主流程与下游按 lint_board 调用
lint_board = _lint_board


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "board"


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 板书 JSON 生成（环节④）")
    parser.add_argument("--topic", help="检索主题词")
    parser.add_argument("--card", action="append", help="指定卡片 card_id，可重复传入多张聚合")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--merge", action="store_true", help="并入其余 concept/topic 命中卡要点（默认仅主卡）")
    parser.add_argument("--out", help="输出 JSON 路径")
    args = parser.parse_args()

    if args.card:
        source_cards: List[Dict[str, Any]] = []
        for cid in args.card:
            loaded = _load_card(cid)
            if not loaded:
                raise SystemExit(f"未找到卡片 {cid}")
            source_cards.append(loaded)
        topic = source_cards[0]["meta"].get("title", args.card[0])
    elif args.topic:
        source_cards = _retrieve_cards(args.topic, args.top_k)
        topic = args.topic
    else:
        parser.error("需提供 --topic 或 --card")

    board = build_board(source_cards, topic, merge=args.merge)

    manifest = common.load_json(common.CARD_MANIFEST)
    known_cards = {c["card_id"] for c in manifest["cards"]}
    source_manifest = common.load_json(common.SOURCE_MANIFEST)
    known_sources = {s["source_id"] for s in source_manifest["sources"]}
    issues = lint_board(board, known_cards, known_sources)

    BOARDS_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else BOARDS_DIR / f"{_slug(topic)}.json"
    if not out.is_absolute():
        out = common.ROOT / out
    out.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"板书已生成：{common.rel_posix(out)}")
    print(f"  画板 {len(board['slides'])} 张 | 溯源卡片 {board['meta']['source_card_ids']}")
    if issues:
        print("契约问题：")
        for i in issues:
            print(f"  - {i}")
    else:
        print("契约自检通过：溯源可回链、布局合法、单板要点未超上限。")


if __name__ == "__main__":
    main()

"""画布文本度量：字宽估算、折行、截断、分页高度预算。

渲染层（`board_pptx.py`）与生成层（`board_gen.py`）共用本模块，保证
「生成时按预算切页」与「渲染时按同一预算排版」用的是同一套数字，
不会出现生成器以为放得下、渲染器却判越界的漂移。
"""

from typing import List

# -- 画布与字号（ppt-master ppt169 的 1280×720 坐标系）------------------------
CANVAS_W = 1280
CANVAS_H = 720
MARGIN_X = 80
TITLE_SIZE = 44
HEADING_SIZE = 32
BODY_SIZE = 24
SMALL_SIZE = 20
LINE_GAP = 1.55
BOTTOM_LIMIT = 694.0        # 正文可用底线
TITLE_TOP = 96.0            # 标题首行基线
TITLE_BLOCK_GAP = 60.0      # 标题区与正文的间距


def char_width(ch: str) -> float:
    """粗略字宽：CJK 记 1 个字号宽，ASCII 记 0.55 个（够排版判溢出）。"""
    return 1.0 if ord(ch) > 127 else 0.55


def measure(text: str, size: int) -> float:
    """文本估算宽度（px）。"""
    return sum(char_width(c) for c in text) * size


def fit_lines(text: str, size: int, max_w: float) -> List[str]:
    """按实际字宽贪心折行，保证每行不超出 max_w。"""
    text = " ".join(str(text).split())
    if not text:
        return []
    lines: List[str] = []
    buf, width = "", 0.0
    for ch in text:
        w = char_width(ch) * size
        if width + w > max_w and buf:
            lines.append(buf)
            buf, width = ch, w
        else:
            buf += ch
            width += w
    if buf:
        lines.append(buf)
    return lines


def truncate(text: str, size: int, max_w: float) -> str:
    """单行截断，超出部分用省略号。"""
    text = " ".join(str(text).split())
    if measure(text, size) <= max_w:
        return text
    out = ""
    for ch in text:
        if measure(out + ch + "…", size) > max_w:
            break
        out += ch
    return out + "…"


def body_width() -> float:
    """正文可用宽度。"""
    return CANVAS_W - 2 * MARGIN_X


def title_block_height(title: str) -> float:
    """标题区高度：标题最多折两行，加装饰条与间距。"""
    lines = min(2, len(fit_lines(title or "", TITLE_SIZE, body_width())))
    return TITLE_TOP + lines * TITLE_SIZE * 1.2 - TITLE_TOP + TITLE_BLOCK_GAP + 20


def body_budget(title: str) -> float:
    """单页正文可用的纵向预算（px）。"""
    lines = min(2, len(fit_lines(title or "", TITLE_SIZE, body_width())))
    top = TITLE_TOP + lines * TITLE_SIZE * 1.2 + TITLE_BLOCK_GAP
    return BOTTOM_LIMIT - top


def bullet_height(text: str, level: int = 1) -> float:
    """一条 bullet 渲染后的纵向占用（含折行）。"""
    indent = (max(1, level) - 1) * 36
    lines = fit_lines(f"• {text}", BODY_SIZE, body_width() - indent)
    return max(1, len(lines)) * BODY_SIZE * LINE_GAP


def heading_height(text: str, level: int = 2) -> float:
    size = HEADING_SIZE if level <= 2 else BODY_SIZE
    return max(1, len(fit_lines(text, size, body_width()))) * size * LINE_GAP + 6


def callout_height(text: str) -> float:
    lines = fit_lines(text, SMALL_SIZE, body_width() - 40)
    return max(58.0, SMALL_SIZE * LINE_GAP * len(lines) + 26) + 14

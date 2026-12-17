"""板书 JSON → 原生可编辑 PPTX（接 ppt-master 的 SlideMaster 产出线）。

BoardCraft 原本只有 Manim 视频一条出片线；本脚本把 ``templates/slide-master.md``
定义的板书 JSON 转成 ppt-master 能接收的 SVG 画板，再调用 ppt-master 的
``svg_to_pptx.py`` 导出**可编辑原生形状**的 PPTX。

链路（每一步都是 ppt-master 的既定契约，不做变通）：

1. ``project_manager.py init <name> --format ppt169`` 建项目骨架（1280×720 画布）；
2. 按板书 JSON 生成 ``svg_output/<NNN>.svg``，并写好 ``spec_lock.md``（画布 / 语言 / 主题 / 版式节奏）；
3. ``svg_quality_checker.py <proj> --canonical-authoring --stage final --json`` 出终检报告
   （pptm 的发布门禁，缺报告会拒绝导出）；
4. ``svg_to_pptx.py <proj> -o <pptx>`` 导出原生 PPTX。

板书 JSON 先过 ``board_gen.lint_board``：有 ERROR 不出片，避免把不合契约的内容印成 PPT。

用法：
    python scripts/board_pptx.py --board boards/<课件>/<板书>.json
    python scripts/board_pptx.py --all --out exports
    python scripts/board_pptx.py --board ... --check-only   # 只做 lint + SVG，不调 ppt-master

依赖：ppt-master 技能目录（默认 ``E:\\Workshop\\repos\\ppt-master\\skills\\ppt-master``，
可用 ``BOARDCRAFT_PPTMASTER_SKILL`` 覆盖）、python-pptx 等 ppt-master 自身依赖。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

import board_gen
import common
from textmetrics import (  # 画布常量与字宽算法统一由 textmetrics 提供，避免生成/渲染两套数字漂移
    BODY_SIZE,
    BOTTOM_LIMIT,
    CANVAS_H,
    CANVAS_W,
    HEADING_SIZE,
    LINE_GAP,
    MARGIN_X,
    SMALL_SIZE,
    TITLE_SIZE,
    # 下面两个别名模块内不用，是刻意 re-export：测试经 board_pptx._char_width /
    # board_pptx._measure 校验"生成侧与渲染侧用的是同一套字宽算法"，删掉会让该断言失去意义。
    char_width as _char_width,  # noqa: F401
    fit_lines as _fit_lines,
    measure as _measure,  # noqa: F401
    truncate as _truncate,
)

CALLOUT_PALETTE = {
    "warn": ("#FEF3C7", "#F59E0B", "#92400E"),
    "tip": ("#ECFDF5", "#10B981", "#065F46"),
    "key": ("#EFF6FF", "#3B82F6", "#1E3A8A"),
}
# 深色底：底色调成暗色系、字提亮，否则浅色块在深底上像贴了张便利贴
CALLOUT_PALETTE_DARK = {
    "warn": ("#3A2A08", "#F59E0B", "#FDE68A"),
    "tip": ("#062E23", "#10B981", "#A7F3D0"),
    "key": ("#0C1F3C", "#3B82F6", "#BFDBFE"),
}
THEME_LIGHT = {"bg": "#FFFFFF", "text": "#374151", "primary": "#1F2937", "accent": "#F59E0B",
               "callouts": CALLOUT_PALETTE}
THEME_DARK = {"bg": "#111827", "text": "#E5E7EB", "primary": "#F9FAFB", "accent": "#FBBF24",
              "callouts": CALLOUT_PALETTE_DARK}


class BoardPptxError(RuntimeError):
    """导出前置条件不满足（lint 不过 / ppt-master 缺失 / 转换失败）。"""


# --------------------------------------------------------------------------- #
# 路径与依赖
# --------------------------------------------------------------------------- #
def pptmaster_skill_dir() -> Path:
    """解析 ppt-master 技能目录；找不到返回不存在的路径由调用方报错。"""
    candidates: List[Path] = []
    env = os.getenv("BOARDCRAFT_PPTMASTER_SKILL", "").strip()
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(r"E:\Workshop\repos\ppt-master\skills\ppt-master"),
        Path("/mnt/e/Workshop/repos/ppt-master/skills/ppt-master"),
        common.ROOT.parent / "repos" / "ppt-master" / "skills" / "ppt-master",
    ]
    for cand in candidates:
        if (cand / "scripts" / "svg_to_pptx.py").is_file():
            return cand
    return candidates[0]


def resolve_skill_dir() -> Path:
    """对外暴露 ppt-master 目录解析（``bc deps`` 与导出共用同一份候选顺序，避免两处漂移）。"""
    return pptmaster_skill_dir()


def _require_pptm(skill_dir: Path) -> Path:
    """校验 ppt-master 目录可用，返回其 scripts 目录。"""
    scripts = skill_dir / "scripts"
    if not (scripts / "svg_to_pptx.py").is_file():
        raise BoardPptxError(
            f"未找到 ppt-master：{skill_dir}；请 clone ppt-master 或设置 BOARDCRAFT_PPTMASTER_SKILL"
        )
    return scripts


# --------------------------------------------------------------------------- #
# 板书 JSON → SVG
# --------------------------------------------------------------------------- #
def _theme(board: Dict[str, Any]) -> Dict[str, str]:
    theme = board.get("theme") or {}
    palette = dict(THEME_DARK if theme.get("mode") == "dark" else THEME_LIGHT)
    palette["font"] = str(theme.get("font") or "Microsoft YaHei")
    return palette


def _text(x: float, y: float, content: str, size: int, color: str, font: str,
          weight: Optional[str] = None, opacity: Optional[float] = None,
          anchor: Optional[str] = None) -> str:
    """单个 <text>；font-family 一律由根节点继承（ppt-master 的 compact authoring 要求）。"""
    attrs = [f'x="{x:.0f}"', f'y="{y:.0f}"',
             f'font-size="{size}"', f'fill="{color}"']
    if weight:
        attrs.append(f'font-weight="{weight}"')
    if opacity is not None:
        attrs.append(f'fill-opacity="{opacity}"')
    if anchor:
        attrs.append(f'text-anchor="{anchor}"')
    return f"  <text {' '.join(attrs)}>{escape(content)}</text>"


def _render_table(el: Dict[str, Any], y: float, palette: Dict[str, str],
                  max_y: float = BOTTOM_LIMIT) -> Tuple[List[str], float, int]:
    """表格：按可用宽度均分列宽并逐格截断；纵向超界时丢行，返回被丢行数。"""
    rows: List[List[str]] = []
    for row in el.get("rows") or []:
        if isinstance(row, dict):
            rows.append([str(v) for v in row.values()])
        elif isinstance(row, list):
            rows.append([str(c) for c in row])
    columns = [str(c) for c in el.get("columns") or []]
    if columns:
        rows.insert(0, columns)
    if not rows:
        return [], y, 0
    width = CANVAS_W - 2 * MARGIN_X
    col_count = max(1, max(len(r) for r in rows))
    col_w = width / col_count
    row_h = 44
    parts: List[str] = []
    dropped = 0
    for r_idx, row in enumerate(rows):
        if y + row_h > max_y:
            dropped = len(rows) - r_idx
            break
        is_head = bool(columns) and r_idx == 0
        fill = "#F3F4F6" if is_head else "#FFFFFF"
        parts.append(f'  <rect x="{MARGIN_X}" y="{y:.0f}" width="{width:.0f}" height="{row_h}" '
                     f'fill="{fill}" stroke="#D1D5DB"/>')
        for c_idx in range(col_count):
            cell = row[c_idx] if c_idx < len(row) else ""
            parts.append(_text(MARGIN_X + 10 + c_idx * col_w, y + row_h * 0.66,
                               _truncate(cell, SMALL_SIZE, col_w - 20), SMALL_SIZE,
                               palette["text"], palette["font"],
                               weight="bold" if is_head else None))
        y += row_h
    return parts, y + 10, dropped


def _render_diagram(el: Dict[str, Any], y: float, palette: Dict[str, str],
                    max_y: float = BOTTOM_LIMIT) -> Tuple[List[str], float, int]:
    """流程节点：每行 3 个方框、行内用箭头连接；纵向超界时丢节点并返回丢弃数。"""
    labels = [str(n.get("label") or n.get("name") or "") if isinstance(n, dict) else str(n)
              for n in el.get("nodes") or []]
    if not labels:
        return [], y, 0
    parts: List[str] = []
    box_w, box_h, gap = 260, 62, 60
    per_row = 3
    dropped = 0
    for idx, label in enumerate(labels):
        row, col = divmod(idx, per_row)
        top = y + row * (box_h + 42)
        if top + box_h > max_y:
            dropped = len(labels) - idx
            break
        x = MARGIN_X + col * (box_w + gap)
        parts.append(f'  <rect x="{x}" y="{top:.0f}" width="{box_w}" height="{box_h}" rx="8" '
                     f'fill="#FFFFFF" stroke="{palette["accent"]}" stroke-width="2"/>')
        parts.append(_text(x + box_w / 2, top + box_h / 2 + 7,
                           _truncate(label, SMALL_SIZE, box_w - 24), SMALL_SIZE,
                           palette["text"], palette["font"], weight="bold", anchor="middle"))
        if col < per_row - 1 and idx + 1 < len(labels):
            parts.append(_text(x + box_w + gap / 2, top + box_h / 2 + 7, "→", SMALL_SIZE,
                               palette["accent"], palette["font"], anchor="middle"))
    rows = (min(len(labels), idx + 1) - 1) // per_row + 1
    return parts, y + rows * (box_h + 42) + 6, dropped


def _strip_counter(text: str) -> str:
    """剥离标题末尾的写死分页计数 （n/N），用于判断页头与正文 heading 是否同主题。"""
    import re as _re
    return _re.sub(r"[（(]\s*\d+\s*/\s*\d+[）)]", "", text or "").strip()


def _same_topic(a: str, b: str) -> bool:
    """归一化后判断两条标题是否同一小节（去掉分页计数与空白的比较）。"""
    return _strip_counter(a).replace(" ", "") == _strip_counter(b).replace(" ", "")


def slide_to_svg(slide: Dict[str, Any], palette: Dict[str, str]) -> str:
    """单张板书 → 一页 1280×720 SVG（只用 text / rect，符合 ppt-master 的安全 SVG 子集）。

    排版规则：按实际字宽折行、单行超宽截断、纵向超出 ``BOTTOM_LIMIT`` 时截断并留一行提示，
    保证文本包围盒不越出画布（ppt-master 终检会对越界内容报 blocking）。
    """
    font = palette["font"]
    body_w = CANVAS_W - 2 * MARGIN_X
    raw_title = slide.get("title") or ""
    title_lines = _fit_lines(raw_title, TITLE_SIZE, body_w)[:2]
    parts: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS_W}" height="{CANVAS_H}" '
        f'viewBox="0 0 {CANVAS_W} {CANVAS_H}" font-family="{escape(font)}" '
        f'data-pptx-page-role="content">',
        f'  <rect x="0" y="0" width="{CANVAS_W}" height="{CANVAS_H}" fill="{palette["bg"]}"/>',
    ]
    ty = 96.0
    for line in title_lines:
        parts.append(_text(MARGIN_X, ty, line, TITLE_SIZE, palette["primary"], font, weight="bold"))
        ty += TITLE_SIZE * 1.2
    parts.append(f'  <rect x="{MARGIN_X}" y="{ty - 20:.0f}" width="120" height="6" '
                 f'fill="{palette["accent"]}"/>')
    y = ty + 60
    dropped = 0

    for el in slide.get("elements") or []:
        if y >= BOTTOM_LIMIT - SMALL_SIZE:
            dropped += 1
            continue
        kind = el.get("type")
        if kind == "heading":
            # 正文 heading 与页头标题同主题时跳过，否则 PPT / 视频里会上下重复一遍标题
            if _same_topic(el.get("text") or "", raw_title):
                continue
            size = HEADING_SIZE if int(el.get("level") or 2) <= 2 else BODY_SIZE
            for line in _fit_lines(el.get("text") or "", size, body_w):
                if y + size > BOTTOM_LIMIT:
                    dropped += 1
                    break
                parts.append(_text(MARGIN_X, y, line, size, palette["primary"], font, weight="bold"))
                y += size * LINE_GAP
            y += 6
        elif kind == "bullet":
            level = max(1, int(el.get("level") or 1))
            indent = MARGIN_X + (level - 1) * 36
            color = palette["accent"] if el.get("highlight") else palette["text"]
            lines = _fit_lines(f"• {el.get('text') or ''}", BODY_SIZE, body_w - (indent - MARGIN_X))
            for line in lines:
                if y + BODY_SIZE > BOTTOM_LIMIT:
                    dropped += 1
                    break
                parts.append(_text(indent, y, line, BODY_SIZE, color, font,
                                   weight="bold" if el.get("highlight") else None))
                y += BODY_SIZE * LINE_GAP
        elif kind == "callout":
            callouts = palette.get("callouts") or CALLOUT_PALETTE
            bg, border, ink = callouts.get(str(el.get("tone") or "tip"), callouts["tip"])
            lines = _fit_lines(el.get("text") or "", SMALL_SIZE, body_w - 40)
            height = max(58, SMALL_SIZE * LINE_GAP * len(lines) + 26)
            if y - 26 + height > BOTTOM_LIMIT:
                dropped += 1
                continue
            parts.append(f'  <rect x="{MARGIN_X}" y="{y - 26:.0f}" width="{body_w:.0f}" height="{height:.0f}" '
                         f'rx="6" fill="{bg}" stroke="{border}" stroke-width="2"/>')
            for line in lines:
                parts.append(_text(MARGIN_X + 16, y, line, SMALL_SIZE, ink, font))
                y += SMALL_SIZE * LINE_GAP
            y += 14
        elif kind == "table":
            rendered, y, lost = _render_table(el, y - 26, palette)
            parts.extend(rendered)
            dropped += lost
        elif kind == "diagram":
            rendered, y, lost = _render_diagram(el, y - 10, palette)
            parts.extend(rendered)
            dropped += lost
        elif kind == "formula":
            label = _truncate(el.get("label") or "", SMALL_SIZE, body_w)
            if label:
                parts.append(_text(MARGIN_X, y, label, SMALL_SIZE, palette["accent"], font))
                y += SMALL_SIZE * LINE_GAP
            for line in str(el.get("latex") or "").splitlines()[:3]:
                if y + BODY_SIZE > BOTTOM_LIMIT:
                    dropped += 1
                    break
                parts.append(_text(MARGIN_X + 12, y, _truncate(line, BODY_SIZE, body_w - 12),
                                   BODY_SIZE, palette["primary"], "Consolas"))
                y += BODY_SIZE * LINE_GAP
        elif kind == "asset":
            text = f"[素材] {el.get('caption') or el.get('asset_path') or ''}"
            parts.append(_text(MARGIN_X, y, _truncate(text, SMALL_SIZE, body_w), SMALL_SIZE,
                               palette["text"], font, opacity=0.7))
            y += SMALL_SIZE * LINE_GAP
        else:  # 未知类型不该出现在通过 lint 的板书里，兜底按正文渲染
            for line in _fit_lines(el.get("text") or "", BODY_SIZE, body_w):
                if y + BODY_SIZE > BOTTOM_LIMIT:
                    dropped += 1
                    break
                parts.append(_text(MARGIN_X, y, line, BODY_SIZE, palette["text"], font))
                y += BODY_SIZE * LINE_GAP

    if dropped:
        parts.append(_text(MARGIN_X, min(BOTTOM_LIMIT + 8, CANVAS_H - 12),
                           f"（本页有 {dropped} 处内容超出画布，已截断）", SMALL_SIZE,
                           palette["text"], font, opacity=0.6))
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def build_svgs(board: Dict[str, Any]) -> Dict[str, str]:
    """板书 JSON → {文件名: SVG 文本}，文件名按 ppt-master 习惯用 001.svg / 002.svg。"""
    palette = _theme(board)
    svgs: Dict[str, str] = {}
    for idx, slide in enumerate(board.get("slides") or [], start=1):
        svgs[f"{idx:03d}.svg"] = slide_to_svg(slide, palette)
    return svgs


def build_spec_lock(board: Dict[str, Any]) -> str:
    """按 ppt-master 的 spec-lock/v1 生成执行锁（画布 / 语言 / 主题 / 页节奏）。"""
    palette = _theme(board)
    slides = board.get("slides") or []
    meta = board.get("meta") or {}
    rhythm = "\n".join(f"- P{idx:02d}: {'dense' if len(s.get('elements') or []) > 4 else 'anchor'}"
                       for idx, s in enumerate(slides, start=1))
    return "\n".join([
        "<!-- ppt-master-schema: spec-lock/v1 -->",
        "# Execution Lock",
        "",
        "## canvas",
        f"- viewBox: 0 0 {CANVAS_W} {CANVAS_H}",
        "- format: PPT 16:9",
        "",
        "## communication",
        "- primary_language: zh-Hans",
        "- audience: 注册会计师考生",
        f"- objective: {str(meta.get('title') or '课件')[:40]}",
        "- core_message: 按板书主干讲授本讲要点",
        "- consumption_mode: presentation",
        "",
        "## mode",
        "- mode: custom",
        "- mode_behavior: 讲义页，标题在上、要点在下，单页一个知识点",
        "",
        "## visual_style",
        "- visual_style: custom",
        "- visual_style_behavior: 由 BoardCraft 板书主题生成，浅底深字加单一强调色",
        "",
        "## colors",
        f"- bg: {palette['bg']}",
        f"- primary: {palette['primary']}",
        f"- accent: {palette['accent']}",
        f"- text: {palette['text']}",
        "- secondary_text: #6B7280",
        "- divider: #E5E7EB",
        "",
        "## typography",
        f"- font_family: {palette['font']}",
        f"- title_family: {palette['font']}",
        f"- body_family: {palette['font']}",
        f"- body: {BODY_SIZE}",
        f"- title: {TITLE_SIZE}",
        f"- heading: {HEADING_SIZE}",
        f"- caption: {SMALL_SIZE}",
        "",
        "## icons",
        "- library: none",
        "- inventory: none",
        "",
        "## page_rhythm",
        rhythm or "- P01: anchor",
        "",
        "## pptx_structure",
        "- mode: flat",
        "",
        "## forbidden",
        "- `mask`, `<style>`, `class`, external CSS, `<foreignObject>`, `textPath`, `@font-face`, "
        "`<animate*>`, `<set>`, `<script>` / event attributes, `<iframe>`",
        "- HTML named entities in text; write typography as raw Unicode and escape XML reserved characters",
        "",
    ])


# --------------------------------------------------------------------------- #
# 导出主流程
# --------------------------------------------------------------------------- #
def _run(cmd: List[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    result = subprocess.run([sys.executable, *cmd], cwd=str(cwd) if cwd else None,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stdout or "") + (result.stderr or "")
        raise BoardPptxError(f"{cmd[-1]} 失败：{detail.strip()[-600:]}")
    return result


def lint_or_raise(board: Dict[str, Any]) -> List[str]:
    """复用的板 Lint：有 ERROR 直接拒绝出片，WARN 原样返回。"""
    cards = {s.get("card_id") for s in common.load_json(common.CARD_MANIFEST).get("cards", [])}
    sources = {s.get("source_id") for s in common.load_json(common.SOURCE_MANIFEST).get("sources", [])}
    issues = board_gen.lint_board(board, cards, sources)
    errors = [i for i in issues if i.startswith("[ERROR]")]
    if errors:
        raise BoardPptxError("板书未过 Lint：" + "；".join(errors[:3]))
    return issues


def export_board_pptx(
    board_path: Path,
    out_dir: Optional[Path] = None,
    check_only: bool = False,
    skill_dir: Optional[Path] = None,
    keep_work: bool = False,
    audit: bool = True,
) -> Dict[str, Any]:
    """导出单份板书 PPTX，返回 {pptx, slides, work_dir, warnings}。

    ``audit=True``（默认）先跑版面体检：有溢出页直接抛错，不交 ppt-master 白跑一趟。
    """
    board = json.loads(board_path.read_text(encoding="utf-8"))
    warnings = lint_or_raise(board)
    if audit:
        import board_audit  # 延迟导入：board_audit 反向依赖本模块的渲染实现，顶层导入会成环
        overflow = board_audit.scan_board(board)
        if overflow:
            detail = "；".join(f"{h['slide_id']} {h['note']}" for h in overflow[:3])
            raise BoardPptxError(
                f"{board_path.name} 版面溢出 {len(overflow)} 页（{detail}），"
                f"先跑 `bc audit --split --board {board_path}` 或重跑 `bc board` 后再导出"
            )
    svgs = build_svgs(board)
    if not svgs:
        raise BoardPptxError(f"{board_path.name} 没有 slides，无法导出")

    work_root = Path(tempfile.mkdtemp(prefix="board_pptx_"))
    try:
        if check_only:
            for name, svg in svgs.items():
                (work_root / name).write_text(svg, encoding="utf-8")
            return {"pptx": None, "slides": len(svgs), "work_dir": work_root, "warnings": warnings}

        scripts = _require_pptm(skill_dir or pptmaster_skill_dir())
        _run([str(scripts / "project_manager.py"), "init", "boardcraft", "--format", "ppt169"],
             cwd=work_root)
        projects = sorted((work_root / "projects").glob("*"))
        if not projects:
            raise BoardPptxError("ppt-master 未生成项目目录")
        project = projects[-1]
        for name, svg in svgs.items():
            (project / "svg_output" / name).write_text(svg, encoding="utf-8")
        (project / "spec_lock.md").write_text(build_spec_lock(board), encoding="utf-8")

        _run([str(scripts / "svg_quality_checker.py"), str(project),
              "--canonical-authoring", "--stage", "final", "--json"])
        target_dir = out_dir or (common.ROOT / "exports")
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{_stem(board, board_path)}.pptx"
        _run([str(scripts / "svg_to_pptx.py"), str(project), "-o", str(target)])
        if not target.is_file():
            raise BoardPptxError("ppt-master 未产出 pptx 文件")
        report = _write_report(target, board, board_path, len(svgs), warnings)
        return {"pptx": target, "slides": len(svgs), "work_dir": project,
                "warnings": warnings, "report": report}
    finally:
        if not keep_work and not check_only:
            shutil.rmtree(work_root, ignore_errors=True)


def _sha256(path: Path) -> str:
    """流式计算文件 SHA-256（大 PPTX 也不整块读进内存）。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_report(target: Path, board: Dict[str, Any], board_path: Path,
                  slides: int, warnings: List[str]) -> Path:
    """在 pptx 旁边写导出登记（可溯源：板书路径 / 页数 / 画布 / 双端哈希 / Lint 告警）。

    双端哈希让 ``board_audit --registry`` 能分辨“产物被改动”与“板书改过导致产物过期”：
    ``pptx_sha256`` 对不上说明产物被替换或篡改；``board_sha256`` 对不上说明板书已改，需重导。
    """
    from datetime import date

    report = {
        "schema": "boardcraft-pptx-export/v1",
        "board": common.rel_posix(board_path),
        "board_sha256": _sha256(board_path),
        "pptx": target.name,
        "pptx_sha256": _sha256(target),
        "pptx_bytes": target.stat().st_size,
        "canvas": {"width": CANVAS_W, "height": CANVAS_H},
        "slides": slides,
        "warnings": warnings,
        "generated": date.today().isoformat(),
    }
    report_path = target.with_suffix(".pptx.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report_path


def _stem(board: Dict[str, Any], board_path: Path) -> str:
    """产物文件名：优先板书标题，去掉路径非法字符。"""
    title = str((board.get("meta") or {}).get("title") or board_path.stem)
    safe = "".join(ch for ch in title if ch not in '\\/:*?"<>|').strip()
    return (safe or board_path.stem)[:60]


def main() -> None:
    parser = argparse.ArgumentParser(description="板书 JSON → 原生可编辑 PPTX（经 ppt-master）")
    parser.add_argument("--board", help="单份板书 JSON 路径")
    parser.add_argument("--all", action="store_true", help="批量导出 boards/ 下全部板书 JSON")
    parser.add_argument("--out", help="输出目录，默认 exports/")
    parser.add_argument("--check-only", action="store_true", help="只做 Lint + SVG 生成，不调 ppt-master")
    parser.add_argument("--keep-work", action="store_true", help="保留 ppt-master 临时工程目录")
    parser.add_argument("--no-audit", action="store_true", help="跳过版面体检（仅用于排查对比，不作常规放行）")
    args = parser.parse_args()

    if not args.board and not args.all:
        parser.error("需要 --board <路径> 或 --all")

    targets: List[Path] = []
    if args.board:
        targets.append(Path(args.board))
    if args.all:
        targets.extend(sorted((common.ROOT / "boards").rglob("*.json")))

    out_dir = Path(args.out) if args.out else None
    ok = failed = 0
    for path in targets:
        try:
            result = export_board_pptx(path, out_dir=out_dir, check_only=args.check_only,
                                       keep_work=args.keep_work, audit=not args.no_audit)
        except (BoardPptxError, json.JSONDecodeError, OSError) as exc:
            failed += 1
            print(f"[FAIL] {path.name}：{exc}")
            continue
        ok += 1
        target = result["pptx"] or f"(check-only) {result['work_dir']}"
        print(f"[OK] {path.name} → {target}（{result['slides']} 页，WARN {len(result['warnings'])}）")
    print(f"导出完成：成功 {ok} / 失败 {failed}（check_only={args.check_only}）")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

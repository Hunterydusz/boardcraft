"""环节下游：板书 JSON → Manim 渲染骨架。

职责：
- 读取板书 JSON，校验元素类型可渲染性，生成自包含 Manim 场景脚本 ``manim/<slug>.py``；
- 元素映射：heading / bullet / callout 实景渲染；formula / table / diagram / asset 给占位块；
- 环境检测：未安装 ``manim`` 时降级为「生成骨架脚本 + 给出渲染命令」，不硬依赖；
  安装 manim 后可直接 ``manim render manim/<slug>.py <SceneClass>`` 出片。

用法：
    python scripts/manim_render.py --board boards/revenue.json
    python scripts/manim_render.py --board boards/revenue.json --render   # 需已装 manim
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import common

MANIM_DIR = common.ROOT / "manim"
FONT = "Microsoft YaHei"

RENDERABLE = {"heading", "bullet", "callout", "table", "formula", "diagram", "asset"}
PLACEHOLDER = {
    "formula": "〔公式块〕",
    "table": "〔对比表〕",
    "diagram": "〔流程图 / 思维导图〕",
    "asset": "〔素材〕",
}


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "board"


def audit_board(board: Dict[str, Any]) -> Dict[str, List[str]]:
    """返回 {renderable: [...], placeholder: [...], unknown: [...]} 元素归类。"""
    renderable, placeholder, unknown = [], [], []
    for slide in board.get("slides", []):
        for el in slide.get("elements", []):
            etype = el.get("type", "")
            if etype in RENDERABLE:
                renderable.append(f"{slide.get('slide_id')}:{etype}")
            elif etype in PLACEHOLDER:
                placeholder.append(f"{slide.get('slide_id')}:{etype}")
            else:
                unknown.append(f"{slide.get('slide_id')}:{etype}")
    return {"renderable": renderable, "placeholder": placeholder, "unknown": unknown}


def manim_available() -> bool:
    """检测真 manim 库；本地 ``manim/`` 产物目录不算（无 __version__）。"""
    try:
        import manim  # type: ignore
        return getattr(manim, "__version__", None) is not None
    except ImportError:
        return False


SCENE_TEMPLATE = '''"""由 manim_render.py 生成的板书场景骨架（Manim Community Edition）。

安装 manim 后渲染：
    manim render manim/@@SCRIPT_NAME@@ @@SCENE_CLASS@@ -ql
"""
import json
from pathlib import Path
from manim import *

BOARD_DATA = json.loads("""@@BOARD_DATA@@""")
THEME_CONFIG = BOARD_DATA.get("theme") or {}
FONT = THEME_CONFIG.get("font") or "@@FONT@@"
PLACEHOLDER_MAP = @@PLACEHOLDER_MAP@@
ASSET_ROOT = Path(__file__).resolve().parent.parent / "raw" / "assets"

WRAP_WIDTH = 20
PALETTES = {
    "default": {
        "light": {
            "background": "#F3F6FB",
            "surface": "#FFFFFF",
            "text": "#172033",
            "muted": "#64748B",
            "accent": "#2563EB",
            "accent_soft": "#DBEAFE",
            "highlight": "#B45309",
            "border": "#D8E1ED",
            "warn": "#C2410C",
            "tip": "#15803D",
            "key": "#1D4ED8",
        },
        "dark": {
            "background": "#111827",
            "surface": "#1F2937",
            "text": "#F1F5F9",
            "muted": "#94A3B8",
            "accent": "#38BDF8",
            "accent_soft": "#12364A",
            "highlight": "#FBBF24",
            "border": "#334155",
            "warn": "#FB923C",
            "tip": "#4ADE80",
            "key": "#60A5FA",
        },
    },
}

MODE = THEME_CONFIG.get("mode", "light")
PALETTE = THEME_CONFIG.get("palette", "default")
if MODE not in ("light", "dark"):
    raise ValueError(f"Unsupported theme mode: {MODE}")
if PALETTE not in PALETTES:
    raise ValueError(f"Unsupported theme palette: {PALETTE}")
COLORS = {name: ManimColor(value) for name, value in PALETTES[PALETTE][MODE].items()}
TONE_COLORS = {tone: COLORS[tone] for tone in ("warn", "tip", "key")}
TONE_LABELS = {"warn": "易错", "tip": "提示", "key": "重点"}


def _wrap(text, width=WRAP_WIDTH):
    """按字符数简单折行（中文按 1 计），返回含换行符的多行文本。"""
    text = (text or "").strip()
    if len(text) <= width:
        return text
    lines, cur = [], ""
    for ch in text:
        cur += ch
        if len(cur) >= width:
            lines.append(cur)
            cur = ""
    if cur:
        lines.append(cur)
    return chr(10).join(lines)


def _strip_counter(text):
    """剥离标题末尾的写死分页计数 （n/N） 或 (n/N)。"""
    import re as _re
    return _re.sub(r'[（(]\\s*\\d+\\s*/\\s*\\d+[）)]', '', text or '').strip()


def _same_topic(a, b):
    """归一化后判断两条标题是否同一小节（用于去除页眉与正文 heading 的重复）。"""
    return _strip_counter(a).replace(' ', '') == _strip_counter(b).replace(' ', '')


class @@SCENE_CLASS@@(Scene):
    def construct(self):
        self.camera.background_color = COLORS["background"]
        slides = BOARD_DATA["slides"]
        total = len(slides)
        # 音频时间轴：按配音时长（含段后停顿）累计；入场动画吃掉的时间从等待里扣掉，
        # 否则每页多出 1~2s 动画，整片会比配音越拖越长、字幕逐渐超前。
        timeline, cursor = [], 0.0
        for slide in slides:
            voice = (slide.get("voice_duration_ms") or 0) / 1000
            pause = slide.get("pause_after") or 0
            # 配音时间轴把段后停顿也算进去（tts_voice 已把静音拼进音轨），
            # 这里必须同样计入，否则视频比音轨短，越到后面字幕越超前。
            cursor += (voice + pause) if voice else (pause or 1)
            timeline.append(cursor)
        for idx, slide in enumerate(slides, start=1):
            self._render_slide(slide, idx, total)
            target = timeline[idx - 1]
            now = getattr(self.renderer, "time", None)
            need = target - now if now is not None else (target - timeline[idx - 2] if idx > 1 else target)
            self.wait(max(0.2, need))
            self.clear()

    def _render_slide(self, slide, idx=1, total=1):
        layout = slide.get("layout", "list")
        clean = _strip_counter(slide.get("title", ""))
        base_size = 36 if len(clean) <= 22 else (30 if len(clean) <= 30 else 26)
        title = Text(_wrap(clean, 26), font=FONT, font_size=base_size,
                     weight=BOLD, color=COLORS["text"])
        _max_title_w = config.frame_width - 3.2   # 右侧给页码留位，长标题整体缩放而不是越界
        if title.width > _max_title_w:
            title.scale_to_fit_width(_max_title_w)
        title.to_edge(UP, buff=0.42).to_edge(LEFT, buff=0.72)
        counter = Text(f"{idx:02d} / {total:02d}", font=FONT, font_size=16,
                       color=COLORS["muted"])
        counter.to_edge(UP, buff=0.52).to_edge(RIGHT, buff=0.72)
        divider = Line(LEFT, RIGHT, stroke_width=2, color=COLORS["border"])
        divider.set_width(config.frame_width - 1.44)
        divider.next_to(title, DOWN, buff=0.24).set_x(0)
        self.play(Write(title), FadeIn(counter), Create(divider))

        if layout == "mindmap":
            body = self._mindmap(slide.get("elements", []))
        else:
            elements = slide.get("elements", [])
            # 正文 heading 若与页眉标题同主题则跳过，避免标题重复叠字。
            heads = [e for e in elements
                     if e.get("type") == "heading" and not _same_topic(e.get("text", ""), clean)]
            rest = [e for e in elements if e.get("type") != "heading"]
            body = VGroup()
            for el in heads:
                body.add(self._element(el, layout))
            content = VGroup(*[self._element(el, layout) for el in rest])
            if layout in ("timeline", "one-axis-six-col"):
                content.arrange(RIGHT, aligned_edge=UP, buff=0.4)
            else:
                content.arrange(DOWN, aligned_edge=LEFT, buff=0.25)
            body.add(content)
            body.arrange(DOWN, aligned_edge=LEFT, buff=0.3)
        # Leave room for the card border and burned-in subtitles.
        max_w = config.frame_width - 2.0
        floor = -config.frame_height / 2 + 1.3
        avail_h = max(1.0, divider.get_bottom()[1] - floor - 0.9)
        if body.width > max_w:
            body.scale_to_fit_width(max_w)
        if body.height > avail_h - 0.45:
            body.scale_to_fit_height(avail_h - 0.45)
        body.next_to(divider, DOWN, buff=0.36)
        if body.get_bottom()[1] < floor:
            body.scale_to_fit_height(avail_h - 0.45)
            body.next_to(divider, DOWN, buff=0.36)
        panel = RoundedRectangle(
            corner_radius=0.18,
            width=body.width + 0.48,
            height=body.height + 0.42,
            stroke_color=COLORS["border"],
            stroke_width=1.2,
            fill_color=COLORS["surface"],
            fill_opacity=1,
        ).move_to(body)
        panel.set_z_index(-1)
        body.set_z_index(1)
        self.play(FadeIn(panel), FadeIn(body, lag_ratio=0.12))

    @staticmethod
    def _axis_chip(text):
        label = Text(_wrap(text, 8), font=FONT, font_size=18,
                     weight=BOLD, color=COLORS["text"])
        box = RoundedRectangle(corner_radius=0.16, width=1.7, height=1.0,
                               stroke_color=COLORS["accent"], fill_color=COLORS["accent_soft"],
                               fill_opacity=1)
        box.surround(label, buff=0.2)
        return VGroup(box, label)

    @staticmethod
    def _element(el, layout="list"):
        etype = el.get("type", "")
        text = el.get("text", "")
        if etype == "heading":
            return Text(_wrap(text, 28), font=FONT, font_size=27,
                        weight=BOLD, color=COLORS["accent"])
        if etype == "bullet":
            if layout == "one-axis-six-col":
                return @@SCENE_CLASS@@._axis_chip(text)
            hl = el.get("highlight")
            marker = Dot(radius=0.055, color=COLORS["highlight"] if hl else COLORS["accent"])
            label = Text(_wrap(text, 32), font=FONT, font_size=24,
                         color=COLORS["highlight"] if hl else COLORS["text"])
            row = VGroup(marker, label).arrange(RIGHT, buff=0.2, aligned_edge=UP)
            if el.get("level", 1) > 1:
                row.shift(RIGHT * 0.35)
            return row
        if etype == "callout":
            tone = el.get("tone", "warn")
            color = TONE_COLORS.get(tone, TONE_COLORS["warn"])
            badge = Text(TONE_LABELS.get(tone, "提示"), font=FONT, font_size=16,
                         weight=BOLD, color=color)
            message = Text(_wrap(text, 24), font=FONT, font_size=19,
                           color=COLORS["text"])
            label = VGroup(badge, message).arrange(DOWN, aligned_edge=LEFT, buff=0.12)
            box = RoundedRectangle(corner_radius=0.16, stroke_color=color,
                                   stroke_width=1.5, fill_color=COLORS["accent_soft"],
                                   fill_opacity=0.55)
            box.surround(label, buff=0.22)
            return VGroup(box, label)
        if etype == "table":
            return @@SCENE_CLASS@@._table(el)
        if etype == "formula":
            return @@SCENE_CLASS@@._formula(el)
        if etype == "diagram":
            return @@SCENE_CLASS@@._diagram(el, layout)
        if etype == "asset":
            return @@SCENE_CLASS@@._asset(el)
        placeholder = PLACEHOLDER_MAP.get(etype, "〔未支持元素：" + etype + "〕")
        return Text(_wrap(placeholder + " " + text, 26), font=FONT, font_size=18,
                    color=COLORS["muted"])

    @staticmethod
    def _table(el):
        cols = el.get("columns") or []
        rows = el.get("rows") or []
        data = ([cols] if cols else []) + rows
        if not data:
            return Text(PLACEHOLDER_MAP.get("table", ""), font=FONT, font_size=18,
                        color=COLORS["muted"])
        ncol = max(len(r) for r in data)
        cell_w = 1.8
        grid = VGroup()
        for ri, row in enumerate(data):
            cells = VGroup()
            for ci in range(ncol):
                raw = str(row[ci]) if ci < len(row) else ""
                txt = Text(_wrap(raw, 9), font=FONT, font_size=16,
                           weight=BOLD if ri == 0 else NORMAL,
                           color=COLORS["text"])
                box = RoundedRectangle(
                    corner_radius=0.06,
                    stroke_color=COLORS["border"],
                    fill_color=COLORS["accent_soft"] if ri == 0 else COLORS["surface"],
                    fill_opacity=1,
                )
                box.surround(txt, buff=0.14)
                if box.width < cell_w:
                    box.set_width(cell_w)
                cells.add(VGroup(box, txt))
            cells.arrange(RIGHT, buff=0.08)
            grid.add(cells)
        grid.arrange(DOWN, buff=0.06)
        grid.scale_to_fit_width(config.frame_width - 2.0)
        return grid

    @staticmethod
    def _formula(el):
        label = str(el.get("label", "")).strip()
        latex = str(el.get("latex", "")).strip()
        if not latex and not label:
            return Text(PLACEHOLDER_MAP.get("formula", ""), font=FONT, font_size=18,
                        color=COLORS["muted"])
        parts = []
        if label:
            parts.append(Text(label, font=FONT, font_size=19,
                              color=COLORS["accent"], weight=BOLD))
        # LaTeX 实渲染依赖系统 TeX 环境；未装时以等宽风格文本公式回退展示。
        if latex:
            parts.append(Text(_wrap(latex, 30), font=FONT, font_size=19,
                              color=COLORS["highlight"]))
        g = VGroup(*parts).arrange(DOWN, aligned_edge=LEFT, buff=0.15)
        box = RoundedRectangle(corner_radius=0.15, stroke_color=COLORS["accent"],
                               fill_color=COLORS["accent_soft"], fill_opacity=0.65)
        box.set_stroke(width=1.5)
        box.surround(g, buff=0.24)
        return VGroup(box, g)

    @staticmethod
    def _node_chip(n, width=1.9, height=0.7):
        nid = n.get("id")
        label = str(n.get("label") or nid)
        return VGroup(
            RoundedRectangle(corner_radius=0.14, width=width, height=height,
                             stroke_color=COLORS["accent"], fill_color=COLORS["accent_soft"],
                             fill_opacity=1),
            Text(_wrap(label, 10), font=FONT, font_size=17,
                 weight=BOLD, color=COLORS["text"]),
        )

    @staticmethod
    def _diagram(el, layout="timeline"):
        nodes = el.get("nodes") or []
        edges = el.get("edges") or []
        if not nodes:
            return Text(PLACEHOLDER_MAP.get("diagram", ""), font=FONT, font_size=18,
                        color=COLORS["muted"])
        if layout == "mindmap":
            return @@SCENE_CLASS@@._mindmap([el])
        node_map, chips = {}, VGroup()
        for n in nodes:
            chip = @@SCENE_CLASS@@._node_chip(n)
            node_map[n.get("id")] = chip
            chips.add(chip)
        chips.arrange(RIGHT, buff=0.5)
        edge_group = VGroup()
        for e in edges:
            a, b = node_map.get(e.get("from")), node_map.get(e.get("to"))
            if a and b:
                edge_group.add(Arrow(a.get_right(), b.get_left(), buff=0.1,
                                     color=COLORS["muted"]))
        return VGroup(chips, edge_group)

    @staticmethod
    def _mindmap(elements):
        diagram = next((e for e in elements if e.get("type") == "diagram"), None)
        if not diagram:
            return VGroup()
        nodes = diagram.get("nodes") or []
        edges = diagram.get("edges") or []
        if len(nodes) < 2:
            return Text(PLACEHOLDER_MAP.get("diagram", ""), font=FONT, font_size=18,
                        color=COLORS["muted"])
        out: Dict[str, int] = {}
        for e in edges:
            out[e["from"]] = out.get(e["from"], 0) + 1
        hub_id = max(nodes, key=lambda n: out.get(n.get("id"), 0))["id"]
        hub_node = next(n for n in nodes if n["id"] == hub_id)
        others = [n for n in nodes if n["id"] != hub_id]
        hub = @@SCENE_CLASS@@._node_chip(hub_node, width=2.2, height=0.8)
        if not others:
            return hub
        leaves = VGroup(*[@@SCENE_CLASS@@._node_chip(n) for n in others]).arrange(RIGHT, buff=0.4)
        hub.next_to(leaves, UP, buff=1.4)
        edge_group = VGroup()
        for leaf, n in zip(leaves, others):
            edge_group.add(Arrow(hub.get_bottom(), leaf.get_top(), buff=0.1,
                                 color=COLORS["muted"]))
        return VGroup(hub, leaves, edge_group)

    @staticmethod
    def _asset(el):
        rel = el.get("asset_path", "")
        caption = str(el.get("caption", "")).strip()
        for prefix in ("raw/assets/", "assets/"):
            if rel.startswith(prefix):
                rel = rel[len(prefix):]
                break
        img_path = ASSET_ROOT / rel if rel else None
        if img_path and Path(img_path).exists():
            try:
                img = ImageMobject(str(img_path))
                img.scale_to_fit_width(3.5)
                if caption:
                    cap = Text(_wrap(caption, 26), font=FONT, font_size=16,
                               color=COLORS["muted"])
                    return VGroup(img, cap).arrange(DOWN, buff=0.2)
                return img
            except Exception:
                pass
        suffix = (" " + caption) if caption else ""
        return Text(_wrap(PLACEHOLDER_MAP.get("asset", "") + suffix, 26),
                    font=FONT, font_size=18, color=COLORS["muted"])
'''


def build_scene_script(board: Dict[str, Any], slug: str, scene_class: str,
                       board_sha256: str = "") -> str:
    script = (
        SCENE_TEMPLATE.replace("@@SCRIPT_NAME@@", f"{slug}.py")
        .replace("@@SCENE_CLASS@@", scene_class)
        .replace("@@BOARD_DATA@@", json.dumps(board, ensure_ascii=False, indent=2))
        .replace("@@FONT@@", FONT)
        .replace("@@PLACEHOLDER_MAP@@", json.dumps(PLACEHOLDER, ensure_ascii=False))
    )
    # 出处标记：audit --artifacts 据此判“骨架是否由当前版板书生成”；执行时只是一行注释。
    if board_sha256:
        script = f"# board_sha256: {board_sha256}\n" + script
    return script


def _attach_voice_timing(board: Dict[str, Any], tts_path: Optional[Path]) -> int:
    """按 slide_id 把配音段时长注入板书，供场景按口播时长停留；返回对齐板数。"""
    if not tts_path or not Path(tts_path).exists():
        return 0
    data = json.loads(Path(tts_path).read_text(encoding="utf-8"))
    durations = {s["slide_id"]: s.get("voice_duration_ms") for s in data.get("segments", [])}
    attached = 0
    for slide in board.get("slides", []):
        voice_ms = durations.get(slide.get("slide_id"))
        if voice_ms:
            slide["voice_duration_ms"] = voice_ms
            attached += 1
    return attached


def main() -> None:
    parser = argparse.ArgumentParser(description="板书 JSON → Manim 渲染骨架")
    parser.add_argument("--board", required=True, help="板书 JSON 路径")
    parser.add_argument("--tts", help="TTS JSON 路径（默认按 slug 自动匹配，用于音画对齐）")
    parser.add_argument("--render", action="store_true", help="manim 可用时直接渲染 mp4")
    parser.add_argument("--quality", default="ql",
                        help="manim 画质：ql 480p15 / qm 720p30 / qh 1080p60（默认 ql）")
    args = parser.parse_args()

    board = json.loads(Path(args.board).read_text(encoding="utf-8"))
    meta = board.get("meta", {})
    slug = _slug(meta.get("title", Path(args.board).stem))
    scene_class = "BoardScene"
    board_sha256 = common.sha256_of(Path(args.board))

    tts_path = Path(args.tts) if args.tts else (common.ROOT / "tts" / f"{slug}.tts.json")
    attached = _attach_voice_timing(board, tts_path)

    audit = audit_board(board)
    MANIM_DIR.mkdir(parents=True, exist_ok=True)
    scene_path = MANIM_DIR / f"{slug}.py"
    scene_path.write_text(build_scene_script(board, slug, scene_class, board_sha256),
                          encoding="utf-8")

    print(f"Manim 场景骨架：{common.rel_posix(scene_path)}")
    print(f"  画板 {len(board.get('slides', []))} | 实景元素 {len(audit['renderable'])} | 占位 {len(audit['placeholder'])} | 未识别 {len(audit['unknown'])}")
    if attached:
        print(f"  音画对齐：{attached} 板已按配音时长停留")
    if audit["unknown"]:
        print("  未识别元素:", ", ".join(audit["unknown"]))

    manim_installed = manim_available()
    if not manim_installed:
        print("  未检测到 manim：已生成可执行骨架；安装后运行：")
        print(f"    pip install manim")
        print(f"    manim render {common.rel_posix(scene_path)} {scene_class} -ql")
        return

    if not args.render:
        print("  已检测到 manim；加 --render 直接渲染 mp4。")
        return

    out_dir = MANIM_DIR / slug
    quality = f"-{args.quality}" if args.quality else "-ql"
    cmd = [sys.executable, "-m", "manim", "render", str(scene_path), scene_class, quality,
           "--media_dir", str(out_dir)]
    print("  渲染命令:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    print(f"  视频输出：{common.rel_posix(out_dir)}")


if __name__ == "__main__":
    main()

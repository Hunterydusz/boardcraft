"""板书版面体检、过密页拆页与导出登记核对（出片自检工具）。

六个动作，共用同一套度量口径（``textmetrics``）与渲染逻辑（``board_pptx.slide_to_svg``）：

- ``--scan``（默认）：逐页生成 SVG，统计文字包围盒越界（渲染器会留“超出画布”提示行）的页；
  有溢出即以非 0 退出，可作 CI / 批量出片前的门禁。
- ``--split``：把过密页按纵向预算拆成两页（必要时继续拆），沿用原 layout、续页补 heading、
  重建 ``slide_id`` 与标题里的 ``（i/n）`` 页码；``--dry`` 只报告不落盘。
- ``--registry``：核对 ``exports/`` 里 PPTX 与同名 ``.pptx.json`` 导出登记是否一致——
  文件成对、登记页数与 PPTX 实际页数、画布常量、登记指向的板书仍存在且页数吻合。
- ``--script``：体检板书派生的口播脚本——每页有可朗读正文、无未定稿占位符、段数与页数一致、
  口播覆盖到本页要点主干；单页估算超 60s 仅告警，不阻断（处置是拆页或收稿）。
- ``--timing``：按 4.5 字/秒 + 停顿估算成片时长；板内有 ``meta.target_minutes`` 时偏离 ±20%
  告警，``--max-minutes`` 给上限则超限记 ERROR。没写目标时只报估算值，不臆断该多长。
- ``--artifacts``：核对 ``tts/*.tts.json`` 与 ``manim/*.py`` 是否由当前版板书生成（比对
  ``board_sha256`` 出处哈希）；产物缺失只计数，产物在但哈希不符 = 过期告警，``--strict`` 失败。

用法::

    python scripts/board_audit.py --scan            # 全库体检
    python scripts/board_audit.py --scan --json     # 机器可读
    python scripts/board_audit.py --split --dry     # 看会拆哪些页
    python scripts/board_audit.py --split --board boards/<课件>/<板书>.json
    python scripts/board_audit.py --registry        # 导出登记一致性
    python scripts/board_audit.py --registry --strict   # 把“产物过期”类警告也当失败
    python scripts/board_audit.py --script          # 口播脚本体检
    python scripts/board_audit.py --timing          # 时长估算 / 目标时长偏离
    python scripts/board_audit.py --artifacts --strict   # tts / manim 产物是否过期

拆页只改 ``boards/`` 里的板书 JSON（该目录由 ``board_gen`` 生成；生成器已按同一预算切页，
正常不会再产出过密页，本命令用于历史板书与人工改稿后的兜底）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import board_pptx
import common
import textmetrics
from config import Config


def _height(el: Dict[str, Any]) -> float:
    """元素渲染后的纵向占用估算（与渲染器同类算法，仅用于分页预算）。"""
    kind = el.get("type")
    if kind == "heading":
        return textmetrics.heading_height(str(el.get("text") or ""), int(el.get("level") or 2))
    if kind == "bullet":
        return textmetrics.bullet_height(str(el.get("text") or ""), int(el.get("level") or 1))
    if kind == "callout":
        return textmetrics.callout_height(str(el.get("text") or ""))
    if kind == "table":
        rows = len(el.get("rows") or []) + (1 if el.get("columns") else 0)
        return rows * 44 + 10
    if kind == "diagram":
        nodes = len(el.get("nodes") or [])
        return ((max(1, nodes) - 1) // 3 + 1) * (62 + 42) + 6
    if kind == "formula":
        n = len(str(el.get("latex") or "").splitlines()[:3]) + (1 if el.get("label") else 0)
        return n * textmetrics.BODY_SIZE * textmetrics.LINE_GAP
    return textmetrics.SMALL_SIZE * textmetrics.LINE_GAP


def _overflow_note(svg: str) -> str:
    for line in svg.splitlines():
        if "超出画布" in line:
            return line.split(">")[1].split("<")[0] if ">" in line else line
    return ""


def page_overflow(slide: Dict[str, Any], palette: Dict[str, str]) -> str:
    """返回该页的越界提示（空串表示不溢出）。"""
    return _overflow_note(board_pptx.slide_to_svg(slide, palette))


def scan_board(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    palette = board_pptx._theme(board)
    hits: List[Dict[str, Any]] = []
    for idx, slide in enumerate(board.get("slides") or [], start=1):
        note = page_overflow(slide, palette)
        if note:
            hits.append({"page": idx, "slide_id": slide.get("slide_id"),
                         "title": slide.get("title"), "note": note})
    return hits


# -- 拆页 ---------------------------------------------------------------------
def _group_elements(elements: List[Dict[str, Any]], budget: float) -> List[List[Dict[str, Any]]]:
    groups: List[List[Dict[str, Any]]] = [[]]
    used = 0.0
    for el in elements:
        h = _height(el)
        if groups[-1] and used + h > budget:
            groups.append([])
            used = 0.0
        groups[-1].append(el)
        used += h
    return groups


def split_slide(slide: Dict[str, Any], palette: Dict[str, str]) -> List[Dict[str, Any]]:
    """把一个溢出页拆成若干页，直到每页都不溢出（递归上限由元素规模自然收敛）。"""
    title = slide.get("title") or ""
    base_title = re.sub(r"（\d+/\d+）$", "", title)
    budget = textmetrics.body_budget(title)
    groups = _group_elements(slide.get("elements") or [], budget)
    pages: List[Dict[str, Any]] = []
    headings = [e for e in (slide.get("elements") or []) if e.get("type") == "heading"]
    for idx, group in enumerate(groups):
        page = dict(slide)
        page["elements"] = [dict(e) for e in group]
        if idx:
            page["title"] = f"{base_title}（续）"
            if headings and not any(e.get("type") == "heading" for e in page["elements"]):
                page["elements"] = [dict(headings[0])] + page["elements"]
        if page_overflow(page, palette) and len(page["elements"]) > 2:
            pages.extend(split_slide(page, palette))
        else:
            pages.append(page)
    return pages


def renumber_ids(slides: List[Dict[str, Any]]) -> None:
    """按顺序重排 slide_id（板内 Lint 要求连续编号）。"""
    for i, slide in enumerate(slides, start=1):
        slide["slide_id"] = f"SLD-{i:03d}"


def split_board(board: Dict[str, Any]) -> Tuple[Dict[str, Any], int, int]:
    """返回 (新板书, 原页数, 新页数)；无溢出时原样返回。

    被拆的原页按实际页数生成 ``（1/n）…（n/n）`` 连续页码，续页也占页码，
    避免出现“（1/3）→（续）→（2/3）”这类错序。
    """
    palette = board_pptx._theme(board)
    slides = board.get("slides") or []
    out: List[Dict[str, Any]] = []
    touched = False
    for slide in slides:
        if not page_overflow(slide, palette):
            out.append(slide)
            continue
        touched = True
        base = re.sub(r"（\d+/\d+）$", "", slide.get("title") or "")
        pages = split_slide(slide, palette)
        for i, page in enumerate(pages, start=1):
            page = dict(page)
            page["title"] = base if len(pages) == 1 else f"{base}（{i}/{len(pages)}）"
            out.append(page)
    if not touched:
        return board, len(slides), len(slides)
    renumber_ids(out)
    board = dict(board)
    board["slides"] = out
    return board, len(slides), len(out)


# -- 导出登记核对 -------------------------------------------------------------
EXPORTS_DIR = common.ROOT / "exports"
REGISTRY_SCHEMA = "boardcraft-pptx-export/v1"


def pptx_slide_count(path: Path) -> int:
    """数 PPTX 里的幻灯片数：直接看包内 ppt/slides/slideN.xml，不依赖 python-pptx。"""
    try:
        with zipfile.ZipFile(path) as zf:
            return sum(1 for n in zf.namelist()
                       if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError(f"无法读取 {path.name}：{exc}") from exc


def check_registry(export_dir: Path = EXPORTS_DIR,
                   root: Path = common.ROOT) -> Tuple[List[str], List[str]]:
    """核对导出目录里 PPTX 与登记的成对性与一致性，返回 (errors, warnings)。

    errors（一致性硬伤，阻断）：缺登记、登记无产物、登记画布不对、登记文件名字段不符、
    登记页数与 PPTX 实际页数不符、产物无法解析。
    warnings（不阻断，默认只提示）：登记指向的板书不存在或页数已变（产物过期）、
    产物比登记新（导出后未重写登记）。
    """
    errors: List[str] = []
    warnings: List[str] = []
    if not export_dir.exists():
        return [f"导出目录不存在：{export_dir}"], warnings

    pptx_stems = {p.name[: -len(".pptx")] for p in export_dir.glob("*.pptx")}
    reg_stems = {p.name[: -len(".pptx.json")] for p in export_dir.glob("*.pptx.json")}

    for name in sorted(pptx_stems - reg_stems):
        errors.append(f"{name}.pptx：缺导出登记（{name}.pptx.json）")
    for stem in sorted(reg_stems - pptx_stems):
        errors.append(f"{stem}.pptx.json：登记存在但产物缺失")

    for stem in sorted(reg_stems & pptx_stems):
        pptx_path = export_dir / f"{stem}.pptx"
        reg_path = export_dir / f"{stem}.pptx.json"
        try:
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{reg_path.name}：登记不是合法 JSON（{exc.msg}）")
            continue
        if reg.get("schema") != REGISTRY_SCHEMA:
            errors.append(f"{reg_path.name}：schema 应为 {REGISTRY_SCHEMA}，实际 {reg.get('schema')}")
        if reg.get("pptx") != pptx_path.name:
            errors.append(f"{reg_path.name}：pptx 字段 {reg.get('pptx')} 与实际文件名 {pptx_path.name} 不符")
        canvas = reg.get("canvas") or {}
        if canvas.get("width") != board_pptx.CANVAS_W or canvas.get("height") != board_pptx.CANVAS_H:
            errors.append(f"{reg_path.name}：登记画布 {canvas.get('width')}×{canvas.get('height')} "
                          f"与 {board_pptx.CANVAS_W}×{board_pptx.CANVAS_H} 不符")
        try:
            actual = pptx_slide_count(pptx_path)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if reg.get("slides") != actual:
            errors.append(f"{reg_path.name}：登记 {reg.get('slides')} 页，PPTX 实际 {actual} 页")

        # 产物哈希：登记里记了就必须对得上，对不上说明产物被替换 / 篡改 / 重导后没更新登记
        recorded_hash = reg.get("pptx_sha256")
        if not recorded_hash:
            warnings.append(f"{reg_path.name}：登记缺 pptx_sha256（旧版登记，需重导以启用哈希校验）")
        else:
            if board_pptx._sha256(pptx_path) != recorded_hash:
                errors.append(f"{reg_path.name}：pptx_sha256 与实际产物不符（产物被改动或替换）")
            size = reg.get("pptx_bytes")
            if isinstance(size, int) and size != pptx_path.stat().st_size:
                errors.append(f"{reg_path.name}：pptx_bytes 登记 {size}，实际 {pptx_path.stat().st_size}")

        board_rel = reg.get("board")
        board_path = (root / board_rel) if board_rel else None
        if not board_path or not board_path.exists():
            warnings.append(f"{reg_path.name}：登记的板书 {board_rel} 不存在（产物无法溯源）")
        else:
            # 板书哈希：改了板书但没重导 → 产物过期（页数没变也会被抓到）
            board_hash = reg.get("board_sha256")
            if board_hash and board_pptx._sha256(board_path) != board_hash:
                warnings.append(f"{reg_path.name}：board_sha256 与当前板书不符（板书已改，产物过期需重导）")
            try:
                pages = len(json.loads(board_path.read_text(encoding="utf-8")).get("slides") or [])
            except (json.JSONDecodeError, OSError):
                pages = None
            if pages is not None and reg.get("slides") != pages:
                warnings.append(f"{reg_path.name}：板书现有 {pages} 页，登记 {reg.get('slides')} 页"
                                f"（产物已过期，需重导）")
        if pptx_path.stat().st_mtime > reg_path.stat().st_mtime:
            warnings.append(f"{reg_path.name}：PPTX 比登记新（导出后未重写登记）")
    return errors, warnings


# -- 口播脚本体检 -------------------------------------------------------------
PLACEHOLDERS = ("TODO", "xxx", "待补", "待核验", "占位")
# 中文口播估算朗读速度（字/秒）：与 tts_voice 共用 Config 口径，可用 tts_calibrate.py 校准
READ_CHARS_PER_SEC = Config.TTS_CHARS_PER_SEC


def check_scripts(board: Dict[str, Any],
                  segments: Optional[List[Dict[str, Any]]] = None) -> Tuple[List[str], List[str]]:
    """体检板书派生的口播脚本，返回 (errors, warnings)。

    查的是可控的结构问题，不猜“讲得好不好”：每页是否有稿、稿里有没有未定稿占位符、
    是否只剩停顿标记没有正文、口播是否完全没覆盖本页要点。字数只折算成估算秒数提示。
    """
    import tts_script  # 延迟导入：只在口播体检时依赖

    slides = board.get("slides") or []
    segs = segments if segments is not None else tts_script.build_segments(board)
    errors: List[str] = []
    warnings: List[str] = []

    if len(segs) != len(slides):
        errors.append(f"段数与页数不符：板 {len(slides)} 页，口播 {len(segs)} 段")

    for idx, (slide, seg) in enumerate(zip(slides, segs), start=1):
        sid = slide.get("slide_id") or f"SLD-{idx:03d}"
        narration = (seg.get("narration") or "").strip()
        plain = re.sub(r"\[Pause:[^\]]*\]", "", narration).strip()
        if not plain:
            has_text = any(e.get("type") in ("bullet", "callout") and e.get("text")
                           for e in slide.get("elements") or [])
            if has_text:
                errors.append(f"{sid}：本页有要点但口播为空（不会被朗读）")
            continue
        for mark in PLACEHOLDERS:
            if mark in narration:
                errors.append(f"{sid}：口播含未定稿占位符「{mark}」，不许交给 TTS")
                break
        seconds = len(plain) / READ_CHARS_PER_SEC
        if seconds > 60:
            warnings.append(f"{sid}：口播 {len(plain)} 字，估算约 {seconds:.0f}s，单页偏长（可拆页或收稿）")

        bullets = [e.get("text") or "" for e in slide.get("elements") or []
                   if e.get("type") in ("bullet", "callout") and e.get("text")]
        probes = [p for p in (_probe(b) for b in bullets) if p]
        if probes and not any(p in plain for p in probes):
            warnings.append(f"{sid}：口播未出现本页任何要点主干（讲稿可能只复述标题或教案提纲）")
    return errors, warnings


def _probe(text: str) -> str:
    """要点主干探针：先去括号、冒号/破折号前取主干，无分隔符时取前 10 字。

    用于判断口播是否覆盖该要点；口径与 ``tts_script._lead_topic`` 一致（去括号后再取主干），
    否则「关键绩效指标法（KPI）」这类写法会被误判成没讲到。
    """
    s = re.sub(r"（.*?）|\(.*?\)", "", str(text)).strip()
    head = re.split(r"[：:—–-]", s, maxsplit=1)[0].strip(" ，,；;：:、")
    if head == s:
        head = head[:10]
    return head if len(head) >= 4 else ""


# -- 时长预算与产物溯源 -------------------------------------------------------
def _spoken(text: str) -> str:
    """可朗读正文字符串：去掉停顿标记与全部空白（空格不发音，不折算时长）。"""
    return re.sub(r"\[Pause[^\]]*\]|\s", "", str(text or ""))


def estimate_timing(board: Dict[str, Any],
                    tts_path: Optional[Path] = None) -> Dict[str, Any]:
    """估算成片时长；若该板已做真配音，同时给出实测时长。

    估算只做算术（字数 / 语速 + 停顿）。实测来自 ``tts/<slug>.tts.json`` 里
    ``voice_status == "synthesized"`` 的 ``voice_duration_ms``（由 tts_voice 解析 MP3 帧得出），
    有实测就一并返回，供 `--timing` 对照；没有实测不编数字。
    """
    import tts_script

    segments = tts_script.build_segments(board)
    chars = seconds = pauses = 0
    per_page: List[Dict[str, Any]] = []
    for seg in segments:
        plain = _spoken(seg.get("narration") or "")
        pause = seg.get("pause_after") or 0
        sec = len(plain) / READ_CHARS_PER_SEC + pause
        chars += len(plain)
        seconds += sec
        pauses += pause
        per_page.append({"slide_id": seg.get("slide_id", ""), "chars": len(plain),
                         "seconds": round(sec, 1)})
    result: Dict[str, Any] = {"pages": len(segments), "chars": chars, "seconds": round(seconds, 1),
                              "minutes": round(seconds / 60, 1), "pauses": pauses,
                              "per_page": per_page}
    measured = _measured_seconds(tts_path)
    if measured is not None:
        result["measured_seconds"] = round(measured, 1)
        result["measured_minutes"] = round(measured / 60, 1)
        if result["seconds"]:
            result["drift_pct"] = round((measured - result["seconds"]) / result["seconds"] * 100, 1)
    return result


def _measured_seconds(tts_path: Optional[Path]) -> Optional[float]:
    """从 TTS JSON 读实测时长（秒）；只有真合成过的段才算实测。"""
    if not tts_path or not Path(tts_path).is_file():
        return None
    try:
        data = json.loads(Path(tts_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    segs = data.get("segments") or []
    real = [s for s in segs if s.get("voice_status") == "synthesized" and s.get("voice_duration_ms")]
    if not real or len(real) != len([s for s in segs if (s.get("narration") or "").strip()]):
        return None
    total_ms = sum(int(s["voice_duration_ms"]) + int(s.get("pause_after") or 0) * 1000 for s in real)
    return total_ms / 1000


def check_timing(board: Dict[str, Any], max_minutes: float = 0,
                 tts_path: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """时长预算体检：与 `meta.target_minutes` 偏离超 20% 告警；超过 `max_minutes` 记错误。

    有真配音实测时长时以实测为准判偏离，估算只作对照；没写 `target_minutes` 的板只报数，不臆断。
    """
    est = estimate_timing(board, tts_path)
    minutes = est.get("measured_minutes", est["minutes"])
    source = "实测" if "measured_minutes" in est else "估算"
    errors: List[str] = []
    warnings: List[str] = []
    target = (board.get("meta") or {}).get("target_minutes")
    if target:
        low, high = float(target) * 0.8, float(target) * 1.2
        if minutes > high:
            warnings.append(f"{source} {minutes} 分钟，超出目标 {target} 分钟 20% 以上（需收稿或拆章）")
        elif minutes < low:
            warnings.append(f"{source} {minutes} 分钟，低于目标 {target} 分钟 20% 以上（内容可能不够讲）")
    if max_minutes and minutes > max_minutes:
        errors.append(f"{source} {minutes} 分钟，超过上限 {max_minutes} 分钟")
    return errors, warnings


def check_artifacts(boards: List[Path], tts_dir: Optional[Path] = None,
                    manim_dir: Optional[Path] = None) -> Tuple[List[str], List[str], Dict[str, int]]:
    """核对 tts/ 与 manim/ 产物是否由当前版板书生成（出处哈希比对）。

    产物缺失只统计不进告警（可能还没跑这一步）；产物在但出处哈希不符 = 过期。
    """
    import tts_script

    tts_dir = tts_dir or (common.ROOT / "tts")
    manim_dir = manim_dir or (common.ROOT / "manim")
    errors: List[str] = []
    warnings: List[str] = []
    stats = {"boards": 0, "tts": 0, "manim": 0, "tts_stale": 0, "manim_stale": 0}
    for path in boards:
        board = json.loads(path.read_text(encoding="utf-8"))
        if not (board.get("meta") or {}).get("title"):
            continue
        stats["boards"] += 1
        sha = common.sha256_of(path)
        slug = tts_script._slug(board["meta"]["title"])

        tts_path = tts_dir / f"{slug}.tts.json"
        if tts_path.is_file():
            stats["tts"] += 1
            meta = (json.loads(tts_path.read_text(encoding="utf-8")).get("meta") or {})
            recorded = meta.get("board_sha256")
            if not recorded:
                warnings.append(f"{tts_path.name}：登记无 board_sha256（旧版产物，重跑 tts_script）")
            elif recorded != sha:
                stats["tts_stale"] += 1
                warnings.append(f"{tts_path.name}：口播脚本过期（板书已改，重跑 tts_script 或 batch）")

        scene = manim_dir / f"{slug}.py"
        if scene.is_file():
            stats["manim"] += 1
            first = scene.read_text(encoding="utf-8").splitlines()[:1]
            marker = first[0].split(":", 1)[1].strip() if first and \
                first[0].startswith("# board_sha256:") else ""
            if not marker:
                warnings.append(f"{scene.name}：无 board_sha256 标记（旧版骨架，重跑 manim_render）")
            elif marker != sha:
                stats["manim_stale"] += 1
                warnings.append(f"{scene.name}：Manim 骨架过期（板书已改，重跑 manim_render 或 batch）")
    return errors, warnings, stats


def _run_artifacts(args: argparse.Namespace) -> None:
    paths = [Path(args.board)] if args.board else _iter_boards()
    if not paths:
        raise SystemExit(f"未找到板书 JSON：{BOARDS_DIR}")
    tts_dir = Path(args.tts_dir) if args.tts_dir else None
    manim_dir = Path(args.manim_dir) if args.manim_dir else None
    errors, warnings, stats = check_artifacts(paths, tts_dir, manim_dir)
    if args.json:
        print(json.dumps({"stats": stats, "errors": errors, "warnings": warnings},
                         ensure_ascii=False, indent=2))
    else:
        for line in errors:
            print(f"[ERROR] {line}")
        for line in warnings:
            print(f"[WARN] {line}")
        print(f"产物核对：{stats['boards']} 份板书，TTS {stats['tts']} 份（过期 {stats['tts_stale']}）、"
              f"Manim {stats['manim']} 份（过期 {stats['manim_stale']}）；ERROR {len(errors)} / WARN {len(warnings)}")
    if errors or (args.strict and warnings):
        sys.exit(1)


def _run_timing(args: argparse.Namespace) -> None:
    import tts_script

    paths = [Path(args.board)] if args.board else _iter_boards()
    if not paths:
        raise SystemExit(f"未找到板书 JSON：{BOARDS_DIR}")
    tts_dir = Path(args.tts_dir) if args.tts_dir else (common.ROOT / "tts")
    rows: List[Dict[str, Any]] = []
    total_err = total_warn = 0
    for path in paths:
        board = json.loads(path.read_text(encoding="utf-8"))
        slug = tts_script._slug((board.get("meta") or {}).get("title") or path.stem)
        tts_path = tts_dir / f"{slug}.tts.json"
        est = estimate_timing(board, tts_path)
        errors, warnings = check_timing(board, args.max_minutes or 0, tts_path)
        total_err += len(errors)
        total_warn += len(warnings)
        rows.append({"board": path.name, "minutes": est["minutes"], "seconds": est["seconds"],
                     "measured_minutes": est.get("measured_minutes"),
                     "drift_pct": est.get("drift_pct"),
                     "pages": est["pages"], "chars": est["chars"],
                     "target": (board.get("meta") or {}).get("target_minutes"),
                     "errors": errors, "warnings": warnings})
    if args.json:
        print(json.dumps({"rows": rows, "errors": total_err, "warnings": total_warn},
                         ensure_ascii=False, indent=2))
    else:
        for row in rows:
            for line in row["errors"]:
                print(f"[ERROR] {row['board']}：{line}")
            for line in row["warnings"]:
                print(f"[WARN] {row['board']}：{line}")
        total_min = round(sum(r["seconds"] for r in rows) / 60, 1)
        measured = [r for r in rows if r["measured_minutes"] is not None]
        line = (f"时长估算：{len(rows)} 份 / {sum(r['pages'] for r in rows)} 页，"
                f"合计约 {total_min} 分钟；ERROR {total_err} / WARN {total_warn}")
        if measured:
            m_total = round(sum(r["measured_minutes"] for r in measured), 1)
            drift = [r["drift_pct"] for r in measured if r["drift_pct"] is not None]
            line += (f"\n实测对照：{len(measured)} 份已配音，实测合计 {m_total} 分钟"
                     f"（与估算偏差 {sum(drift) / len(drift):+.1f}%）" if drift else
                     f"\n实测对照：{len(measured)} 份已配音，实测合计 {m_total} 分钟")
        print(line)
    if total_err or (args.strict and total_warn):
        sys.exit(1)


def _run_script_audit(args: argparse.Namespace) -> None:
    paths = [Path(args.board)] if args.board else _iter_boards()
    if not paths:
        raise SystemExit(f"未找到板书 JSON：{BOARDS_DIR}")
    items: List[Dict[str, Any]] = []
    total_err = total_warn = 0
    for path in paths:
        board = json.loads(path.read_text(encoding="utf-8"))
        errors, warnings = check_scripts(board)
        total_err += len(errors)
        total_warn += len(warnings)
        if errors or warnings:
            items.append({"board": path.name, "errors": errors, "warnings": warnings})
    if args.json:
        print(json.dumps({"boards": len(paths), "errors": total_err,
                          "warnings": total_warn, "items": items}, ensure_ascii=False, indent=2))
    else:
        for item in items:
            print(f"{item['board']}")
            for line in item["errors"]:
                print(f"   [ERROR] {line}")
            for line in item["warnings"]:
                print(f"   [WARN] {line}")
        print(f"口播体检：{len(paths)} 份板书，ERROR {total_err} / WARN {total_warn}")
    sys.exit(1 if total_err else 0)


# -- CLI ----------------------------------------------------------------------
BOARDS_DIR = common.ROOT / "boards"


def _iter_boards() -> List[Path]:
    return sorted(BOARDS_DIR.rglob("*.json"))


def _run_registry(args: argparse.Namespace) -> None:
    export_dir = Path(args.exports) if args.exports else EXPORTS_DIR
    errors, warnings = check_registry(export_dir)
    total = len(list(export_dir.glob("*.pptx")))
    if args.json:
        print(json.dumps({"export_dir": str(export_dir), "pptx": total,
                          "errors": errors, "warnings": warnings},
                         ensure_ascii=False, indent=2))
    else:
        for line in errors:
            print(f"[ERROR] {line}")
        for line in warnings:
            print(f"[WARN] {line}")
        print(f"导出登记核对：{export_dir.name}/ 下 {total} 份 PPTX，ERROR {len(errors)} / WARN {len(warnings)}")
    fail = bool(errors) or (args.strict and bool(warnings))
    sys.exit(1 if fail else 0)


def main() -> None:
    parser = argparse.ArgumentParser(description="板书版面体检 / 拆页 / 导出登记 / 口播 / 时长 / 产物溯源体检")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scan", action="store_true", help="只体检，有溢出则非 0 退出（默认）")
    mode.add_argument("--split", action="store_true", help="把溢出页按预算拆成两页并重排页码")
    mode.add_argument("--registry", action="store_true", help="核对 exports/ 里 PPTX 与导出登记是否一致")
    mode.add_argument("--script", action="store_true", help="体检板书派生的口播脚本（空稿 / 占位符 / 覆盖）")
    mode.add_argument("--timing", action="store_true", help="估算成片时长，按 meta.target_minutes 判偏离")
    mode.add_argument("--artifacts", action="store_true", help="核对 tts/ 与 manim/ 产物是否由当前版板书生成")
    parser.add_argument("--board", help="只处理指定板书 JSON；缺省处理 boards/ 全库")
    parser.add_argument("--exports", help="--registry 时指定导出目录，默认 exports/")
    parser.add_argument("--tts-dir", help="--artifacts 时指定口播脚本目录，默认 tts/")
    parser.add_argument("--manim-dir", help="--artifacts 时指定场景目录，默认 manim/")
    parser.add_argument("--max-minutes", type=float, help="--timing 时给单板时长上限（分钟），超过记 ERROR")
    parser.add_argument("--strict", action="store_true", help="把警告也算失败（--registry / --artifacts / --timing 共用）")
    parser.add_argument("--dry", action="store_true", help="--split 时只报告不写盘")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    args = parser.parse_args()

    if args.registry:
        _run_registry(args)
        return
    if args.script:
        _run_script_audit(args)
        return
    if args.timing:
        _run_timing(args)
        return
    if args.artifacts:
        _run_artifacts(args)
        return

    paths = [Path(args.board)] if args.board else _iter_boards()
    if not paths:
        raise SystemExit(f"未找到板书 JSON：{BOARDS_DIR}")

    report: List[Dict[str, Any]] = []
    total_pages = total_hits = 0
    for path in paths:
        board = json.loads(path.read_text(encoding="utf-8"))
        pages = len(board.get("slides") or [])
        total_pages += pages
        if args.split:
            new_board, before, after = split_board(board)
            hits = scan_board(new_board)
            total_hits += len(hits)
            report.append({"board": path.name, "pages_before": before,
                           "pages_after": after, "remaining": len(hits)})
            if after != before and not args.dry:
                path.write_text(json.dumps(new_board, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
        else:
            hits = scan_board(board)
            total_hits += len(hits)
            if hits:
                report.append({"board": path.name, "pages": pages, "overflow": hits})

    if args.json:
        print(json.dumps({"boards": len(paths), "pages": total_pages,
                          "overflow_pages": total_hits, "items": report},
                         ensure_ascii=False, indent=2))
    else:
        for item in report:
            if "pages_before" in item:
                print(f"{item['board']}: {item['pages_before']} → {item['pages_after']} 页，复检剩余 {item['remaining']} 页")
            else:
                print(f"{item['board']}: {len(item['overflow'])} 页溢出")
                for hit in item["overflow"]:
                    print(f"   p{hit['page']:03d} {hit['slide_id']} {hit['title']}：{hit['note']}")
        if args.split:
            print(f"体检+拆页：{len(paths)} 份 / {total_pages} 页，复检溢出 {total_hits} 页"
                  f"{'（--dry 未写盘）' if args.dry else ''}")
        else:
            print(f"体检：{len(paths)} 份 / {total_pages} 页，溢出 {total_hits} 页")
    sys.exit(1 if total_hits else 0)


if __name__ == "__main__":
    main()

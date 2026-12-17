"""板书 JSON → MP4 成片（ppt-master 版式线，画面对齐 PPTX）。

与 ``manim_render`` 的自绘场景不同，本脚本直接复用 PPTX 线的 SVG 画板
（``board_pptx.build_svgs``，1280×720 / ppt-master 安全 SVG 子集），因此
**视频画面与 ``exports/<标题>.pptx`` 逐页一致**，一份板书只维护一套视觉。

链路：
1. 板 Lint（``board_pptx.lint_or_raise``，0 ERROR）→ 版面体检（``board_audit.scan_board``）
   → 口播体检（``board_audit.check_scripts``），任一不过即不出片；
2. 板书 → 逐页 SVG → 无头浏览器（Edge / Chrome）截图 PNG；
3. 按 ``tts/<slug>.tts.json`` 的配音时长（含段后停顿）拼每页停留时长；
4. ffmpeg concat 静帧 + 烧录 SRT + 合成 ``voice.mp3`` → ``exports/<标题>.mp4``；
5. 写 ``exports/<标题>.mp4.json`` 导出登记（板书/产物双端哈希、时长、页数、字幕与音轨标记）。

依赖：ffmpeg / ffprobe（``scripts/deps.py`` 的 COMPOSE_DEPS）+ 本机 Chromium 系浏览器
（``BOARD_EDGE`` 环境变量可覆盖路径）。

用法：
    python scripts/board_video.py --board boards/<板书>.json
    python scripts/board_video.py --all --dry          # 只打印计划，不落盘
    python scripts/board_video.py --board ... --no-subtitles
    python scripts/board_video.py --verify             # 核对导出登记与产物是否一致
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
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import board_audit
import board_pptx
import common
import deps
import tts_script

EXPORT_DIR = common.ROOT / "exports"
TTS_DIR = common.ROOT / "tts"

# 无配音页的兜底停留（秒）：与 tts_voice 的段后停顿同量级，避免一闪而过
EMPTY_SLIDE_SECONDS = 2.0
# 同一张静帧至少停留的时长，防止极短段在播放器里看不见
MIN_SLIDE_SECONDS = 1.2


# 输出档：版面固定 1280×720（与 PPTX 共用一套视觉），成片按整数倍放大位图。
# 只做等比缩放，不改任何元素坐标，所以「PPTX 与 MP4 逐页一致」的约束仍然成立。
OUTPUT_HEIGHTS = (720, 1080, 1440)


class BoardVideoError(RuntimeError):
    """出片前置条件不满足（依赖缺失 / 门禁不过 / 合成失败）。"""


def output_size(height: int = board_pptx.CANVAS_H) -> Tuple[int, int, float]:
    """输出档 → (宽, 高, 放大倍数)。720 档与原产线逐像素一致；1080 档出 1920×1080。"""
    if height not in OUTPUT_HEIGHTS:
        raise BoardVideoError(f"不支持的输出档 {height}P，可选 {'/'.join(map(str, OUTPUT_HEIGHTS))}")
    scale = height / board_pptx.CANVAS_H
    width = int(round(board_pptx.CANVAS_W * scale))
    return width + width % 2, height + height % 2, scale


# --------------------------------------------------------------------------- #
# 依赖：无头浏览器 + ffmpeg
# --------------------------------------------------------------------------- #
BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)


def browser_binary() -> Optional[Path]:
    """定位无头浏览器：优先 ``BOARD_EDGE``，其次常见 Edge / Chrome 安装路径。"""
    env = os.getenv("BOARD_EDGE", "").strip()
    if env and Path(env).is_file():
        return Path(env)
    for cand in BROWSER_CANDIDATES:
        if Path(cand).is_file():
            return Path(cand)
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def check_deps() -> None:
    """出片依赖：ffmpeg / ffprobe + 无头浏览器；缺任一直接阻断（不降级出残片）。"""
    _, missing = deps.check_deps(deps.COMPOSE_DEPS)
    if missing:
        raise BoardVideoError(f"合成依赖缺失（{deps.missing_hint(missing)}）")
    if browser_binary() is None:
        raise BoardVideoError(
            "未找到无头浏览器（Edge / Chrome）；装 Edge 或设置 BOARD_EDGE 指向可执行文件"
        )


# --------------------------------------------------------------------------- #
# 时长与产物路径
# --------------------------------------------------------------------------- #
def slide_durations(board: Dict[str, Any], tts_path: Optional[Path],
                    voice_path: Optional[Path] = None) -> List[float]:
    """每页停留秒数。

    优先级：① 段实测 ``voice_duration_ms`` + 段后停顿；② 只有 ``est_ms`` 但有音轨时，
    按音轨实测总长与 ``est_ms`` 之和的比例缩放（避免估算偏差让画面跑在声音前面/后面）；
    ③ 只有 ``est_ms``（``est_ms`` 已含段内停顿，不再另加）；（4）无口播页回退停顿 / 常量。
    """
    segs: List[Dict[str, Any]] = []
    if tts_path and Path(tts_path).is_file():
        data = json.loads(Path(tts_path).read_text(encoding="utf-8"))
        segs = list(data.get("segments") or [])
    by_slide: Dict[str, Dict[str, Any]] = {s.get("slide_id"): s for s in segs}

    measured = any(int(s.get("voice_duration_ms") or 0) for s in segs)
    est_total = sum(int(s.get("est_ms") or 0) for s in segs)
    ratio = 1.0
    if not measured and est_total and voice_path and Path(voice_path).is_file():
        import mp3_duration
        track = mp3_duration.duration_seconds(Path(voice_path).read_bytes())
        if track:
            ratio = (track * 1000) / est_total

    out: List[float] = []
    for slide in board.get("slides") or []:
        pause = float(slide.get("pause_after") or 0)
        seg = by_slide.get(slide.get("slide_id")) or {}
        ms = int(seg.get("voice_duration_ms") or 0)
        if ms:
            secs = ms / 1000 + pause
        elif int(seg.get("est_ms") or 0):
            secs = int(seg["est_ms"]) / 1000 * ratio
        else:
            secs = pause or EMPTY_SLIDE_SECONDS
        out.append(round(max(secs, MIN_SLIDE_SECONDS), 3))
    return out


def _audio_seconds(voice: Path, tts_path: Optional[Path]) -> Optional[float]:
    """音轨总长（秒）：优先 tts 登记里的实测 ``track_ms``，否则解析 mp3 帧头。"""
    if tts_path and Path(tts_path).is_file():
        data = json.loads(Path(tts_path).read_text(encoding="utf-8"))
        ms = int((data.get("meta") or {}).get("track_ms") or 0)
        if ms:
            return round(ms / 1000, 3)
    if Path(voice).is_file():
        import mp3_duration
        secs = mp3_duration.duration_seconds(Path(voice).read_bytes())
        if secs:
            return round(secs, 3)
    return None


def _slug(board: Dict[str, Any], board_path: Path) -> str:
    return tts_script._slug(str((board.get("meta") or {}).get("title") or board_path.stem))


def _out_stem(board: Dict[str, Any], board_path: Path) -> str:
    return board_pptx._stem(board, board_path)


# --------------------------------------------------------------------------- #
# SVG → PNG → MP4
# --------------------------------------------------------------------------- #
def _png_size(path: Path) -> Optional[Tuple[int, int]]:
    """读 PNG 的 IHDR 宽高（字节 16–24），读不到返回 None。"""
    try:
        with Path(path).open("rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"))


def _rasterize(svg_path: Path, png_path: Path, browser: Path,
               width: int = board_pptx.CANVAS_W, height: int = board_pptx.CANVAS_H,
               scale: float = 1.0, wait_s: float = 30.0,
               expect: Optional[Tuple[int, int]] = None) -> None:
    """无头浏览器把单页 SVG 截成 PNG。

    版面按 1280×720 CSS 像素排版，``--force-device-scale-factor`` 只放大**位图**，
    因此 1.5 出 1920×1080（1080P）、2.0 出 2560×1440，字号与折行不受影响。
    ``expect`` 给出时校验 PNG 实际尺寸——截图被浏览器降级成 720P 必须报错，不能静默出错版。

    Edge 已装了常驻实例时，``--screenshot`` 会在**几十毫秒内就返回 0**，真正的截图由
    detach 后的进程稍后落盘；因此不能「run 完就判成败」，必须轮询等 PNG 落盘（含尺寸校验）。
    """
    cmd = [str(browser), "--headless=new", "--disable-gpu", "--hide-scrollbars",
           f"--force-device-scale-factor={scale:g}", f"--window-size={width},{height}",
           f"--screenshot={png_path}", svg_path.resolve().as_uri()]
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if png_path.is_file() and png_path.stat().st_size >= 4096:
            if expect is None or _png_size(png_path) == tuple(expect):
                return
        time.sleep(0.2)
    detail = (result.stdout or "") + (result.stderr or "")
    if expect is not None and png_path.is_file() and png_path.stat().st_size >= 4096:
        got = _png_size(png_path)
        raise BoardVideoError(
            f"截图尺寸不符 {svg_path.name}：期望 {expect[0]}×{expect[1]}，实际 "
            f"{got[0] if got else '?'}×{got[1] if got else '?'}"
            f"（该浏览器可能不支持 --force-device-scale-factor）"
        )
    raise BoardVideoError(f"截图失败 {svg_path.name}：{detail.strip()[-300:]}")


def _concat_list(pngs: List[Path], durations: List[float], work: Path) -> Path:
    """写 ffmpeg concat 清单；末帧重复一次，否则最后一页会被少算。"""
    lines: List[str] = []
    for png, secs in zip(pngs, durations):
        lines += [f"file '{png.name}'", f"duration {secs:.3f}"]
    lines.append(f"file '{pngs[-1].name}'")
    path = work / "concat.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _subtitle_filter(srt: Path, dark: bool = False) -> str:
    """字幕滤镜：字号用 libass 脚本单位常数（见 AGENTS §5.5），路径转义 Windows 冒号。

    版面底色决定字幕配色：浅底用深字无描边（描边在白底上会糊成一圈白边），
    深底用浅字 + 深描边保证压得住背景。
    """
    p = str(srt).replace("\\", "/").replace(":", "\\:")
    if dark:
        style = ("Alignment=2,MarginV=12,Fontsize=17,PrimaryColour=&H00F5F5F5,"
                 "OutlineColour=&H00000000,Outline=1,Shadow=0,BorderStyle=1")
    else:
        style = ("Alignment=2,MarginV=12,Fontsize=17,PrimaryColour=&H00202020,"
                 "Outline=0,Shadow=0,BorderStyle=1")
    return f"subtitles='{p}':force_style='{style}'"


def _probe_duration(path: Path) -> Optional[float]:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, check=True,
        )
        return round(float(out.stdout.strip()), 1)
    except Exception:
        return None


def _probe_size(path: Path) -> Optional[Tuple[int, int]]:
    """读成片视频流的像素宽高，读不到返回 None（无 ffprobe / 非视频）。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(path)],
            capture_output=True, text=True, check=True,
        )
        w, _, h = (out.stdout.strip().splitlines() or [""])[0].partition("x")
        return (int(w), int(h))
    except Exception:
        return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_registry(target: Path, board: Dict[str, Any], board_path: Path,
                    pages: int, subtitles: bool, audio: bool,
                    total_seconds: float,
                    canvas: Optional[Tuple[int, int]] = None) -> Path:
    """导出登记：与 PPTX 的 .pptx.json 同构，让产物可溯源、可判过期。

    ``canvas`` 记**成片实际像素**（1080P 档即 1920×1080），``board_canvas`` 记板书画布
    （恒 1280×720）。两者分开，才不会让「1080P 成片」被误读成「板书改了尺寸」。
    """
    from datetime import date

    out_w, out_h = canvas or (board_pptx.CANVAS_W, board_pptx.CANVAS_H)
    report = {
        "schema": "boardcraft-mp4-export/v1",
        "board": common.rel_posix(board_path),
        "board_sha256": _sha256(board_path),
        "mp4": target.name,
        "mp4_sha256": _sha256(target),
        "mp4_bytes": target.stat().st_size,
        "duration_s": _probe_duration(target),
        "timeline_s": round(total_seconds, 1),
        "canvas": {"width": out_w, "height": out_h},
        "board_canvas": {"width": board_pptx.CANVAS_W, "height": board_pptx.CANVAS_H},
        "slides": pages,
        "subtitles": subtitles,
        "audio": audio,
        "generated": date.today().isoformat(),
    }
    path = target.with_suffix(".mp4.json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def render_board_video(board_path: Path,
                       out_dir: Optional[Path] = None,
                       dry: bool = False,
                       subtitles: bool = True,
                       audit: bool = True,
                       keep_work: bool = False,
                       fps: int = 30,
                       theme: Optional[str] = None,
                       height: int = board_pptx.CANVAS_H) -> Dict[str, Any]:
    """单份板书出 MP4，返回 {mp4, pages, seconds, audio, subtitles}。``dry`` 只算计划不落盘。

    ``theme`` 给 ``light`` / ``dark`` 时覆盖板书主题（只影响本次出片，不改板书文件），
    产物名追加 ``-dark`` / ``-light`` 后缀，避免覆盖原本主题的成片。
    ``height`` 选输出档（720 / 1080 / 1440）：版面仍是 1280×720，只放大截图位图，
    因此 1080 档出 1920×1080 且画面与 PPTX 逐页一致；产物名追加 ``-1080p`` 后缀，
    不会覆盖既有 720P 成片。
    """
    out_w, out_h, scale = output_size(height)
    suffix = f"-{out_h}p"
    board = json.loads(Path(board_path).read_text(encoding="utf-8"))
    if theme:
        board.setdefault("theme", {})["mode"] = theme
    dark = (board.get("theme") or {}).get("mode") == "dark"
    warnings = board_pptx.lint_or_raise(board)
    if audit:
        overflow = board_audit.scan_board(board)
        if overflow:
            detail = "；".join(f"{h['slide_id']} {h['note']}" for h in overflow[:3])
            raise BoardVideoError(f"版面溢出 {len(overflow)} 页（{detail}），先跑 bc audit --split")
        errors, _ = board_audit.check_scripts(board)
        if errors:
            raise BoardVideoError("口播体检未过：" + "；".join(errors[:3]))

    slug = _slug(board, board_path)
    tts_json = TTS_DIR / f"{slug}.tts.json"
    voice = TTS_DIR / slug / "voice.mp3"
    srt = TTS_DIR / slug / f"{slug}.srt"
    has_audio = voice.is_file()
    use_srt = bool(subtitles and srt.is_file())
    durations = slide_durations(board, tts_json, voice)
    total = sum(durations)
    pages = len(durations)

    plan = {"mp4": None, "pages": pages, "seconds": round(total, 1),
            "audio": has_audio, "subtitles": use_srt, "warnings": warnings,
            "durations": durations, "canvas": (out_w, out_h)}
    if dry:
        return plan

    check_deps()
    browser = browser_binary()
    svgs = board_pptx.build_svgs(board)
    if len(svgs) != pages:
        raise BoardVideoError(f"SVG 页数 {len(svgs)} 与板书页数 {pages} 不符")

    work = Path(tempfile.mkdtemp(prefix="board_video_"))
    try:
        pngs: List[Path] = []
        for idx, name in enumerate(sorted(svgs), start=1):
            svg_path = work / name
            svg_path.write_text(svgs[name], encoding="utf-8")
            png = work / f"{idx:03d}.png"
            _rasterize(svg_path, png, browser, scale=scale,  # type: ignore[arg-type]
                       expect=(out_w, out_h))
            pngs.append(png)

        listing = _concat_list(pngs, durations, work)
        target_dir = Path(out_dir) if out_dir else EXPORT_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        stem = _out_stem(board, board_path) + (f"-{theme}" if theme else "")
        if out_h != board_pptx.CANVAS_H:
            stem += suffix
        target = target_dir / f"{stem}.mp4"

        cmd = ["ffmpeg", "-y", "-v", "error",
               "-f", "concat", "-safe", "0", "-i", str(listing)]
        if has_audio:
            cmd += ["-i", str(voice)]
        vf = [f"fps={fps}", "format=yuv420p"]
        if use_srt:
            vf.append(_subtitle_filter(srt, dark=dark))
        cmd += ["-vf", ",".join(vf), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-r", str(fps)]
        if has_audio:
            # 画面按配音时长拼，音轨定总长：concat 逐段取帧会累计几十毫秒的取整误差，
            # 不裁的话尾部会多出 1–2s 静帧；-shortest 只保证不短于最短流，仍需显式裁齐
            track = _audio_seconds(voice, tts_json)
            cmd += ["-c:a", "aac", "-map", "0:v", "-map", "1:a"]
            if track:
                cmd += ["-t", f"{track:.3f}"]
            else:
                cmd += ["-shortest"]
        cmd += [str(target)]
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        if result.returncode != 0 or not target.is_file():
            raise BoardVideoError(
                f"ffmpeg 合成失败：{((result.stdout or '') + (result.stderr or '')).strip()[-400:]}"
            )
        registry = _write_registry(target, board, board_path, pages, use_srt, has_audio,
                                   total, canvas=(out_w, out_h))
        plan.update({"mp4": target, "registry": registry,
                     "duration_s": _probe_duration(target)})
        return plan
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 导出登记核对
# --------------------------------------------------------------------------- #
def verify_registry(out_dir: Optional[Path] = None) -> int:
    """核对 exports 下每份 mp4 的登记，返回 ERROR 条数（WARN 只提示不判失败）。

    ERROR：产物哈希与登记不符（被改动 / 替换）、登记指向别的产物、
    登记画布与实际成片分辨率不符（分辨率被换过档）。
    WARN：缺登记（旧产物）、板书已改导致产物过期、登记指向的板书不存在。
    """
    target_dir = Path(out_dir) if out_dir else EXPORT_DIR
    errors = warnings = 0
    mp4s = sorted(target_dir.glob("*.mp4"))
    for mp4 in mp4s:
        reg_path = mp4.with_suffix(".mp4.json")
        if not reg_path.is_file():
            print(f"[WARN] {mp4.name}：缺少导出登记 .mp4.json（旧产物，建议重出）")
            warnings += 1
            continue
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        if reg.get("mp4") != mp4.name:
            print(f"[ERROR] {mp4.name}：登记指向 {reg.get('mp4')}")
            errors += 1
        if reg.get("mp4_sha256") != _sha256(mp4):
            print(f"[ERROR] {mp4.name}：产物哈希与登记不符（被改动或替换）")
            errors += 1
        canvas = reg.get("canvas") or {}
        size = _probe_size(mp4)
        if canvas.get("width") and size and (canvas["width"], canvas["height"]) != size:
            print(f"[ERROR] {mp4.name}：登记画布 {canvas['width']}×{canvas['height']} "
                  f"与实际成片 {size[0]}×{size[1]} 不符")
            errors += 1
        board = common.ROOT / str(reg.get("board") or "")
        if not board.is_file():
            print(f"[WARN] {mp4.name}：登记指向的板书不存在（{reg.get('board')}）")
            warnings += 1
        elif reg.get("board_sha256") != _sha256(board):
            print(f"[WARN] {mp4.name}：板书已改，产物过期，需重出")
            warnings += 1
    print(f"成片核对：{len(mp4s)} 份 MP4，ERROR {errors} 条 / WARN {warnings} 条")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="板书 JSON → MP4（ppt-master 版式，画面与 PPTX 一致）")
    parser.add_argument("--board", help="单份板书 JSON 路径")
    parser.add_argument("--all", action="store_true", help="批量导出 boards/ 下全部板书")
    parser.add_argument("--out", help="输出目录，默认 exports/")
    parser.add_argument("--dry", action="store_true", help="只打印计划（页数 / 时长 / 音轨 / 字幕）不落盘")
    parser.add_argument("--no-subtitles", action="store_true", help="不烧录字幕")
    parser.add_argument("--no-audit", action="store_true", help="跳过版面与口播体检（仅排查用，不作常规放行）")
    parser.add_argument("--keep-work", action="store_true", help="保留临时 SVG / PNG / concat 目录")
    parser.add_argument("--fps", type=int, default=30, help="输出帧率，默认 30")
    parser.add_argument("--theme", choices=["light", "dark"],
                        help="覆盖板书主题出片（不改板书文件，产物名追加 -light/-dark）")
    parser.add_argument("--height", type=int, choices=list(OUTPUT_HEIGHTS),
                        default=board_pptx.CANVAS_H,
                        help="输出档：720（默认）/ 1080 / 1440；1080 出 1920×1080，产物名追加 -1080p")
    parser.add_argument("--verify", action="store_true", help="只核对 exports 下的成片登记，不出片")
    args = parser.parse_args()

    if args.verify:
        sys.exit(0 if verify_registry(Path(args.out) if args.out else None) == 0 else 1)
    if not args.board and not args.all:
        parser.error("需要 --board <路径> / --all / --verify")

    targets: List[Path] = []
    if args.board:
        targets.append(Path(args.board))
    if args.all:
        targets.extend(sorted((common.ROOT / "boards").rglob("*.json")))

    if not args.dry:
        try:
            check_deps()
        except BoardVideoError as exc:
            print(f"门禁阻断：{exc}")
            sys.exit(2)

    ok = failed = 0
    total_sec = 0.0
    for path in targets:
        try:
            plan = render_board_video(path, out_dir=Path(args.out) if args.out else None,
                                      dry=args.dry, subtitles=not args.no_subtitles,
                                      audit=not args.no_audit, keep_work=args.keep_work,
                                      fps=args.fps, theme=args.theme, height=args.height)
        except (BoardVideoError, json.JSONDecodeError, OSError) as exc:
            failed += 1
            print(f"[FAIL] {path.name}：{exc}")
            continue
        ok += 1
        total_sec += plan["seconds"]
        flags = f"音轨={'有' if plan['audio'] else '无'} 字幕={'有' if plan['subtitles'] else '无'}"
        w, h = plan["canvas"]
        dest = plan["mp4"] or "(dry) 未落盘"
        print(f"[OK] {path.name} → {dest}（{w}×{h} / {plan['pages']} 页 / "
              f"{plan['seconds']}s / {flags}）")
    scope = "计划" if args.dry else "出片"
    print(f"{scope}完成：成功 {ok} / 失败 {failed}；合计时长 {total_sec / 60:.1f} 分钟")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()

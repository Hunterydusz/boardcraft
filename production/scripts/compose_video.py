"""环节下游：板级 / 场景视频 + 配音轨 + 字幕 → 最终成片。

输入一份板书对应的：
- 视频：``manim/<slug>/videos/**/BoardScene.mp4``（``manim_render.py --render`` 产物）；
- 配音：``tts/<slug>/voice.mp3``（``tts_voice.py`` 产物，可缺，缺省保留视频原轨 / 静音）；
- 字幕：``tts/<slug>/<slug>.srt``（可缺，缺省不烧字幕）。

ffmpeg 统一封装为 H.264 + AAC，输出 ``exports/<slug>.mp4``。
当前按整条场景视频合成；板级分离 concat 待渲染器按板出片后接入。

用法：
    python scripts/compose_video.py --board boards/revenue.json
    python scripts/compose_video.py --slug revenue --with-subtitles
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

import common
import deps
from config import Config

MANIM_DIR = common.ROOT / "manim"
TTS_DIR = common.ROOT / "tts"


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "board"


def _probe_duration(path: Path) -> Optional[float]:
    """ffprobe 读时长（秒）；失败返回 None。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, check=True,
        )
        return float(out.stdout.strip())
    except Exception:
        return None


def _probe_height(path: Path) -> Optional[int]:
    """ffprobe 读视频高度（字幕字号按高度折算）；失败返回 None。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=height", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=True,
        )
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return None


def _subtitles_filter(srt: Path, height: Optional[int] = None) -> str:
    """ffmpeg subtitles 滤镜路径转义 + 字幕样式。

    SRT 走 libass 时脚本坐标系固定为 384×288 再按视频高度缩放，所以 ``Fontsize``
    是"脚本单位"而非像素：固定 12 在 480p ≈ 20px、720p ≈ 30px、1080p ≈ 45px。
    按高度去乘反而会在 1080p 撑成巨字，故这里用常数。
    """
    p = str(srt).replace("\\", "/").replace(":", "\\:")
    style = ("force_style='Alignment=2,MarginV=12,Fontsize=17,"
             "Outline=1,Shadow=0,BorderStyle=1'")
    return f"subtitles='{p}':{style}"


def _resolve_slug(args: argparse.Namespace) -> str:
    if args.slug:
        return args.slug
    if args.board:
        board_path = Path(args.board)
        if not board_path.is_absolute():
            board_path = common.ROOT / board_path
        board = json.loads(board_path.read_text(encoding="utf-8"))
        return _slug(board.get("meta", {}).get("title", board_path.stem))
    if args.tts:
        tts_path = Path(args.tts)
        if not tts_path.is_absolute():
            tts_path = common.ROOT / tts_path
        data = json.loads(tts_path.read_text(encoding="utf-8"))
        return _slug(data.get("meta", {}).get("board_title", tts_path.stem))
    raise SystemExit("需提供 --board / --tts / --slug 之一")


def _find_video(slug: str) -> Optional[Path]:
    candidates = list((MANIM_DIR / slug).rglob("BoardScene.mp4"))
    return candidates[0] if candidates else None


def main() -> None:
    parser = argparse.ArgumentParser(description="最终合成：视频 + 配音 + 字幕 → exports/<slug>.mp4")
    parser.add_argument("--board", help="板书 JSON 路径")
    parser.add_argument("--tts", help="TTS JSON 路径")
    parser.add_argument("--slug", help="直接指定 slug")
    parser.add_argument("--with-subtitles", action="store_true", default=True, help="烧录 SRT 字幕（默认开启）")
    parser.add_argument("--no-subtitles", action="store_true", help="不烧录字幕")
    parser.add_argument("--keep-audio", action="store_true", help="保留视频原音轨（默认以配音轨替换）")
    args = parser.parse_args()

    slug = _resolve_slug(args)
    _, missing = deps.check_deps(deps.COMPOSE_DEPS)
    if missing:
        print(f"门禁阻断：合成依赖缺失（{deps.missing_hint(missing)}）。")
        sys.exit(2)
    video = _find_video(slug)
    if video is None:
        raise SystemExit(f"未找到场景视频：manim/{slug}/**/BoardScene.mp4，请先运行 manim_render.py --render")

    audio = TTS_DIR / slug / "voice.mp3"
    srt = TTS_DIR / slug / f"{slug}.srt"
    if args.no_subtitles:
        srt = None  # type: ignore

    Config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = Config.EXPORT_DIR / f"{slug}.mp4"

    # 时长对照，提示音画差距（精细对齐见音画对齐环节）
    v_dur = _probe_duration(video)
    a_dur = _probe_duration(audio) if audio.exists() else None
    if v_dur is not None and a_dur is not None:
        gap = a_dur - v_dur
        print(f"时长对照：视频 {v_dur:.1f}s | 配音 {a_dur:.1f}s | 差 {gap:+.1f}s")
        if abs(gap) > 3:
            print("  提示：音画时长差距较大，需在渲染环节按配音时长对齐板级停留。")

    cmd: list[str] = ["ffmpeg", "-y", "-i", str(video)]
    if audio.exists() and not args.keep_audio:
        cmd += ["-i", str(audio)]

    vf = []
    if srt and srt.exists():
        vf.append(_subtitles_filter(srt, _probe_height(video)))
    if vf:
        cmd += ["-vf", ",".join(vf)]

    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if audio.exists() and not args.keep_audio:
        cmd += ["-c:a", "aac", "-map", "0:v", "-map", "1:a"]
    else:
        cmd += ["-map", "0:v"]
    cmd += ["-shortest", str(out)]

    print("合成命令:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    print(f"成片已输出：{common.rel_posix(out)}")


if __name__ == "__main__":
    main()


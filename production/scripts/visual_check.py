"""环节下游：成片 / 场景视频视觉检查（静态契约 + 抽帧规则扫描）。

不依赖 OCR，做可自动化的粗检：
- 静态：板书 JSON 每板元素非空、单板要点 ≤6、占位元素（formula/table/diagram/asset）残留计数；
- 动态：ffmpeg 抽帧 → PIL/numpy 算灰度亮度，识别黑帧 / 全白帧，统计黑帧占比。

报告落 ``manifests/visual-report.json``；``error`` 级问题阻断进入最终合成，``warn`` 记录待人工复核。

用法：
    python scripts/visual_check.py --board boards/revenue.json
    python scripts/visual_check.py --slug revenue --video manim/revenue/videos/.../BoardScene.mp4
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from config import Config

MANIM_DIR = common.ROOT / "manim"
REPORT_PATH = common.MANIFESTS / "visual-report.json"

PLACEHOLDER_TYPES = {"formula", "table", "diagram", "asset"}
ASSET_ROOT = common.ROOT / "raw" / "assets"
MAX_BULLETS = 6
# 灰度亮度阈值（0~255）
BLACK_LUMA = 25
WHITE_LUMA = 245
MAX_FRAMES = 30


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "board"


def _probe(path: Path) -> Dict[str, Optional[Any]]:
    info: Dict[str, Optional[Any]] = {"duration": None, "width": None, "height": None, "fps": None}
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(out.stdout)
        stream = (data.get("streams") or [{}])[0]
        info["width"] = stream.get("width")
        info["height"] = stream.get("height")
        info["duration"] = float(data.get("format", {}).get("duration") or 0)
        fps = stream.get("r_frame_rate", "0/1")
        num, _, den = fps.partition("/")
        info["fps"] = round(int(num) / int(den or 1), 2) if den else None
    except Exception:
        pass
    return info


def _extract_frames(video: Path, tmp: Path) -> List[Path]:
    """按 1fps 抽帧，截断到 MAX_FRAMES 张。"""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vf", "fps=1",
         str(tmp / "frame_%03d.png")],
        check=True,
    )
    frames = sorted(tmp.glob("frame_*.png"))
    return frames[:MAX_FRAMES]


def _frame_stats(path: Path) -> Dict[str, float]:
    """返回灰度均值与亮像素占比；黑底白字场景用亮像素占比判断有无内容。"""
    import numpy as np
    from PIL import Image

    with Image.open(path).convert("L") as img:
        arr = np.asarray(img)
    return {"mean": float(arr.mean()), "bright_ratio": float((arr > 80).mean())}


def _residual_reason(el: Dict[str, Any]) -> Optional[str]:
    """四类元素已实景映射；仅当数据缺失或素材文件不存在时返回残留原因。"""
    t = el.get("type")
    if t == "formula":
        if not (el.get("latex") or el.get("label")):
            return "formula 缺 latex/label"
    elif t == "table":
        if not (el.get("columns") or el.get("rows")):
            return "table 缺 columns/rows"
    elif t == "diagram":
        if not el.get("nodes"):
            return "diagram 缺 nodes"
    elif t == "asset":
        rel = el.get("asset_path", "")
        for prefix in ("raw/assets/", "assets/"):
            if rel.startswith(prefix):
                rel = rel[len(prefix):]
                break
        if not rel or not (ASSET_ROOT / rel).exists():
            return "asset 素材缺失"
    return None


def static_check(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    for slide in board.get("slides", []):
        sid = slide.get("slide_id", "?")
        elements = slide.get("elements", [])
        if not elements:
            issues.append({"slide_id": sid, "severity": "error", "rule": "empty_slide", "detail": "画板无元素"})
        bullets = [e for e in elements if e.get("type") == "bullet"]
        if len(bullets) > MAX_BULLETS:
            issues.append({"slide_id": sid, "severity": "warn", "rule": "too_many_bullets",
                           "detail": f"要点 {len(bullets)} 个，超过上限 {MAX_BULLETS}"})
        residual = [reason for el in elements if el.get("type") in PLACEHOLDER_TYPES
                    if (reason := _residual_reason(el))]
        if residual:
            issues.append({"slide_id": sid, "severity": "warn", "rule": "placeholder_residual",
                           "detail": "占位/缺失元素：" + "; ".join(residual)})
    return issues


def dynamic_check(video: Path) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    meta = _probe(video)
    if meta["duration"] is None:
        issues.append({"severity": "error", "rule": "probe_failed", "detail": "无法读取视频流"})
        return issues, meta

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        frames = _extract_frames(video, tmp)
        if not frames:
            issues.append({"severity": "error", "rule": "no_frame", "detail": "未抽取到任何帧"})
            return issues, meta

        stats = [_frame_stats(f) for f in frames]
        bright = [s["bright_ratio"] for s in stats]
        means = [s["mean"] for s in stats]
        black = [i for i, b in enumerate(bright) if b < 0.01]
        white = [i for i, m in enumerate(means) if m > WHITE_LUMA]
        black_ratio = len(black) / len(stats)

        for i in black:
            issues.append({"time_s": i, "severity": "warn", "rule": "black_frame",
                           "detail": f"第 {i}s 帧无可见内容（亮像素 {bright[i]:.1%}）"})
        for i in white:
            issues.append({"time_s": i, "severity": "warn", "rule": "white_frame",
                           "detail": f"第 {i}s 帧近乎全白（亮度 {means[i]:.0f}）"})
        if black_ratio > 0.7:
            issues.append({"severity": "error", "rule": "too_black",
                           "detail": f"无内容帧占比 {black_ratio:.0%}，画面可能未正常渲染"})
        meta["frames_checked"] = len(frames)
        meta["avg_luma"] = round(sum(means) / len(means), 1)
        meta["avg_bright_ratio"] = round(sum(bright) / len(bright), 3)
    return issues, meta


def _find_video(slug: str) -> Optional[Path]:
    candidates = list((MANIM_DIR / slug).rglob("BoardScene.mp4"))
    return candidates[0] if candidates else None


def main() -> None:
    parser = argparse.ArgumentParser(description="成片视觉检查")
    parser.add_argument("--board", help="板书 JSON 路径")
    parser.add_argument("--slug", help="直接指定 slug")
    parser.add_argument("--video", help="直接指定视频路径（覆盖自动定位）")
    args = parser.parse_args()

    slug = args.slug or ""
    board: Dict[str, Any] = {}
    if args.board:
        board_path = Path(args.board)
        if not board_path.is_absolute():
            board_path = common.ROOT / board_path
        board = json.loads(board_path.read_text(encoding="utf-8"))
        slug = slug or _slug(board.get("meta", {}).get("title", board_path.stem))

    video = Path(args.video) if args.video else _find_video(slug)
    report: Dict[str, Any] = {"slug": slug, "video": str(video) if video else None}

    issues: List[Dict[str, Any]] = []
    if board:
        issues += static_check(board)
    if video and video.exists():
        dyn_issues, meta = dynamic_check(video)
        issues += dyn_issues
        report["video_meta"] = meta
    else:
        issues.append({"severity": "error", "rule": "video_missing", "detail": "未找到场景视频"})

    errors = [i for i in issues if i["severity"] == "error"]
    report["issues"] = issues
    report["passed"] = not errors
    report["error_count"] = len(errors)
    report["warn_count"] = len([i for i in issues if i["severity"] == "warn"])

    # 汇总写报告（保留历史其他 slug：按 slug 合并）
    reports: Dict[str, Any] = {}
    if REPORT_PATH.exists():
        try:
            reports = json.loads(REPORT_PATH.read_text(encoding="utf-8")).get("reports", {})
        except Exception:
            reports = {}
    reports[slug] = report
    common.save_json(REPORT_PATH, {"reports": reports})

    print(f"视觉检查：{slug}")
    print(f"  通过 {'是' if report['passed'] else '否'} | error {report['error_count']} | warn {report['warn_count']}")
    for i in issues:
        print(f"  [{i['severity']}] {i['rule']}: {i['detail']}")

    # 门禁信号：存在 error 级问题时以非 0 退出，阻断进入最终合成（warn 不阻断）。
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""用真实 TTS 合成测出中文语速（字/秒），校准 `TTS_CHARS_PER_SEC` 估算常数。

做法：取若干份板书的口播稿，按段送 edge-tts 合成（只取音频流、不落盘），
用 `mp3_duration` 解析实际时长，算出“字数 / 实际秒数”，与当前估算常数对比。

不写配置文件、不改进度之外的任何产物：校准结果由人决定是否写进 `.env`。

用法::

    python scripts/tts_calibrate.py --boards 3                 # 抽 3 份板书
    python scripts/tts_calibrate.py --boards 5 --voice zh-CN-YunxiNeural --rate +5%
    python scripts/tts_calibrate.py --max-segments 4 --json    # 每份板最多 4 段，机器可读

缺 edge-tts（未装或被网络拦）时打印安装/网络提示并以非 0 退出，不伪造数字。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import common
import mp3_duration
import tts_script
from config import Config

BOARDS_DIR = common.ROOT / "boards"


def _clean(text: str) -> str:
    """去掉停顿标记与空白，只保留真正会被读出来的字。"""
    return re.sub(r"\[Pause:[^\]]*\]", "", text or "").replace(" ", "").strip()


def measure(text: str, voice: str, rate: str) -> Dict[str, Any]:
    """合成一段并返回 {chars, seconds}；失败抛异常由上层归类。"""
    import edge_tts  # 延迟导入：只在真跑校准时依赖

    async def _run() -> bytes:
        buf = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
        return bytes(buf)

    seconds = mp3_duration.duration_seconds(asyncio.run(_run()))
    if seconds <= 0:
        raise RuntimeError("没有解析出有效的 MP3 帧（可能被网关改写或截断）")
    return {"chars": len(_clean(text)), "seconds": seconds}


def calibrate(boards: int = 3, voice: str = "", rate: str = "", max_segments: int = 3,
              measure_fn: Optional[Callable[[str, str, str], Dict[str, Any]]] = None
              ) -> Dict[str, Any]:
    """抽样校准，返回 {rows, samples, chars, seconds, cps, baseline, suggested}。"""
    measure_fn = measure_fn or measure
    voice = voice or Config.TTS_VOICE
    rate = rate or Config.TTS_RATE
    paths = sorted(BOARDS_DIR.rglob("*.json"))[:max(1, boards)]
    rows: List[Dict[str, Any]] = []
    chars_total = 0
    seconds_total = 0.0
    for path in paths:
        board = json.loads(path.read_text(encoding="utf-8"))
        segments = [s for s in tts_script.build_segments(board) if _clean(s.get("narration", ""))]
        for seg in segments[:max(1, max_segments)]:
            text = _clean(seg["narration"])
            try:
                got = measure_fn(text, voice, rate)
            except Exception as exc:  # 网络 / 引擎 / 解析失败都如实记下，不猜时长
                rows.append({"board": path.name, "slide_id": seg.get("slide_id"),
                             "chars": len(text), "seconds": None, "error": str(exc)[:200]})
                continue
            chars_total += got["chars"]
            seconds_total += got["seconds"]
            rows.append({"board": path.name, "slide_id": seg.get("slide_id"),
                         "chars": got["chars"], "seconds": round(got["seconds"], 2),
                         "cps": round(got["chars"] / got["seconds"], 2) if got["seconds"] else None})
    measured = [r for r in rows if r.get("seconds")]
    cps = round(chars_total / seconds_total, 2) if seconds_total else None
    return {
        "voice": voice, "rate": rate, "boards": len(paths), "samples": len(measured),
        "chars": chars_total, "seconds": round(seconds_total, 2), "cps": cps,
        "baseline": Config.TTS_CHARS_PER_SEC,
        "suggested": cps,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="用真实 TTS 校准口播语速（字/秒）")
    parser.add_argument("--boards", type=int, default=3, help="抽几份板书，默认 3")
    parser.add_argument("--max-segments", type=int, default=3, help="每份板最多测几段，默认 3")
    parser.add_argument("--voice", default=None, help="音色，默认取配置 TTS_VOICE")
    parser.add_argument("--rate", default=None, help="语速，如 +10%%，默认取配置 TTS_RATE")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    args = parser.parse_args()

    try:
        import edge_tts  # noqa: F401
    except ImportError:
        raise SystemExit("未安装 edge-tts：pip install edge-tts（本脚本不落音频，仅借它拿真实时长）")

    result = calibrate(args.boards, args.voice or "", args.rate or "", args.max_segments)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for row in result["rows"]:
            if row.get("error"):
                print(f"[FAIL] {row['board']} {row['slide_id']}：{row['error']}")
            else:
                print(f"  {row['board'][:24]:<26} {row['slide_id']}  {row['chars']:>4} 字"
                      f" / {row['seconds']:>5}s = {row['cps']} 字/秒")
        print(f"样本 {result['samples']} 段，合计 {result['chars']} 字 / {result['seconds']}s")
        if result["cps"]:
            print(f"实测语速 {result['cps']} 字/秒（当前估算常数 {result['baseline']}）")
            print(f"校准建议：TTS_CHARS_PER_SEC={result['cps']} 写进 .env")
    if not result["samples"]:
        sys.exit(1)


if __name__ == "__main__":
    main()

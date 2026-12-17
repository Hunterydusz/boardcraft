#!/usr/bin/env python3
"""Rhubarb 口型输出 → BoardCraft 课时帧表（lip table）。

为什么要这一层，而不是让引擎直接吃 Rhubarb 的 JSON：
  1. Rhubarb 的 JSON 是"区间表"（start/end/value），引擎需要的是"状态切换点"；
  2. 引擎里的形态键权重是 0–1 的连续量，Rhubarb 只有离散口型名；
  3. 帧表要带来源与校验信息，便于 G5 复核"这张表是不是从这条音轨生成的"。

用法：
    python rhubarb_to_lip.py --input narration_mouth.json \
                             --audio narration_5s.wav \
                             --output ../../godot4/assets/lip_narration.json

输入：Rhubarb `-f json --extendedShapes GHX` 的输出。
输出：BoardCraft 帧表 JSON：
    {
      "schema": "boardcraft.lip/0",
      "source": {"rhubarb": true, "recognizer": "phonetic",
                 "audio": "narration_5s.wav", "duration": 5.0, "stats": {...}},
      "cues": [{"time": 0.0, "shape": "X", "weight": 0.0}, ...]
    }
"""

from __future__ import annotations

import argparse
import json
import sys
import wave
from pathlib import Path

# Rhubarb 的 Preston Blair 口型集（含扩展 G/H）与 X（静默）。
# 权重约定：X 闭合为 0，其余满开为 1.0。形态键本身在 Blender 里就是"满开"形状，
# 所以这里不做幅度缩放——需要弱化某个音时应改模型或加中间形态键，而不是在这里拍数。
VALID_SHAPES = {"A", "B", "C", "D", "E", "F", "G", "H", "X"}

# 过短的区间不值得单独出帧：一帧只显示 1–2 帧画面，人眼看不到，
# 却会让形态键频繁跳变，反而显脏。合并阈值取 1 帧（24fps ≈ 0.042s）的 2 倍。
MIN_CUE_SECONDS = 0.08


def read_wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def build_cues(mouth_cues: list[dict], min_len: float) -> tuple[list[dict], dict, float]:
    """把 Rhubarb 区间表压成状态切换点，并顺手做一致性校验。

    关键点：输出必须是"形状真正发生变化"的时刻表。
    相邻两段同形合并、过短区间并入前一段，都是为了不让形态键反复跳同一形状
    （跳同一形状在画面上看不出差别，却会让切换计数与调试日志全是噪声）。
    """
    stats = {"input_cues": len(mouth_cues), "merged": 0, "dropped_unknown": 0}
    intervals: list[dict] = []

    for cue in mouth_cues:
        shape = str(cue.get("value", "")).strip()
        if shape not in VALID_SHAPES:
            stats["dropped_unknown"] += 1
            continue
        start = float(cue["start"])
        end = float(cue["end"])
        if end <= start:
            continue

        if intervals and intervals[-1]["shape"] == shape:
            intervals[-1]["end"] = end
            stats["merged"] += 1
            continue
        if end - start < min_len and intervals:
            # 太短且换了形状：并进上一段，避免 1–2 帧的闪烁
            intervals[-1]["end"] = end
            stats["merged"] += 1
            continue
        intervals.append({"start": start, "end": end, "shape": shape})

    # 合并后可能又与前面同形，再压一遍，保证相邻不同形
    final: list[dict] = []
    for it in intervals:
        if final and final[-1]["shape"] == it["shape"]:
            final[-1]["end"] = it["end"]
            stats["merged"] += 1
        else:
            final.append(it)

    cues = [
        {
            "time": round(c["start"], 3),
            "shape": c["shape"],
            "weight": 0.0 if c["shape"] == "X" else 1.0,
        }
        for c in final
    ]
    stats["output_cues"] = len(cues)
    # 有声段总长：用于判断这张表是不是"几乎全是静默"
    speaking = sum(c["end"] - c["start"] for c in final if c["shape"] != "X")
    return cues, stats, speaking


def validate(cues: list[dict], duration: float, speaking: float) -> None:
    if not cues:
        raise SystemExit("帧表为空：Rhubarb 没识别出任何口型，检查音轨是否有语音")

    times = [c["time"] for c in cues]
    if times != sorted(times):
        raise SystemExit("帧表时间非单调，拒绝写入")
    if times[0] < 0 or times[-1] > duration + 1e-6:
        raise SystemExit(f"帧表时间越界（0–{duration}s）：{times[0]}–{times[-1]}")

    shapes = {c["shape"] for c in cues}
    if len(shapes) < 3:
        # 只有 X 和一种口型，说明识别基本失败（常见于纯音、静音或错误识别器）
        raise SystemExit(f"口型种类过少（{sorted(shapes)}），疑似识别失败")

    ratio = speaking / duration
    print(f"[lip] 有效口型覆盖 {ratio:.0%}（{speaking:.2f}s / {duration:.2f}s）")
    if ratio < 0.15:
        print("[lip] 警告：覆盖过低，静音段可能过长")


def main() -> int:
    ap = argparse.ArgumentParser(description="Rhubarb JSON → BoardCraft 口型帧表")
    ap.add_argument("--input", required=True, help="Rhubarb -f json 输出")
    ap.add_argument("--audio", required=True, help="生成该帧表的音轨（用于校验时长一致）")
    ap.add_argument("--output", required=True, help="写出 BoardCraft 帧表")
    ap.add_argument("--min-cue", type=float, default=MIN_CUE_SECONDS)
    ap.add_argument(
        "--recognizer",
        default="phonetic",
        help="Rhubarb 用的识别器，写进帧表便于复核（中文必须 phonetic，pocketSphinx 只认英语）",
    )
    args = ap.parse_args()

    src = Path(args.input)
    audio = Path(args.audio)
    data = json.loads(src.read_text(encoding="utf-8"))

    mouth_cues = data.get("mouthCues") or []
    meta_duration = float((data.get("metadata") or {}).get("duration") or 0.0)
    wav_duration = read_wav_duration(audio)

    # 时长必须对得上：帧表与音轨错位是最难发现的一类 bug
    if meta_duration and abs(meta_duration - wav_duration) > 0.05:
        raise SystemExit(
            f"Rhubarb 记录时长 {meta_duration:.2f}s 与音轨 {wav_duration:.2f}s 不一致"
        )

    cues, stats, speaking = build_cues(mouth_cues, args.min_cue)
    validate(cues, wav_duration, speaking)

    out = {
        "schema": "boardcraft.lip/0",
        "source": {
            "rhubarb": True,
            "recognizer": args.recognizer,
            "audio": audio.name,
            "duration": round(wav_duration, 3),
            "stats": stats,
        },
        "cues": cues,
    }
    Path(args.output).write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[lip] 写入 {args.output}：{stats['input_cues']} 条区间 → {stats['output_cues']} 个切换点")
    return 0


if __name__ == "__main__":
    sys.exit(main())
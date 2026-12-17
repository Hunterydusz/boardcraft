#!/usr/bin/env python3
"""旁白能量包络 → 供引擎做"语音驱动的头部微动"。

为什么需要它：口型只驱动嘴，脸保持完全静止时，人一眼就看出"这是贴片在动"。
真人说话时头会随重音轻微点头、随语气左右偏，这层微动不需要昂贵的面捕，
用音频能量包络驱动就够了。

输出（`boardcraft.voice_env/0`）：
    {"schema":..., "hop_sec":0.02, "duration":5.0,
     "points":[{"t":0.0,"e":0.0}, ...]}   # e 已归一化到 0–1

用法：
    python make_voice_envelope.py --audio ../godot4/assets/narration_5s.wav \
                                  --output ../godot4/assets/voice_envelope.json
"""

from __future__ import annotations

import argparse
import json
import math
import wave
from array import array
from pathlib import Path

HOP_SEC = 0.020          # 20 ms：比 24fps 的 42ms 细，插值后足够平滑
SMOOTH_SEC = 0.060       # 平滑窗口，去掉音节内的锯齿抖动，保留重音起伏


def read_wav(path: Path) -> tuple[array, int]:
    with wave.open(str(path), "rb") as w:
        ch, sw, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise SystemExit(f"只支持 16-bit PCM：{path}")
    data = array("h")
    data.frombytes(raw)
    if ch == 1:
        return data, rate
    mono = array("h", [0]) * (len(data) // ch)
    for i in range(len(mono)):
        mono[i] = sum(data[i * ch : i * ch + ch]) // ch
    return mono, rate


def envelope(samples: array, rate: int) -> list[float]:
    hop = max(int(rate * HOP_SEC), 1)
    raw: list[float] = []
    for start in range(0, len(samples) - hop + 1, hop):
        acc = 0
        for i in range(start, start + hop):
            v = samples[i] / 32768.0
            acc += v * v
        raw.append((acc / hop) ** 0.5)

    # 平滑：滑动平均，窗长按 SMOOTH_SEC 折算
    win = max(int(round(SMOOTH_SEC / HOP_SEC)), 1)
    out: list[float] = []
    for i in range(len(raw)):
        lo = max(i - win // 2, 0)
        hi = min(i + win // 2 + 1, len(raw))
        out.append(sum(raw[lo:hi]) / (hi - lo))

    # 归一化到 95 分位，避免个别爆音把整条曲线压扁
    ordered = sorted(out)
    peak = ordered[min(int(len(ordered) * 0.95), len(ordered) - 1)] or max(out) or 1.0
    return [min(v / peak, 1.0) for v in out]


def main() -> int:
    ap = argparse.ArgumentParser(description="旁白能量包络")
    ap.add_argument("--audio", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    audio = Path(args.audio)
    if not audio.exists():
        raise SystemExit(f"音轨不存在：{audio}")
    samples, rate = read_wav(audio)
    env = envelope(samples, rate)

    out = {
        "schema": "boardcraft.voice_env/0",
        "hop_sec": HOP_SEC,
        "duration": round(len(samples) / rate, 3),
        "points": [{"t": round(i * HOP_SEC, 3), "e": round(v, 4)} for i, v in enumerate(env)],
    }
    Path(args.output).write_text(json.dumps(out, ensure_ascii=False) + "\n", encoding="utf-8")
    peak_t = max(range(len(env)), key=lambda i: env[i]) * HOP_SEC
    print(f"[env] {len(env)} 点 / {out['duration']}s → {args.output}；峰值在 {peak_t:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
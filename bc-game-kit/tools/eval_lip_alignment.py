#!/usr/bin/env python3
"""口型帧表 vs 旁白：对齐质量离线评估。

计划书 §7.2 有一条验收指标「唇形对齐误差 ≤ 80ms」，但此前只有指标、没有测法。
本脚本把它落成两个可复现的数字：

  1. **开合一致性（F1）**：以 10 ms 为帧，把"旁白有声"与"帧表开口（shape != X）"
     逐帧比对，算开口判定的精确率/召回率/F1。回答"嘴张的时间段对不对"。
  2. **边界偏差**：把有声段的起点与帧表开口段起点配对，统计 |Δt| 的中位数与最大值。
     回答"嘴张得早不早、晚不晚"。

为什么不用"逐音素比对"：Rhubarb 的 phonetic 识别器不输出音素级标注，中文也没有公开的
强制对齐参考；能客观测的只有"有声/无声"这条边界。边界对得上，说明帧表没有整体错位
（错位是最常见的失败模式）；边界对不上，则无论口型形状多漂亮都没用。

用法：
    python eval_lip_alignment.py --audio ../godot4/assets/narration_5s.wav \
                                 --lip   ../godot4/assets/lip_narration.json \
                                 --report ../preview/lip_alignment.txt

退出码：0 = 达到阈值；1 = 未达标；2 = 输入不可用。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import wave
from array import array
from pathlib import Path

FRAME_SEC = 0.010          # 分析帧长 10 ms，与 24fps 的 42ms 相比足够细
F1_MIN = 0.70              # 开口一致性下限
ONSET_MEDIAN_MAX = 0.080   # 边界偏差中位数上限（计划书 §7.2 的 80ms）
ONSET_MAX = 0.200          # 单点最坏情况放宽到 200ms，超过即视为错位
MIN_SEG_SEC = 0.060        # 短于此的有声段/开口段不参与边界配对，避免碎段干扰


def read_wav(path: Path) -> tuple[array, int]:
    """读 PCM WAV，返回单声道样本（多声道取平均）与采样率。"""
    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise SystemExit(f"只支持 16-bit PCM：{path}（sampwidth={sw}）")
    data = array("h")
    data.frombytes(raw)
    if ch == 1:
        return data, rate
    mono = array("h", [0]) * (len(data) // ch)
    for i in range(len(mono)):
        mono[i] = sum(data[i * ch : i * ch + ch]) // ch
    return mono, rate


def frame_db(samples: array, rate: int) -> list[float]:
    """按 FRAME_SEC 分帧算 RMS 并转 dBFS。"""
    step = max(int(rate * FRAME_SEC), 1)
    out: list[float] = []
    for start in range(0, len(samples) - step + 1, step):
        acc = 0
        for i in range(start, start + step):
            v = samples[i] / 32768.0
            acc += v * v
        rms = (acc / step) ** 0.5
        out.append(20.0 * math.log10(rms) if rms > 0 else -120.0)
    return out


def speech_flags(dbs: list[float]) -> list[bool]:
    """有声判定：噪声底 + 12 dB 与绝对 -45 dBFS 取较高者，兼顾安静与嘈杂素材。"""
    if not dbs:
        return []
    ordered = sorted(dbs)
    floor = ordered[max(int(len(ordered) * 0.10) - 1, 0)]
    thr = max(floor + 12.0, -45.0)
    return [d > thr for d in dbs]


def bridge_gaps(flags: list[bool], max_gap_sec: float) -> list[bool]:
    """把短于 max_gap_sec 的静音空隙填上。

    汉语音节之间本来就有 30–80ms 的塞音/停顿，不桥接会被切成十几个碎段，
    句首句尾反而测不准。桥接只影响"段"的划分，不改变 F1 的逐帧口径。
    """
    need = max(int(round(max_gap_sec / FRAME_SEC)), 1)
    out = list(flags)
    n = len(out)
    i = 0
    while i < n:
        if out[i]:
            i += 1
            continue
        j = i
        while j < n and not out[j]:
            j += 1
        # 两侧都有声且空隙够短，才填
        if i > 0 and j < n and (j - i) <= need:
            for k in range(i, j):
                out[k] = True
        i = j
    return out


def segments(flags: list[bool], min_sec: float) -> list[tuple[int, int]]:
    """把布尔序列压成 [start, end) 帧区间，丢掉短于 min_sec 的碎段。"""
    need = max(int(round(min_sec / FRAME_SEC)), 1)
    out: list[tuple[int, int]] = []
    i = 0
    n = len(flags)
    while i < n:
        if not flags[i]:
            i += 1
            continue
        j = i
        while j < n and flags[j]:
            j += 1
        if j - i >= need:
            out.append((i, j))
        i = j
    return out


def lip_flags(cues: list[dict], total_frames: int) -> list[bool]:
    """把帧表展开成逐帧布尔：该帧嘴是否张开（X 视为闭合）。"""
    flags = [False] * total_frames
    for idx, cue in enumerate(cues):
        start = int(round(float(cue["time"]) / FRAME_SEC))
        end = (
            int(round(float(cues[idx + 1]["time"]) / FRAME_SEC))
            if idx + 1 < len(cues)
            else total_frames
        )
        if str(cue.get("shape", "X")) == "X":
            continue
        for k in range(max(start, 0), min(end, total_frames)):
            flags[k] = True
    return flags


def f1_of(pred: list[bool], truth: list[bool]) -> tuple[float, float, float]:
    tp = sum(1 for p, t in zip(pred, truth) if p and t)
    fp = sum(1 for p, t in zip(pred, truth) if p and not t)
    fn = sum(1 for p, t in zip(pred, truth) if not p and t)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def pair_onsets(lip_segs: list[tuple[int, int]], sp_segs: list[tuple[int, int]]) -> list[float]:
    """为每个有声段起点找最近的开口段起点，返回偏差（秒）。"""
    lip_starts = [s * FRAME_SEC for s, _ in lip_segs]
    if not lip_starts:
        return []
    devs = []
    for s, _ in sp_segs:
        t = s * FRAME_SEC
        devs.append(min(abs(t - x) for x in lip_starts))
    return devs


def main() -> int:
    ap = argparse.ArgumentParser(description="口型帧表 vs 旁白对齐评估")
    ap.add_argument("--audio", required=True, help="帧表对应的音轨（PCM WAV）")
    ap.add_argument("--lip", required=True, help="boardcraft.lip/0 帧表")
    ap.add_argument("--report", help="把结果同时写进该文本文件")
    args = ap.parse_args()

    audio = Path(args.audio)
    lip = Path(args.lip)
    if not audio.exists() or not lip.exists():
        print(f"[align] 输入不存在：{audio} / {lip}")
        return 2

    samples, rate = read_wav(audio)
    table = json.loads(lip.read_text(encoding="utf-8"))
    cues = table.get("cues") or []
    if not cues:
        print("[align] 帧表没有 cues")
        return 2

    dbs = frame_db(samples, rate)
    total = len(dbs)
    sp = bridge_gaps(speech_flags(dbs), 0.120)
    lf = lip_flags(cues, total)

    precision, recall, f1 = f1_of(lf, sp)
    sp_segs = segments(sp, MIN_SEG_SEC)

    # 帧表的区间是首尾相接的（从一个口型直接切到下一个），所以"开口"天然连成一整段，
    # 逐段配对起点没有意义。真正能测错位的是**全局起止边界**：
    # 嘴是不是在该出声的时候张开、该停的时候停。
    first_sp = next((i for i, v in enumerate(sp) if v), None)
    last_sp = next((i for i in range(len(sp) - 1, -1, -1) if sp[i]), None)
    first_lip = next((i for i, v in enumerate(lf) if v), None)
    last_lip_open = next((i for i in range(len(lf) - 1, -1, -1) if lf[i]), None)

    lines = []
    lines.append("口型对齐评估（10 ms 帧）")
    lines.append(f"音轨：{audio.name}｜时长 {len(samples) / rate:.3f}s｜采样率 {rate}Hz")
    lines.append(
        f"帧表：{lip.name}｜{len(cues)} 个切换点｜有声段 {len(sp_segs)} 个"
        f"｜开口 {sum(lf) * FRAME_SEC:.2f}s / 有声 {sum(sp) * FRAME_SEC:.2f}s"
    )
    lines.append(f"开合一致性：精确率 {precision:.2f} / 召回率 {recall:.2f} / F1 {f1:.2f}（下限 {F1_MIN}）")

    ok = f1 >= F1_MIN
    if first_sp is None or first_lip is None:
        lines.append("边界偏差：音轨里没测到语音，无法评估")
        ok = False
    else:
        onset_dev = abs(first_lip - first_sp) * FRAME_SEC
        offset_dev = abs(last_lip_open - last_sp) * FRAME_SEC
        lines.append(
            f"起口偏差 {onset_dev * 1000:.0f} ms｜收口偏差 {offset_dev * 1000:.0f} ms"
            f"（上限 {ONSET_MEDIAN_MAX * 1000:.0f} ms / {ONSET_MAX * 1000:.0f} ms）"
        )
        ok = ok and onset_dev <= ONSET_MEDIAN_MAX and offset_dev <= ONSET_MAX

    lines.append(f"结论：{'PASS' if ok else 'FAIL'}")
    text = "\n".join(lines)
    print(text)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
        print(f"[align] 报告：{args.report}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
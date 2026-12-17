"""MP3 帧解析取时长（不依赖 ffmpeg / pydub）。

edge-tts 返回的是 MPEG-2/2.5 Layer III 的 CBR 流，按帧头算采样帧数即可得时长；
pydub 在新 Python（3.13+ 移除 audioop）与缺 ffmpeg 的环境都不可用，故自备解析。
"""

from __future__ import annotations

from typing import Dict, List

# 码率表（kbps），索引即帧头 bitrate_index；只取 Layer III
_BITRATE = {
    1: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],      # MPEG1 L3
    2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],          # MPEG2/2.5 L3
}
_SAMPLE_RATE = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}
# 每帧采样数：MPEG1 为 1152，MPEG2/2.5 为 576
_SAMPLES_PER_FRAME = {3: 1152, 2: 576, 0: 576}


def frames(data: bytes) -> List[Dict[str, int]]:
    """逐帧解析，返回 [{bitrate, sample_rate, samples, length}]；坏帧跳过。"""
    out: List[Dict[str, int]] = []
    i, n = 0, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF or (data[i + 1] & 0xE0) != 0xE0:
            i += 1
            continue
        ver = (data[i + 1] >> 3) & 0x03        # 3=MPEG1, 2=MPEG2, 0=MPEG2.5, 1=保留
        br_i = (data[i + 2] >> 4) & 0x0F
        sr_i = (data[i + 2] >> 2) & 0x03
        pad = (data[i + 2] >> 1) & 0x01
        if ver == 1 or br_i in (0, 15) or sr_i == 3:
            i += 1
            continue
        table = _BITRATE[1] if ver == 3 else _BITRATE[2]
        bitrate = table[br_i] * 1000
        sample_rate = _SAMPLE_RATE[ver][sr_i]
        samples = _SAMPLES_PER_FRAME[ver]
        length = int(samples / 8 * bitrate / sample_rate) + pad
        if length <= 4:
            i += 1
            continue
        out.append({"bitrate": bitrate, "sample_rate": sample_rate,
                    "samples": samples, "length": length})
        i += length
    return out


def duration_seconds(data: bytes) -> float:
    """整段 MP3 的播放时长（秒）；无有效帧返回 0.0。"""
    return sum(f["samples"] / f["sample_rate"] for f in frames(data))

"""环节下游：TTS 口播脚本 → 真实配音音轨 + 字幕 + 时长回写。

输入 ``tts/<slug>.tts.json``（由 ``tts_script.py`` 生成），产出：
- ``tts/<slug>/seg_<slide_id>.mp3``：逐段配音；
- ``tts/<slug>/voice.mp3``：按段后停顿拼接的主音轨；
- ``tts/<slug>/<slug>.srt``：带时间轴字幕；
- 回写每段 ``voice_duration_ms / start_ms / end_ms / voice_status``，供 Manim 音画对齐与最终合成。

引擎默认 ``edge_tts``（中文音色可配）；服务不可达时降级为按字数估算时长的静音占位轨，
``voice_status=pending_voice``，不阻塞渲染与合成。仅做音频编排，不绑定单一 TTS 厂商。

字幕时间轴来自 **TTS 返回的分段边界**（中文音色回 ``SentenceBoundary``、英文回 ``WordBoundary``，
均为 100ns 单位），落盘为 ``tts/<slug>/timings.json``；只有边界缺失（降级估算段、无边界音色）时
才退回“按字数比例铺满该段时长”。边界只给到句级，句内多条字幕仍在**该句真实起止**内按字数分配，
因此停顿位置是实测的，不是整段平均。

音轨拼接不依赖 pydub / ffmpeg：段 mp3 按字节拼接，停顿用同格式（MPEG-2 L3 / 24kHz / 48kbps）
静音帧补齐，时长一律由 ``mp3_duration`` 解析帧头得出（合成成功即写实测毫秒，不是估算）。

用法：
    python scripts/tts_voice.py --tts tts/revenue.tts.json
    python scripts/tts_voice.py --board boards/revenue.json --voice zh-CN-YunxiNeural
    python scripts/tts_voice.py --tts tts/revenue.tts.json --no-audio   # 仅估算时长 + 字幕
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
import mp3_duration
from config import Config

TTS_DIR = common.ROOT / "tts"

# 中文估算语速兜底：默认 4.5 字/秒（edge 晓晓默认语速量级），可用 TTS_CHARS_PER_SEC 校准
_CHARS_PER_SECOND = Config.TTS_CHARS_PER_SEC
_MIN_SEGMENT_MS = 1500


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "tts"


def _estimate_ms(text: str) -> int:
    """无 TTS 服务时按字数估算段时长，给下限兜底。"""
    chars = len(re.sub(r"\s", "", text))
    return max(_MIN_SEGMENT_MS, int(chars / _CHARS_PER_SECOND * 1000))


def _srt_timestamp(ms: int) -> str:
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, mm = divmod(rem, 1_000)
    return f"{h:02d}:{m:02d}:{s:02d},{mm:03d}"


def _wrap_subtitle(text: str, width: int = 20, max_lines: int = 2) -> str:
    """字幕折行：按字符数换行（中文按 1 计），超出行数上限时截断加省略号。

    字幕单行过长会被 ffmpeg 字幕滤镜撑出画幅，必须在 SRT 里先折好。
    """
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
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + "…"
    return "\n".join(lines)


def _pack_cues(text: str, limit: int = 40) -> List[str]:
    """把一段口播按标点切成若干条字幕，每条不超过 limit 字（避免截断丢内容）。"""
    text = (text or "").strip()
    if not text:
        return []
    pieces = re.findall(r"[^。；！？，,]*[。；！？，,]?", text)
    cues: List[str] = []
    cur = ""
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if len(cur) + len(piece) <= limit:
            cur += piece
            continue
        if cur:
            cues.append(cur)
        cur = piece
    if cur:
        cues.append(cur)
    # 单条仍超限（长句无标点）时硬切
    out: List[str] = []
    for cue in cues:
        while len(cue) > limit:
            out.append(cue[:limit])
            cue = cue[limit:]
        if cue:
            out.append(cue)
    # 尾部过短的碎条（如只剩「利润。」）并回上一条，避免屏幕上闪一个孤立短句
    if len(out) > 1 and len(out[-1]) < 8:
        out[-2] += out[-1]
        out.pop()
    return out


# 发音字符：字幕配时按“会读出来的字符”计，标点与空白不参与时长分配
_NON_SPEAK = re.compile(r"[\s，。、；：！？,.;:!?\"'“”‘’（）()《》〈〉—…\-~·]+")


def _speakable(text: str) -> str:
    return _NON_SPEAK.sub("", text or "")


def _boundary_spans(narration: str, boundaries: List[Dict[str, Any]]) -> List[Dict[str, int]]:
    """把 TTS 边界（句级 / 词级）对回本段口播，得到「字符区间 ↔ 毫秒区间」锚点。

    边界文本是引擎实际念出的片段，可能缺标点、与原文略有差异，因此按顺序在
    “可发音字符流”里查找；对不上的边界直接跳过，不猜时间、不外推。
    """
    speech = _speakable(narration)
    spans: List[Dict[str, int]] = []
    cursor = 0
    for item in boundaries or []:
        piece = _speakable(item.get("text") or "")
        if not piece:
            continue
        start_ch = speech.find(piece, cursor)
        if start_ch < 0:
            continue
        end_ch = start_ch + len(piece)
        start_ms = int(item.get("start_ms") or 0)
        end_ms = int(item.get("end_ms") or 0)
        if end_ms <= start_ms:
            continue
        spans.append({"cs": start_ch, "ce": end_ch, "start": start_ms, "end": end_ms})
        cursor = end_ch
    return spans


def _speak_positions(text: str) -> List[int]:
    """可发音字符在原文里的下标，用于把字符区间映射回带标点的原文。"""
    return [i for i, ch in enumerate(text or "") if not _NON_SPEAK.fullmatch(ch)]


def _sentence_cues(text: str, spans: List[Dict[str, int]]) -> List[tuple]:
    """按 TTS 句边界切字幕，返回 ``[(cue_text, span_index)]``（-1 = 无锚点兜底块）。

    一条字幕不跨句，句内再按标点/字数切——这样每条字幕都落在某个实测句区间内，
    配时才真是实测的。切完若与原文可发音字符对不齐（边界文本与原文有出入），
    调用方会退回整段切条，不硬凑。
    """
    pos = _speak_positions(text)
    items: List[tuple] = []
    cursor_ch = 0
    for si, span in enumerate(spans):
        cs = max(0, min(span["cs"], len(pos)))
        ce = max(cs, min(span["ce"], len(pos)))
        if cs > cursor_ch:                     # 两条边界之间的空档：无锚点块
            a = pos[cursor_ch] if cursor_ch < len(pos) else len(text)
            b = pos[cs] if cs < len(pos) else len(text)
            items.extend((cue, -1) for cue in _pack_cues(text[a:b]))
        if ce <= cs:
            continue
        a = pos[cs]
        b = pos[ce - 1] + 1
        while b < len(text) and _NON_SPEAK.fullmatch(text[b]):   # 把句末标点带上
            b += 1
        items.extend((cue, si) for cue in _pack_cues(text[a:b]))
        cursor_ch = ce
    if cursor_ch < len(pos):
        items.extend((cue, -1) for cue in _pack_cues(text[pos[cursor_ch]:]))
    return items


def _item_times(items: List[tuple], spans: List[Dict[str, int]],
                seg_start: int, seg_end: int) -> List[tuple]:
    """每条字幕的绝对毫秒区间：句内按字数在该句实测起止内分配，无锚点块按全段比例。

    结尾统一单调化并夹在段内，保证 SRT 时间轴不倒流、不越出该段音频。
    """
    total = max(1, sum(len(_speakable(cue)) for cue, _ in items))
    span_ms = max(1, seg_end - seg_start)
    counts: Dict[int, int] = {}
    for _, si in items:
        counts[si] = counts.get(si, 0) + 1
    seen: Dict[int, int] = {}

    times: List[tuple] = []
    cursor_ch = 0
    group_cursor: Dict[int, int] = {}
    for cue, si in items:
        n = len(_speakable(cue))
        if 0 <= si < len(spans):
            span = spans[si]
            width = max(1, span["ce"] - span["cs"])
            start = group_cursor.get(si, span["start"])
            seen[si] = seen.get(si, 0) + 1
            if seen[si] == counts.get(si, 1):
                stop = span["end"]          # 该句最后一条字幕收到句末，不留尾巴
            else:
                stop = start + int((span["end"] - span["start"]) * n / width)
            times.append((start, stop))
            group_cursor[si] = stop
        else:
            times.append((seg_start + int(span_ms * cursor_ch / total),
                          seg_start + int(span_ms * (cursor_ch + n) / total)))
        cursor_ch += n

    fixed: List[tuple] = []
    cursor = seg_start
    for a, b in times:
        a = max(int(a), cursor)
        b = max(int(b), a + 300)
        if b > seg_end:                     # 段尾兜底：宁可压缩最后一条，也不越出音轨
            b = seg_end
            if b - a < 300:
                a = max(seg_start, b - 300)
        fixed.append((a, b))
        cursor = b
    return fixed


def _build_srt(segments: List[Dict[str, Any]],
               timings: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> str:
    """生成 SRT：该段有 TTS 边界就用实测锚点，否则按字数比例铺满整段。

    边界（中文句级 / 英文词级）来自 TTS 返回的时间戳，落盘在 ``timings.json``；
    只有降级估算段才退回“整段按字数平均”，此时停顿位置属于估算而非实测。
    """
    lines: List[str] = []
    idx = 1
    for seg in segments:
        text = (seg.get("narration") or "").strip()
        if not text:
            continue
        start = int(seg.get("start_ms") or 0)
        end = int(seg.get("end_ms") or (start + len(text) / 4.22 * 1000))
        dur = max(1, end - start)          # 该段音频时长（边界时间是段内相对值）
        spans = _boundary_spans(text, (timings or {}).get(seg.get("slide_id") or "", []))
        # 边界跑到音频长度之外 = 数据不可信，整段退回比例，不拿错锚点凑时间
        spans = [s for s in spans if s["start"] < dur and s["end"] <= dur + 120]
        items = _sentence_cues(text, spans) if spans else []
        # 只有“句切分刚好覆盖整段原文”才用实测锚点，否则退回整段比例，不硬凑
        if items and _speakable("".join(cue for cue, _ in items)) == _speakable(text):
            cues = [cue for cue, _ in items]
            # 段内相对分配，再统一加回该段在整轨上的起点
            slots = [(start + a, start + b) for a, b in _item_times(items, spans, 0, dur)]
        else:
            cues = _pack_cues(text)
            if not cues:
                continue
            span = max(1, end - start)
            total = sum(len(c) for c in cues)
            slots = []
            cursor = start
            for i, cue in enumerate(cues):
                dur = span if i == len(cues) - 1 else int(span * len(cue) / total)
                stop = min(end, cursor + max(600, dur))
                slots.append((cursor, stop))
                cursor = stop
        for cue, (cue_start, cue_stop) in zip(cues, slots):
            lines.append(str(idx))
            lines.append(f"{_srt_timestamp(cue_start)} --> {_srt_timestamp(cue_stop)}")
            lines.append(_wrap_subtitle(cue))
            lines.append("")
            idx += 1
    return "\n".join(lines)


async def _synthesize(text: str, voice: str, rate: str, out_path: Path) -> List[Dict[str, Any]]:
    """合成一段配音，并返回引擎给出的时间戳边界（100ns 单位换算成毫秒）。

    ``save()`` 只落音频、把时间戳丢掉，所以这里走 ``stream()``：音频块按序写盘
    （字节与 ``save()`` 一致），边界块转成 ``{text, start_ms, end_ms}``。中文音色
    回 ``SentenceBoundary``、英文回 ``WordBoundary``，两种都收。
    """
    import edge_tts  # 延迟导入，未装时走降级

    communicate = edge_tts.Communicate(text, voice, rate=rate)
    audio = bytearray()
    boundaries: List[Dict[str, Any]] = []
    async for chunk in communicate.stream():
        kind = chunk.get("type")
        if kind == "audio":
            audio += chunk["data"]
        elif kind in ("WordBoundary", "SentenceBoundary"):
            offset = int(chunk.get("offset") or 0)
            duration = int(chunk.get("duration") or 0)
            boundaries.append({
                "text": chunk.get("text") or "",
                "start_ms": offset // 10_000,
                "end_ms": (offset + duration) // 10_000,
            })
    if not audio:
        raise RuntimeError("合成结果里没有音频数据")
    Path(out_path).write_bytes(bytes(audio))
    return boundaries


# 静音帧：MPEG-2 Layer III / 24kHz / 48kbps / 单声道，144 字节 = 576 采样 = 24ms，
# 与 edge-tts 输出同格式同参数，字节级拼接后仍是合法 CBR 流，不需要 pydub / ffmpeg。
_SILENT_FRAME = bytes([0xFF, 0xF3, 0x64, 0x00]) + b"\x00" * 140
_SILENT_FRAME_MS = 24


def _silence_ms(ms: int) -> bytes:
    """生成指定时长的静音 MP3 帧（按 24ms 量化，向下取整）。"""
    return _SILENT_FRAME * max(0, int(ms) // _SILENT_FRAME_MS)


def _load_timings(path: Path) -> Dict[str, List[Dict[str, Any]]]:
    """读 timings.json 的 per-slide 边界；缺失或损坏按“无实测边界”处理。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    segments = data.get("segments")
    return segments if isinstance(segments, dict) else {}


def _resolve_tts_path(args: argparse.Namespace) -> Path:
    if args.tts:
        p = Path(args.tts)
        return p if p.is_absolute() else common.ROOT / p
    # --board：按板标题在 tts/ 下匹配对应 .tts.json
    board_path = Path(args.board)
    if not board_path.is_absolute():
        board_path = common.ROOT / board_path
    board = json.loads(board_path.read_text(encoding="utf-8"))
    title = board.get("meta", {}).get("title", board_path.stem)
    candidate = TTS_DIR / f"{_slug(title)}.tts.json"
    if candidate.exists():
        return candidate
    matches = list(TTS_DIR.glob("*.tts.json"))
    if len(matches) == 1:
        return matches[0]
    raise SystemExit(f"未找到对应 TTS 脚本，请用 --tts 指定；候选：{[m.name for m in matches]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="板书口播脚本 → 配音音轨 + 字幕 + 时长回写")
    parser.add_argument("--tts", help="tts/<slug>.tts.json 路径")
    parser.add_argument("--board", help="板书 JSON 路径（自动匹配对应 TTS 脚本）")
    parser.add_argument("--voice", default=Config.TTS_VOICE, help=f"TTS 音色，默认 {Config.TTS_VOICE}")
    parser.add_argument("--rate", default=Config.TTS_RATE, help="语速，如 +10%% / -5%%")
    parser.add_argument("--no-audio", action="store_true", help="不合成音频，仅估算时长并生成字幕")
    parser.add_argument("--srt-only", action="store_true",
                        help="只按已有 time軸 重写字幕（不重合成、不动 JSON 时长）")
    args = parser.parse_args()

    if not args.tts and not args.board:
        parser.error("需提供 --tts 或 --board")

    tts_path = _resolve_tts_path(args)
    data: Dict[str, Any] = json.loads(tts_path.read_text(encoding="utf-8"))
    meta = data.get("meta", {})
    slug = _slug(meta.get("board_title", tts_path.stem))
    seg_dir = TTS_DIR / slug

    if args.srt_only:
        seg_dir.mkdir(parents=True, exist_ok=True)
        timings = _load_timings(seg_dir / "timings.json")
        srt = _build_srt(data.get("segments", []), timings)
        out_srt = seg_dir / f"{slug}.srt"
        out_srt.write_text(srt, encoding="utf-8")
        n = sum(len(_pack_cues(s.get("narration") or "")) for s in data.get("segments", []))
        basis = f"TTS 实测边界 {len(timings)} 段" if timings else "估算比例，无实测边界"
        print(f"字幕已重写：{common.rel_posix(out_srt)}（{n} 条，每条 ≤44 字 / 2 行；{basis}）")
        return

    seg_dir.mkdir(parents=True, exist_ok=True)

    make_audio = not args.no_audio
    parts: List[bytes] = []

    cursor_ms = 0
    synthesized = 0
    pending = 0
    timed = 0
    timings: Dict[str, List[Dict[str, Any]]] = {}
    for seg in data.get("segments", []):
        text = (seg.get("narration") or "").strip()
        pause_ms = int(seg.get("pause_after") or 0) * 1000
        boundaries: List[Dict[str, Any]] = []

        if not text:
            dur = 0
            seg["voice_status"] = "empty"
        elif make_audio:
            seg_path = seg_dir / f"seg_{seg['slide_id']}.mp3"
            try:
                boundaries = list(
                    asyncio.run(_synthesize(text, args.voice, args.rate, seg_path)) or []
                )
                raw = seg_path.read_bytes()
                measured = int(round(mp3_duration.duration_seconds(raw) * 1000))
                if measured <= 0:
                    raise RuntimeError("合成结果里没有可解析的 MP3 帧")
                dur = measured
                parts.append(raw)
                seg["voice_status"] = "synthesized"
                seg["voice_engine"] = "edge_tts"
                synthesized += 1
            except Exception as exc:  # 网络 / 引擎不可用 → 降级估算静音
                dur = _estimate_ms(text)
                parts.append(_silence_ms(dur))
                seg["voice_status"] = "pending_voice"
                seg["voice_error"] = str(exc)[:200]
                pending += 1
                boundaries = []
        else:
            dur = _estimate_ms(text)
            parts.append(_silence_ms(dur))
            seg["voice_status"] = "estimated"
            pending += 1

        if boundaries:
            timings[seg["slide_id"]] = boundaries
            seg["timing_source"] = "tts_boundary"
            seg["boundary_count"] = len(boundaries)
            timed += 1
        else:
            seg["timing_source"] = "estimated" if seg.get("voice_status") != "synthesized" else "none"
            seg["boundary_count"] = 0

        seg["voice_duration_ms"] = dur
        seg["start_ms"] = cursor_ms
        seg["end_ms"] = cursor_ms + dur
        cursor_ms += dur + pause_ms
        if pause_ms:
            parts.append(_silence_ms(pause_ms))

    track_ms = int(round(mp3_duration.duration_seconds(b"".join(parts)) * 1000)) if parts else 0
    if parts:
        (seg_dir / "voice.mp3").write_bytes(b"".join(parts))

    # 时间戳边界落盘：字幕重排（--srt-only）与成片核对都从这里取，不必重新合成
    if timings:
        (seg_dir / "timings.json").write_text(
            json.dumps({
                "schema": "boardcraft-tts-timings/v1",
                "voice": args.voice,
                "source": "edge_tts_boundary",
                "segments": timings,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
    elif (seg_dir / "timings.json").exists():
        (seg_dir / "timings.json").unlink()

    srt = _build_srt(data["segments"], timings)
    (seg_dir / f"{slug}.srt").write_text(srt, encoding="utf-8")

    # 回写时长与状态到 TTS JSON
    data["meta"]["voice"] = args.voice
    data["meta"]["audio_status"] = "synthesized" if pending == 0 and synthesized else (
        "pending_voice" if pending else "none"
    )
    data["meta"]["voice_duration_ms"] = cursor_ms          # 时间轴（含停顿）
    data["meta"]["track_ms"] = track_ms                    # 音轨实际（静音按 24ms 量化）
    data["meta"]["synthesized_segments"] = synthesized      # 真合成段数（0 = 全为占位/估算）
    data["meta"]["timed_segments"] = timed                  # 带 TTS 时间戳边界的段数
    data["meta"]["timing_source"] = "tts_boundary" if timed else "proportional"
    tts_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    total_s = cursor_ms / 1000
    print(f"配音产物：{common.rel_posix(seg_dir)}")
    print(f"  段数 {len(data['segments'])} | 合成 {synthesized} | 占位/估算 {pending} | 时间轴 {total_s:.1f}s")
    if parts:
        print(f"  音轨 {common.rel_posix(seg_dir / 'voice.mp3')}（实际 {track_ms / 1000:.1f}s，"
              f"含静音补齐 {abs(track_ms - total_s * 1000) / 1000:.1f}s）")
    else:
        print("  音轨 （未生成）")
    print(f"  字幕 {common.rel_posix(seg_dir / f'{slug}.srt')}"
          f"（{'TTS 实测边界 ' + str(timed) + ' 段' if timed else '估算比例，无实测边界'}）")


if __name__ == "__main__":
    main()


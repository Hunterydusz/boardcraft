"""环节⑤前置：板书 JSON → TTS 口播脚本拆分器。

把一份板书 JSON 的各画板拆成可交付 TTS 引擎的口播片段：
- 每段对应一个 slide，含主讲稿（speaker_notes 优先，缺失时由要点串联）、
  字幕要点、易错提示、停顿标记 ``[Pause:Ns]``；
- 输出结构化 ``tts/<slug>.tts.json``（供 TTS / 字幕流水线消费）
  与可读 ``tts/<slug>.tts.md``（带时序标记的口播稿）。

仅做文本拆分与编排，不调用语音合成；角色 / 音效槽位预留，默认 ``default`` 音色。

用法：
    python scripts/tts_script.py --board boards/revenue.json
    python scripts/tts_script.py --board boards/revenue.json --voice audiobook
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List

import common
import config

TTS_DIR = common.ROOT / "tts"

ORDINAL = ["第一", "第二", "第三", "第四", "第五", "第六", "第七", "第八"]

# 单段口播字数上限：超出按要点逐条收束，细则留在板书/字幕，避免单板口播过长。
NARRATION_MAX = 120
# 编排元提示语：出现在 speaker_notes 里时属于给生成器的顺序建议，不直接当口播朗读。
META_NOTE_MARKERS = ("讲解顺序", "板书主干", "板书生成", "建议先", "先讲", "再讲", "讲解顺序建议")


def _slug(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
    return cleaned.strip("-")[:40] or "board"


def _is_meta_note(note: str) -> bool:
    """speaker_notes 是否为编排元提示（顺序/结构建议），而非可朗读的讲解稿。"""
    return any(m in note for m in META_NOTE_MARKERS)


# 教案式讲稿的特征：编号条目 + 讲课动作词（“引出…讲…收尾讲…”），是给老师的
# 顺序提示，逐字朗读出来像教案而不像口播。
PLAN_VERBS = ("引出", "讲一下", "先讲", "再讲", "收尾", "板书", "强调", "串讲", "过渡", "小结")


def _is_plan_note(note: str) -> bool:
    """speaker_notes 是否为“编号 + 讲课动作词”的教案提纲（2 条以上编号且命中 2 个动作词）。

    ``板书以…为主线：先列…再列…最后…`` 这类板书结构说明同样算提纲，不当口播朗读。
    """
    if "板书" in note and sum(1 for v in PLAN_VERBS if v in note) >= 1 and \
            sum(1 for w in ("先", "再", "最后", "顺序", "展开") if w in note) >= 2:
        return True
    if len(re.findall(r"(?:^|\s)\d+[.、]", note)) < 2:
        return False
    return sum(1 for v in PLAN_VERBS if v in note) >= 2


def _lead_topic(text: str) -> str:
    """提取要点主题主干：冒号/破折号前提取并去括号细则；过短返回空串交回退。"""
    head = re.split(r"[：:—–-]", text, maxsplit=1)[0]
    head = re.sub(r"（.*?）|\(.*?\)", "", head).strip(" ，,；;：:")
    return head if len(head) >= 4 else ""


def _bullet_sentence(text: str, index: int) -> str:
    prefix = ORDINAL[index] if index < len(ORDINAL) else f"第{index + 1}"
    topic = _lead_topic(text) or text
    return f"{prefix}，{topic.rstrip('。')}。"


def _trim_narration(parts: List[str], limit: int) -> str:
    """按序数句逐条拼装，超上限即停并以「等要点」收束，保证单段口播可控时长。"""
    out = ""
    for p in parts:
        if len(out) + len(p) > limit and out:
            return out.rstrip("。") + "等要点。"
        out += p
    return out


CAUTION_LEADS = ["需要注意，", "另外，", "此外，", "还需留意，", "同时提醒，", "最后注意，"]


def _compose_narration(slide: Dict[str, Any]) -> tuple[str, List[str]]:
    """返回 (主讲稿, 字幕要点列表)。主讲稿优先 speaker_notes，缺失时由要点串联。"""
    elements = slide.get("elements", [])
    bullets = [e["text"] for e in elements if e.get("type") == "bullet" and e.get("text")]
    callouts = [e["text"] for e in elements if e.get("type") == "callout" and e.get("text")]

    note = (slide.get("speaker_notes") or "").strip()
    # 通用易错引导句不与易错点口播重复叠加；编排元提示回退到要点主干，不整段朗读。
    generic_caution = any(k in note for k in ("注意以下易错", "注意以下"))
    if note and not generic_caution and not _is_meta_note(note) and not _is_plan_note(note):
        narration = note
    elif bullets:
        narration = _trim_narration(
            [_bullet_sentence(b, i) for i, b in enumerate(bullets)], NARRATION_MAX
        )
    else:
        narration = ""

    if callouts:
        parts: List[str] = []
        for i, c in enumerate(callouts):
            lead = CAUTION_LEADS[i] if i < len(CAUTION_LEADS) else "另外，"
            topic = _lead_topic(c) or c
            parts.append(f"{lead}{topic.rstrip('。')}。")
        caution = _trim_narration(parts, NARRATION_MAX)
        narration = f"{narration.rstrip('。')}。{caution}" if narration else caution

    cues = [f"[要点] {b}" for b in bullets] + [f"[易错] {c}" for c in callouts]
    return narration.strip(), cues


def _spoken_chars(narration: str) -> int:
    """可朗读字数：去掉停顿标记与空白（与 audit --timing 同口径）。"""
    return len(re.sub(r"\[Pause[^\]]*\]|\s", "", narration or ""))


def _est_ms(narration: str) -> int:
    """按 Config.TTS_CHARS_PER_SEC（edge 晓晓实测 4.22 字/秒）估算朗读耗时。"""
    rate = config.Config.TTS_CHARS_PER_SEC
    return int(round(_spoken_chars(narration) / rate * 1000))


def build_segments(board: Dict[str, Any]) -> List[Dict[str, Any]]:
    segments: List[Dict[str, Any]] = []
    for slide in board.get("slides", []):
        narration, cues = _compose_narration(slide)
        pause = slide.get("pause_after")
        marks = [f"[Pause:{pause}s]"] if pause else []
        segments.append(
            {
                "slide_id": slide.get("slide_id", ""),
                "title": slide.get("title", ""),
                "narration": narration,
                "cues": cues,
                "pause_after": pause,
                "tts_marks": marks,
                # 估算耗时（毫秒）：真配音后由 tts_voice 覆盖为 voice_duration_ms
                "est_ms": _est_ms(narration),
            }
        )
    return segments


def render_markdown(board: Dict[str, Any], segments: List[Dict[str, Any]], voice: str) -> str:
    meta = board.get("meta", {})
    lines = [
        f"# {meta.get('title', '未命名课件')} 口播脚本",
        "",
        f"- 音色：`{voice}`　溯源卡片：{', '.join(meta.get('source_card_ids', []))}",
        "",
    ]
    for seg in segments:
        lines += [
            f"## {seg['slide_id']}　{seg['title']}",
            "",
            seg["narration"],
            "",
        ]
        for cue in seg["cues"]:
            lines.append(f"- {cue}")
        if seg["tts_marks"]:
            lines += ["", f"> 停顿：{' '.join(seg['tts_marks'])}"]
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="板书 JSON → TTS 口播脚本拆分")
    parser.add_argument("--board", required=True, help="板书 JSON 路径")
    parser.add_argument("--voice", default="default", help="预留音色标识，默认 default")
    parser.add_argument("--out", help="输出 JSON 路径（默认 tts/<slug>.tts.json）")
    parser.add_argument("--est-only", action="store_true",
                        help="只补写估算字段（est_ms / chars_per_sec / est_duration_ms），"
                             "保留已有配音结果，供已真配音的板同步口径")
    args = parser.parse_args()

    board_path = Path(args.board)
    board = json.loads(board_path.read_text(encoding="utf-8"))
    meta = board.get("meta", {})
    segments = build_segments(board)

    TTS_DIR.mkdir(parents=True, exist_ok=True)
    slug = _slug(meta.get("title", Path(args.board).stem))
    out_json = Path(args.out) if args.out else TTS_DIR / f"{slug}.tts.json"
    if not out_json.is_absolute():
        out_json = common.ROOT / out_json
    out_md = out_json.with_suffix(".md")

    total_pause = sum(s.get("pause_after") or 0 for s in segments)
    est_ms = sum(int(s.get("est_ms") or 0) for s in segments) + total_pause * 1000
    payload = {
        "meta": {
            "board_title": meta.get("title", ""),
            "source_card_ids": meta.get("source_card_ids", []),
            "source_ids": meta.get("source_ids", []),
            "voice": args.voice,
            "created": common.today(),
            "version": "v0.2",
            # 出处：脚本由哪份板书、哪一版板书生成，供 audit --artifacts 判“口播过期”
            "board": common.rel_posix(board_path),
            "board_sha256": common.sha256_of(board_path),
            # 口径：估算值及其语速常数；真配音后 tts_voice 改写 status/实测毫秒
            "audio_status": "estimated",
            "chars_per_sec": config.Config.TTS_CHARS_PER_SEC,
            "spoken_chars": sum(_spoken_chars(s["narration"]) for s in segments),
            "est_duration_ms": est_ms,
        },
        "segments": segments,
    }
    if args.est_only and out_json.is_file():
        existing = json.loads(out_json.read_text(encoding="utf-8"))
        by_id = {s.get("slide_id"): s for s in existing.get("segments") or []}
        for seg in segments:                     # 只补估算字段，配音结果原样保留
            target = by_id.get(seg["slide_id"])
            if target is not None:
                target["est_ms"] = seg["est_ms"]
        existing["meta"].update({k: payload["meta"][k] for k in
                                 ("chars_per_sec", "spoken_chars", "est_duration_ms", "version")})
        out_json.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已补估算字段（保留配音结果）：{common.rel_posix(out_json)}"
              f" | {est_ms / 60000:.1f} 分钟 @ {payload['meta']['chars_per_sec']} 字/秒")
        return
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_markdown(board, segments, args.voice), encoding="utf-8")

    print(f"TTS 脚本已生成：{common.rel_posix(out_json)}")
    print(f"  口播段 {len(segments)} | 累计停顿 {total_pause}s | 文稿 {common.rel_posix(out_md)}")
    print(f"  估算时长 {est_ms / 60000:.1f} 分钟"
          f"（{payload['meta']['spoken_chars']} 字 ÷ {payload['meta']['chars_per_sec']} 字/秒"
          f" + 停顿 {total_pause}s）")


if __name__ == "__main__":
    main()

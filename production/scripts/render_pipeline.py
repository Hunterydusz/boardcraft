"""下游成片编排：板书 JSON → 口播脚本 → 配音 → 对齐渲染 → 视觉检查 → 最终合成，一条龙串联。

复用 board_gen / tts_script / manim_render 的模块函数；配音、检查、合成以子进程调用对应 CLI：
- 输入：`--topic <主题词>` 或 `--card <card_id>` 走 RAG 生成板书；`--board <path>` 直接用既有板书；
- 阶段：
  1. 板书 JSON（boards/<slug>.json）
  2. TTS 口播脚本（tts/<slug>.tts.json + .md）
  3. 配音合成（tts/<slug>/voice.mp3 + SRT，回写每段口播时长）
  4. 对齐渲染（manim 场景按配音时长停留，出 mp4）
  5. 视觉检查（manifests/visual-report.json）
  6. 最终合成（exports/<slug>.mp4：视频 + 配音 + 字幕）

用法：
    # 仅生成板书 + 脚本 + 骨架
    python scripts/render_pipeline.py --topic "收入确认五步法"
    # 配音 + 渲染 + 检查 + 最终出片
    python scripts/render_pipeline.py --card CARD-TOP-0080 --final
    python scripts/render_pipeline.py --board boards/revenue.json --final --no-subtitles
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import board_gen
import board_video
import common
import deps
import manim_render
import tts_script
from config import Config

BOARDS_DIR = common.ROOT / "boards"
TTS_DIR = common.ROOT / "tts"
MANIM_DIR = common.ROOT / "manim"
SCRIPTS_DIR = common.ROOT / "scripts"


def _load_known() -> tuple[set, set]:
    manifest = common.load_json(common.CARD_MANIFEST)
    known_cards = {c["card_id"] for c in manifest["cards"]}
    source_manifest = common.load_json(common.SOURCE_MANIFEST)
    known_sources = {s["source_id"] for s in source_manifest["sources"]}
    return known_cards, known_sources


def resolve_board(args: argparse.Namespace) -> tuple[Dict[str, Any], Path, List[str]]:
    """返回 (board 字典, board 文件路径, lint 问题列表)。--board 直接读；否则生成并落盘。"""
    if args.board:
        path = Path(args.board)
        if not path.is_absolute():
            path = common.ROOT / path
        board = json.loads(path.read_text(encoding="utf-8"))
        known_cards, known_sources = _load_known()
        issues = board_gen.lint_board(board, known_cards, known_sources)
        return board, path, issues

    if args.card:
        loaded = board_gen._load_card(args.card)
        if not loaded:
            raise SystemExit(f"未找到卡片 {args.card}")
        source_cards = [loaded]
        topic = loaded["meta"].get("title", args.card)
    elif args.topic:
        source_cards = board_gen._retrieve_cards(args.topic, args.top_k)
        topic = args.topic
    else:
        raise SystemExit("需提供 --topic、--card 或 --board")

    board = board_gen.build_board(source_cards, topic)
    known_cards, known_sources = _load_known()
    issues = board_gen.lint_board(board, known_cards, known_sources)
    if issues:
        print("契约问题：")
        for i in issues:
            print(f"  - {i}")

    BOARDS_DIR.mkdir(parents=True, exist_ok=True)
    slug = board_gen._slug(board["meta"]["title"])
    out = BOARDS_DIR / f"{slug}.json"
    out.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"板书已生成：{common.rel_posix(out)}")
    return board, out, issues


def write_tts(board: Dict[str, Any], voice: str) -> Path:
    meta = board.get("meta", {})
    segments = tts_script.build_segments(board)
    slug = tts_script._slug(meta.get("title", "board"))
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    out_json = TTS_DIR / f"{slug}.tts.json"
    out_md = out_json.with_suffix(".md")
    payload = {
        "meta": {
            "board_title": meta.get("title", ""),
            "source_card_ids": meta.get("source_card_ids", []),
            "source_ids": meta.get("source_ids", []),
            "voice": voice,
            "created": common.today(),
            "version": "v0.1",
        },
        "segments": segments,
    }
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(tts_script.render_markdown(board, segments, voice), encoding="utf-8")
    total_pause = sum(s.get("pause_after") or 0 for s in segments)
    print(f"TTS 脚本：{common.rel_posix(out_json)}（口播段 {len(segments)}，累计停顿 {total_pause}s）")
    return out_json


def _run(script: str, argv: List[str]) -> None:
    """以子进程调用 scripts/ 下的 CLI，统一在项目根目录执行。"""
    cmd = [sys.executable, str(SCRIPTS_DIR / script), *argv]
    print("  $", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=common.ROOT)


def synthesize_voice(tts_json: Path, voice: str, rate: str, no_audio: bool) -> None:
    argv = ["--tts", str(tts_json), "--voice", voice, "--rate", rate]
    if no_audio:
        argv.append("--no-audio")
    print("配音合成：")
    _run("tts_voice.py", argv)


def write_manim(board: Dict[str, Any], tts_json: Path, render: bool) -> Path:
    meta = board.get("meta", {})
    slug = manim_render._slug(meta.get("title", "board"))
    scene_class = "BoardScene"
    # 先把配音口播时长注入板书，场景据此对齐停留；无配音时长则回退 pause_after。
    attached = manim_render._attach_voice_timing(board, tts_json)
    audit = manim_render.audit_board(board)
    MANIM_DIR.mkdir(parents=True, exist_ok=True)
    scene_path = MANIM_DIR / f"{slug}.py"
    scene_path.write_text(
        manim_render.build_scene_script(board, slug, scene_class), encoding="utf-8"
    )
    print(
        f"Manim 骨架：{common.rel_posix(scene_path)}"
        f"（实景 {len(audit['renderable'])} | 占位 {len(audit['placeholder'])} | 未识别 {len(audit['unknown'])}）"
    )
    if attached:
        print(f"  音画对齐：{attached} 板已按配音时长停留")
    if audit["unknown"]:
        print("  未识别元素:", ", ".join(audit["unknown"]))

    manim_installed = manim_render.manim_available()
    if render and manim_installed:
        out_dir = MANIM_DIR / slug
        cmd = [sys.executable, "-m", "manim", "render", str(scene_path), scene_class, "-ql", "--media_dir", str(out_dir)]
        print("  渲染命令:", " ".join(cmd))
        subprocess.run(cmd, check=True, cwd=common.ROOT)
        print(f"  视频输出：{common.rel_posix(out_dir)}")
    elif render and not manim_installed:
        print("  未检测到 manim，跳过渲染；安装后：pip install manim")
        print(f"    manim render {common.rel_posix(scene_path)} {scene_class} -ql")
    else:
        print("  已生成可执行骨架；加 --render / --final（需装 manim）直接出 mp4。")
    return scene_path


def visual_check(board_path: Path) -> None:
    print("视觉检查：")
    _run("visual_check.py", ["--board", str(board_path)])


def compose(board_path: Path, subtitles: bool) -> None:
    """最终合成：统一走 board_video 这一条视频线（写 exports/<标题>.mp4.json 登记）。

    旧的 compose_video.py 不写导出登记，产物会被 `bc video --verify` 判成「被替换」，
    因此这里只保留一条线；Manim 自绘场景仍在 `--render` 阶段可用，但不参与成片。
    """
    print("最终合成（board_video 线）：")
    plan = board_video.render_board_video(Path(board_path), subtitles=subtitles)
    print(f"  成片：{common.rel_posix(plan['mp4'])}（{plan['pages']} 页 / {plan['seconds']}s）")


def main() -> None:
    parser = argparse.ArgumentParser(description="板书 → 配音 → 对齐渲染 → 检查 → 成片编排")
    parser.add_argument("--topic", help="检索主题词")
    parser.add_argument("--card", help="指定卡片 card_id")
    parser.add_argument("--board", help="既有板书 JSON 路径")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--voice", default=None, help="TTS 音色（默认取配置 TTS_VOICE）")
    parser.add_argument("--rate", default=None, help="语速，如 +10%% / -5%%")
    parser.add_argument("--no-voice", action="store_true", help="不合成音频（仅估算时长，渲染回退停顿）")
    parser.add_argument("--render", action="store_true", help="manim 可用时渲染 mp4")
    parser.add_argument("--check", action="store_true", help="渲染后跑视觉检查")
    parser.add_argument("--final", action="store_true", help="完整出片：配音 + 渲染 + 检查 + 合成")
    parser.add_argument("--no-subtitles", action="store_true", help="最终合成不烧录字幕")
    parser.add_argument("--no-audit", action="store_true",
                        help="跳过版面 / 口播体检（仅用于排查对比，不作常规放行）")
    args = parser.parse_args()

    voice = args.voice or Config.TTS_VOICE
    rate = args.rate or Config.TTS_RATE
    do_render = args.render or args.final
    do_check = args.check or args.final
    do_compose = args.final
    # dry（默认）只出板书 + TTS 脚本 + 骨架，不配音、不渲染、不合成。
    do_voice = do_render and not args.no_voice

    board, board_path, issues = resolve_board(args)
    errors = [i for i in issues if i.startswith("[ERROR]")]

    # 出片门禁：进入渲染 / 合成前，板 Lint 存在 ERROR 一律阻断，不产出成片。
    if (do_render or do_compose) and errors:
        print("门禁阻断：板书存在 ERROR 级契约问题，不进入渲染 / 合成：")
        for i in errors:
            print(f"  - {i}")
        raise SystemExit(2)

    # 版面门禁：溢出的板在成片里就是被截断的文字，宁可不配音。
    if not args.no_audit:
        import board_audit
        overflow = board_audit.scan_board(board)
        if overflow:
            print(f"门禁阻断：版面溢出 {len(overflow)} 页（先跑 audit --split 或重跑 bc board）：")
            for hit in overflow[:5]:
                print(f"  - p{hit['page']:03d} {hit['slide_id']}：{hit['note']}")
            raise SystemExit(2)

        script_errors, _ = board_audit.check_scripts(board)
        if script_errors:
            print("门禁阻断：口播脚本存在 ERROR，不进入配音：")
            for line in script_errors:
                print(f"  - {line}")
            raise SystemExit(3)

    tts_json = write_tts(board, voice)

    if do_voice:
        _, missing_audio = deps.check_deps(deps.AUDIO_DEPS)
        if missing_audio:
            print(f"提示：配音依赖缺失（{deps.missing_hint(missing_audio)}），按估算时长降级，不阻断渲染。")
        synthesize_voice(tts_json, voice, rate, no_audio=not do_voice)

    if do_render:
        _, missing_render = deps.check_deps(deps.RENDER_DEPS)
        if missing_render:
            print(f"门禁阻断：渲染依赖缺失（{deps.missing_hint(missing_render)}）。")
            raise SystemExit(2)

    manim_path = write_manim(board, tts_json, do_render)

    if do_check and do_render:
        visual_check(board_path)  # 视觉检查有 error 级问题时子进程非 0，中断链路
    elif do_check:
        print("视觉检查跳过：未渲染视频（加 --render 或 --final）。")

    if do_compose:
        if not do_render:
            print("最终合成跳过：未渲染视频（加 --final 自动开启渲染）。")
        else:
            _, missing_compose = deps.check_deps(deps.COMPOSE_DEPS)
            if missing_compose:
                print(f"门禁阻断：合成依赖缺失（{deps.missing_hint(missing_compose)}）。")
                raise SystemExit(2)
            compose(board_path, subtitles=not args.no_subtitles)

    print("\n产物清单：")
    print(f"  板书：{common.rel_posix(board_path)}")
    print(f"  TTS：{common.rel_posix(tts_json)}")
    print(f"  Manim：{common.rel_posix(manim_path)}")
    if do_compose and do_render:
        slug = manim_render._slug(board["meta"]["title"])
        print(f"  成片：{common.rel_posix(Config.EXPORT_DIR / (slug + '.mp4'))}")


if __name__ == "__main__":
    main()

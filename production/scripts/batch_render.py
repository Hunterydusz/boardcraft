"""批量成片编排：遍历选定卡片，逐张走 板书 → TTS 脚本 → 配音 → 对齐渲染 → 视觉检查 → 最终合成。

复用 ``render_pipeline`` 的阶段函数；单片失败不中断批次，状态汇总落
``manifests/render-batch-report.json``。

选卡：
- ``--cards CID,CID``  指定卡片清单；
- ``--stable``         仅 stable 卡；
- ``--all``            全量 concept/topic（默认排除 needs_review，加 ``--include-review`` 纳入）；
- ``--limit N``        截断处理张数。

阶段：
- ``--dry``            仅出板书 + TTS 脚本（默认）；
- ``--render``         配音 + Manim 渲染，不做最终合成；
- ``--final``          配音 + 渲染 + 视觉检查 + 最终合成；
- ``--no-audio``       不合成真实音频，仅估算时长（渲染回退停顿）。

用法：
    python scripts/batch_render.py --stable --final
    python scripts/batch_render.py --cards CARD-TOP-0029,CARD-TOP-0031 --render
    python scripts/batch_render.py --all --limit 5 --dry
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
import board_audit
import board_video
import manim_render
import render_pipeline as rp
from config import Config

VALID_TYPES = ("concept", "topic")
REPORT_PATH = common.MANIFESTS / "render-batch-report.json"


def _select_cards(args: argparse.Namespace) -> List[Dict[str, Any]]:
    manifest = common.load_json(common.CARD_MANIFEST)
    pool = [c for c in manifest["cards"] if (c.get("type") or "").lower() in VALID_TYPES]
    if args.cards:
        wanted = {x.strip() for x in args.cards.split(",") if x.strip()}
        pool = [c for c in pool if c["card_id"] in wanted]
    elif args.stable:
        pool = [c for c in pool if c.get("status") == "stable"]
    elif args.all:
        if not args.include_review:
            pool = [c for c in pool if c.get("status") != "needs_review"]
    else:
        # 未指定选卡范围时默认只取 stable，避免批量误出 draft 卡。
        pool = [c for c in pool if c.get("status") == "stable"]
    if args.limit:
        pool = pool[: args.limit]
    return pool


def _process_one(card: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    cid = card["card_id"]
    result: Dict[str, Any] = {"card_id": cid, "status": "ok"}
    ns = argparse.Namespace(
        board=None, card=cid, topic=None, top_k=args.top_k,
    )
    try:
        board, board_path, issues = rp.resolve_board(ns)
        result["board"] = common.rel_posix(board_path)
        slug = board.get("meta", {}).get("title", board_path.stem)

        # 出片门禁：板 Lint 存在 ERROR → 阻断该卡，不配音、不渲染、不合成。
        errors = [i for i in issues if i.startswith("[ERROR]")]
        if errors:
            result["status"] = "blocked"
            result["issues"] = errors
            return result

        # 版面门禁：文字包围盒越出 1280×720 会让成片里的文字被截断，宁可不配音也不出残缺片。
        if not args.no_audit:
            overflow = board_audit.scan_board(board)
            if overflow:
                result["status"] = "blocked"
                result["issues"] = [
                    f"[ERROR] p{hit['page']:03d} {hit['slide_id']} 版面溢出：{hit['note']}"
                    for hit in overflow
                ]
                return result

        # 口播门禁：空稿 / 占位符 / 段数不符的页配出来是静音或念稿子，先修再配。
        if not args.no_audit:
            script_errors, _ = board_audit.check_scripts(board)
            if script_errors:
                result["status"] = "blocked"
                result["issues"] = [f"[ERROR] 口播：{line}" for line in script_errors]
                return result

        tts_json = rp.write_tts(board, args.voice or Config.TTS_VOICE)
        result["tts"] = common.rel_posix(tts_json)

        do_render = args.render or args.final
        if do_render and not args.no_audio:
            rp.synthesize_voice(tts_json, args.voice or Config.TTS_VOICE,
                                args.rate or Config.TTS_RATE, no_audio=False)

        # --final 的出片视觉由 board_video（PPTX 同源 SVG）负责，Manim 自绘场景不再渲染，
        # 只留骨架备查；否则整批要多花一倍时间渲染一份永远不会被用的视频。
        scene = rp.write_manim(board, tts_json, do_render and not args.final)
        result["scene"] = common.rel_posix(scene)

        if do_render and args.final:
            # 成片只走唯一的视频线（board_video）：复用 PPTX 的 SVG 画板 + 配音时长，
            # 并写 exports/<标题>.mp4.json 导出登记；旧 compose_video 线不写登记，
            # 会让「机读核对」把新产物判成被替换。
            plan = board_video.render_board_video(
                board_path, subtitles=not args.no_subtitles, audit=not args.no_audit,
                height=args.height,
            )
            result["export"] = common.rel_posix(plan["mp4"])
            result["pages"] = plan["pages"]
            result["seconds"] = plan["seconds"]
    except SystemExit as exc:
        # 门禁 / 依赖 / 检查失败的非 0 退出归入 skipped-blocked，不计入可成片 ok。
        result["status"] = "blocked" if exc.code and exc.code != 0 else "skipped"
        result["error"] = str(exc)
    except Exception as exc:  # 单片失败不落中断批次
        result["status"] = "error"
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["trace"] = traceback.format_exc(limit=3)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="批量板书 → 配音 → 渲染 → 检查 → 成片")
    parser.add_argument("--cards", help="逗号分隔的 card_id 清单")
    parser.add_argument("--stable", action="store_true", help="仅处理 stable 卡")
    parser.add_argument("--all", action="store_true", help="全量 concept/topic（默认排除 needs_review）")
    parser.add_argument("--include-review", action="store_true", help="纳入 needs_review 卡")
    parser.add_argument("--limit", type=int, default=0, help="截断处理张数")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--voice", default=None)
    parser.add_argument("--rate", default=None)
    parser.add_argument("--dry", action="store_true", help="仅出板书 + TTS 脚本")
    parser.add_argument("--render", action="store_true", help="配音 + 渲染，不合成")
    parser.add_argument("--final", action="store_true", help="全链路：配音 + 渲染 + 检查 + 合成")
    parser.add_argument("--no-audio", action="store_true", help="不合成音频，仅估算时长")
    parser.add_argument("--no-subtitles", action="store_true", help="合成不烧字幕")
    parser.add_argument("--no-audit", action="store_true",
                        help="跳过版面与口播体检（默认逐板跑 scan_board + check_scripts，溢出 / 空稿即 blocked）")
    parser.add_argument("--height", type=int, choices=[720, 1080, 1440], default=720,
                        help="成片输出档：720（默认）/ 1080 / 1440；1080 出 1920×1080，产物名追加 -1080p")
    args = parser.parse_args()

    cards = _select_cards(args)
    print(f"批量出片：选定 {len(cards)} 张 | 阶段 "
          f"{'final' if args.final else 'render' if args.render else 'dry'}")

    results: List[Dict[str, Any]] = []
    for i, card in enumerate(cards, start=1):
        print(f"\n[{i}/{len(cards)}] {card['card_id']}")
        results.append(_process_one(card, args))

    summary = {
        "total": len(results),
        "ok": sum(r["status"] == "ok" for r in results),
        "skipped": sum(r["status"] == "skipped" for r in results),
        "blocked": sum(r["status"] == "blocked" for r in results),
        "error": sum(r["status"] == "error" for r in results),
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    common.save_json(REPORT_PATH, {"summary": summary, "results": results})

    print("\n===== 批量汇总 =====")
    print(summary)
    for r in results:
        print(f"  [{r['status']}] {r['card_id']} {r.get('export') or r.get('board') or ''}")
    print(f"\n批量报告：{common.rel_posix(REPORT_PATH)}")

    # 门禁退出码：存在 error 或 blocked 条目时非 0 退出，供 CI / 流水线阻断判定。
    if summary["error"] > 0 or summary["blocked"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()

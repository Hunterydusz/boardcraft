"""批量抽样 RAQ 评测闭环。

流程（遵守 AGENTS.md 第 6 节写回规则）：
1. 从清单抽取代表性 concept / topic 卡（stable 优先纳入，draft 均匀补足样本量）；
2. 逐张生成板书 JSON（规则降级，不调 LLM 生成内容）；
3. RAQ 四维评测；低分卡按 ``--no-review`` 开关决定是否回流置 ``needs_review``；
4. 汇总分数分布、PASS/REVIEW 清单与最低分条目，报告落 ``manifests/raq-report.json``。

用法：
    python scripts/batch_raq.py --sample 12              # 抽样评测并允许回流
    python scripts/batch_raq.py --sample 12 --no-review # 只出报告，不回写卡片
"""
from __future__ import annotations

import argparse
import statistics
from pathlib import Path
from typing import Any, Dict, List

import common
import board_gen
from config import Config
from raq_evaluator import RaqEvaluator

VALID_TYPES = ("concept", "topic")


def _sample(pool: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
    """stable 优先全部纳入，其余 draft 按步长均匀补足到 n 张，保证章节覆盖；n<=0 返回全量。"""
    if n <= 0:
        return list(pool)
    stable = [c for c in pool if c.get("status") == "stable"]
    draft = [c for c in pool if c.get("status") != "stable"]
    picks: List[Dict[str, Any]] = list(stable)
    if draft and len(picks) < n:
        k = n - len(picks)
        step = max(1, len(draft) // k)
        picks += draft[::step][:k]
    return picks[:n]


def _band(score: float) -> str:
    if score >= 0.9:
        return "优秀(≥0.90)"
    if score >= Config.RAQ_PASS_SCORE:
        return "达标(0.75~0.90)"
    return "待复核(<0.75)"


def main() -> None:
    parser = argparse.ArgumentParser(description="批量抽样 / 全量 RAQ 评测与回流")
    parser.add_argument("--sample", type=int, default=12, help="抽样卡片数；0 表示全量（默认 12）")
    parser.add_argument("--all", action="store_true", help="评测全量 concept/topic 卡")
    parser.add_argument("--merge", action="store_true", help="生成板时并入其余命中卡要点")
    parser.add_argument("--no-review", action="store_true", help="只出报告，不回写 needs_review")
    args = parser.parse_args()

    manifest = common.load_json(common.CARD_MANIFEST)
    pool = [c for c in manifest["cards"] if (c.get("type") or "").lower() in VALID_TYPES]
    picks = pool if args.all else _sample(pool, args.sample)

    evaluator = RaqEvaluator(allow_review=not args.no_review)
    reports: List[Dict[str, Any]] = []
    skipped = 0

    for card in picks:
        loaded = board_gen._load_card(card["card_id"])
        if not loaded:
            skipped += 1
            continue
        title = loaded["meta"].get("title", card["card_id"])
        board = board_gen.build_board([loaded], title, merge=args.merge)
        report = evaluator.evaluate_board(board)
        evaluator.apply_review(report)
        reports.append(report)
        flag = "PASS" if report["passed"] else "REVIEW"
        scores = report["scores"]
        print(f"[{flag}] {card['card_id']}  total={scores['total']}  "
              f"cov={scores['coverage']} acc={scores['accuracy']} "
              f"trace={scores['traceability']} clar={scores['clarity']}")

    # -- 汇总 ---------------------------------------------------------------
    if not reports:
        print("无可用样本，未生成报告。")
        return

    totals = [r["scores"]["total"] for r in reports]
    passed = [r for r in reports if r["passed"]]
    reviewed = [r for r in reports if not r["passed"]]
    dims = ("coverage", "accuracy", "traceability", "clarity")
    means = {d: round(statistics.mean(r["scores"][d] for r in reports), 3) for d in dims}

    bands: Dict[str, int] = {}
    for r in reports:
        band = _band(r["scores"]["total"])
        bands[band] = bands.get(band, 0) + 1
    # 短板维度：每张卡四维中最低的那一维，统计集中短板
    weak_dim: Dict[str, int] = {}
    for r in reports:
        low = min(dims, key=lambda d: r["scores"][d])
        weak_dim[low] = weak_dim.get(low, 0) + 1

    print("\n===== 批次汇总 =====")
    print(f"样本 {len(reports)} 张（跳过 {skipped}）；PASS {len(passed)} / REVIEW {len(reviewed)}")
    print(f"分数段：{bands}")
    print(f"四维均值：{means}")
    print(f"总分：均值 {statistics.mean(totals):.3f}  最低 {min(totals):.3f}  最高 {max(totals):.3f}")
    print(f"集中短板维度：{weak_dim}")

    weakest = sorted(reports, key=lambda r: r["scores"]["total"])[:10]
    print("最低分 10 张：")
    for r in weakest:
        print(f"  - {r['title'][:36]}  total={r['scores']['total']}  issues={r['issues']}")

    evaluator.persist(reports)
    print(f"\n报告已写入 {common.rel_posix(Config.RAQ_REPORT_PATH)}")


if __name__ == "__main__":
    main()

"""RAG 检索命中率评测：标注 query → 期望卡片，算 recall@k 与 MRR。

用途：在更换 embedder / 切块策略 / 阈值后，量化检索是否把正确卡片排进前列。

- 标注样本优先读 ``manifests/rag-golden.json``（人工扩充）；缺失时用内置最小样本；
- 判定：优先匹配 ``card_id``，其次标题包含期望关键字；
- 指标：recall@1 / @3 / @5、MRR、逐条排名与 Top1 命中；
- 报告落 ``manifests/rag-eval.json``；``--strict`` 下 recall@5 低于阈值以非 0 退出。

标注格式（``rag-golden.json``）：

    {"items": [{"query": "税收与税法概念", "card_id": "CARD-CON-0004", "title_kw": "税法"}]}

跨科同主题时一条 query 会有多张都算「对」的卡（例：问「公司治理结构」，
经济法的公司法律制度与战略的公司治理章各自从不同角度回答），此时用
``card_ids`` 给可接受集，命中任意一张即算召回成功；``card_id`` 与 ``card_ids``
可并存，取并集。

用法：
    python scripts/rag_eval.py
    python scripts/rag_eval.py --strict --min-recall 0.6
"""

from __future__ import annotations

import argparse
from typing import Any, Dict, List, Optional

import common
from config import Config
from rag_retriever import RagRetriever

GOLDEN_PATH = common.MANIFESTS / "rag-golden.json"
REPORT_PATH = common.MANIFESTS / "rag-eval.json"
BASELINE_PATH = common.MANIFESTS / "rag-baseline.json"

# 回归门禁容差：单条查询翻面约影响 recall@1 0.029（1/35），留一档缓冲避免噪声误拦。
BASELINE_TOLERANCE = 0.02

# 内置最小样本：concept/topic stable 卡，query 为主题词（非整标题），模拟真实提问。
DEFAULT_GOLDEN: List[Dict[str, str]] = [
    {"query": "税收是什么 税法的概念", "card_id": "CARD-CON-0004", "title_kw": "税法"},
    {"query": "收入确认五步法 合同成本 代理人", "card_id": "CARD-TOP-0029", "title_kw": "收入确认"},
    {"query": "审计证据 充分性 适当性 审计程序", "card_id": "CARD-TOP-0058", "title_kw": "审计证据"},
    {"query": "增值税税率 征税范围 进出口计税", "card_id": "CARD-TOP-0080", "title_kw": "增值税"},
]


def _load_golden() -> tuple[List[Dict[str, str]], str]:
    if GOLDEN_PATH.exists():
        data = common.load_json(GOLDEN_PATH)
        items = data.get("items") or []
        if items:
            return items, "golden-file"
    return list(DEFAULT_GOLDEN), "builtin"


def _acceptable_ids(item: Dict[str, Any]) -> set:
    """可接受卡片集：card_id 与 card_ids 取并集（跨科同主题时一条 query 多答案）。"""
    ids = set()
    if item.get("card_id"):
        ids.add(item["card_id"])
    for cid in item.get("card_ids") or []:
        if cid:
            ids.add(cid)
    return ids


def _hit(item: Dict[str, str], hit: Dict[str, Any]) -> bool:
    if hit.get("card_id") in _acceptable_ids(item):
        return True
    kw = item.get("title_kw", "")
    if not kw:
        return False
    # 题集/题卡标题常含章节名，标题兜底不计入知识卡命中，避免题集挤占造成虚高。
    if hit.get("card_type") == "question":
        return False
    return kw in (hit.get("title") or "")


def _evaluate(retriever: RagRetriever, items: List[Dict[str, str]], top_k: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in items:
        hits = retriever.search(item["query"], top_k=top_k)
        rank: Optional[int] = None
        for i, hit in enumerate(hits, start=1):
            if _hit(item, hit):
                rank = i
                break
        top = hits[0] if hits else None
        rows.append({
            "query": item["query"],
            "expected_card_id": item.get("card_id", ""),
            "title_kw": item.get("title_kw", ""),
            "rank": rank,
            "hit": rank is not None,
            "top1": top["title"] if top else "",
            "top1_score": top["score"] if top else None,
            "top1_card_id": top.get("card_id", "") if top else "",
        })
    return rows


def _aggregate(rows: List[Dict[str, Any]], top_k: int) -> Dict[str, Any]:
    n = len(rows) or 1
    recalls: Dict[str, float] = {}
    for k in (1, 3, 5):
        if k <= top_k:
            recalls[f"recall@{k}"] = round(sum(r["rank"] is not None and r["rank"] <= k for r in rows) / n, 3)
    mrr = round(sum((1 / r["rank"]) if r["rank"] else 0.0 for r in rows) / n, 3)
    return {"sample_size": len(rows), "recall": recalls, "mrr": mrr}


def _load_baseline() -> Optional[Dict[str, Any]]:
    if BASELINE_PATH.exists():
        data = common.load_json(BASELINE_PATH)
        if data.get("aggregate"):
            return data
    return None


def _check_baseline(agg: Dict[str, Any], baseline: Dict[str, Any],
                    tolerance: float = BASELINE_TOLERANCE) -> List[Dict[str, Any]]:
    """对比基线，返回跌破容差下限的指标项；空列表即通过。"""
    base = baseline["aggregate"]
    floors = {k: round(v - tolerance, 3) for k, v in (base.get("recall") or {}).items()}
    floors["mrr"] = round(base.get("mrr", 0.0) - tolerance, 3)
    actual = dict(agg.get("recall") or {}, mrr=agg.get("mrr", 0.0))

    failed: List[Dict[str, Any]] = []
    for metric, floor in floors.items():
        value = actual.get(metric, 0.0)
        if value < floor:
            failed.append({"metric": metric, "actual": value,
                           "baseline": base.get("recall", {}).get(metric, base.get("mrr")),
                           "floor": floor})
    return failed


def main() -> None:
    parser = argparse.ArgumentParser(description="RAG 检索命中率评测")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--strict", action="store_true", help="低于基线（无基线时用 --min-recall）时非 0 退出")
    parser.add_argument("--min-recall", type=float, default=0.5, help="无基线时 --strict 的 recall@5 门槛")
    parser.add_argument("--baseline-tolerance", type=float, default=BASELINE_TOLERANCE,
                        help="允许低于基线的幅度")
    parser.add_argument("--update-baseline", action="store_true",
                        help="把本次结果登记为回归基线（换 embedder / 扩标注后显式刷新）")
    args = parser.parse_args()

    items, source = _load_golden()
    retriever = RagRetriever()
    rows = _evaluate(retriever, items, args.top_k)
    agg = _aggregate(rows, args.top_k)

    report = {
        "embedder": type(retriever.embedder).__name__,
        "golden_source": source,
        "top_k": args.top_k,
        "aggregate": agg,
        "items": rows,
    }
    common.save_json(REPORT_PATH, report)

    print(f"检索评测（{source}，{agg['sample_size']} 条，embedder={report['embedder']}）")
    print(f"  recall: {agg['recall']}  MRR={agg['mrr']}")
    for r in rows:
        mark = f"rank={r['rank']}" if r["hit"] else "未命中"
        print(f"  - [{mark}] {r['query']}  → top1: {r['top1'][:24]}")
    print(f"报告已写入 {common.rel_posix(REPORT_PATH)}")

    if args.update_baseline:
        baseline = {
            "updated": common.now_iso(),
            "embedder": report["embedder"],
            "golden_source": source,
            "top_k": args.top_k,
            "tolerance": args.baseline_tolerance,
            "aggregate": agg,
        }
        common.save_json(BASELINE_PATH, baseline)
        print(f"回归基线已更新 → {common.rel_posix(BASELINE_PATH)}")
        return

    if not args.strict:
        return

    baseline = _load_baseline()
    if baseline:
        failed = _check_baseline(agg, baseline, args.baseline_tolerance)
        if failed:
            for f in failed:
                print(f"门禁阻断：{f['metric']}={f['actual']} 低于基线 {f['baseline']} − 容差 {args.baseline_tolerance}（下限 {f['floor']}）")
            raise SystemExit(1)
        print(f"基线门禁通过（{common.rel_posix(BASELINE_PATH)}，容差 {args.baseline_tolerance}）")
        return

    recall5 = agg["recall"].get("recall@5", 0.0)
    if recall5 < args.min_recall:
        print(f"门禁阻断：recall@5={recall5} 低于门槛 {args.min_recall}（尚无基线文件）")
        raise SystemExit(1)


if __name__ == "__main__":
    main()

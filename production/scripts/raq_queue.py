"""把全量 RAQ 报告变成可执行的「低分板回流清单」（Markdown）。

为什么需要它：``manifests/raq-report.json`` 是机读报告，一百多份板里谁没过线、
短板在哪一维、下一步该扩写还是拆卡还是补实体登记，人翻 JSON 翻不出来。
本脚本只读 ``manifests/raq-report.json`` + 卡片 / 来源清单，把结论落成一张可复跑的清单，
每轮评测重跑即刷新；**不改卡片状态、不改 raw、不改评分**。

口径（与 AGENTS §6.7、docs/PIPELINE.md 7.3 一致）：
- 只列**未过 PASS 线**的板，并按短板维度给建议动作；
- ``issues`` 里全是 ``[WARN]`` 的，属「待核验」而非缺陷，建议动作里只提示补登记，不判错；
- 建议动作只是排查方向，最终是否扩写 / 拆卡由人工回查 ``raw/`` 原文后决定。

用法::

    python scripts/boardcraft.py raq-queue                      # 生成 / 刷新清单
    python scripts/boardcraft.py raq-queue --out docs/x.md      # 换输出路径
    python scripts/boardcraft.py raq-queue --limit 20           # 只列总分最低的 20 张
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from config import Config

DEFAULT_OUT = "docs/raq-review-queue.md"

DIMS = ("coverage", "accuracy", "traceability", "clarity")

DIM_LABEL = {
    "coverage": "依据覆盖",
    "accuracy": "准确性",
    "traceability": "溯源",
    "clarity": "清晰度",
}

# 短板维度 → 建议动作（排查方向，不是结论）
ACTIONS = {
    "coverage": "核对是否速览型卡（体量不足）：回查 raw 后补对比表 / 硬参数依据，或按节拆卡",
    "accuracy": "回查硬参数：`bc entity` 补登记后重跑 `bc board`，看 Lint 是否还告警",
    "traceability": "检查卡片 source_id 与来源登记：`bc index --lint`",
    "clarity": "跑 `bc board --card <ID>` 看 Lint 与版面；长句 / 易错点碎片化优先压句",
}


# 科目关键词（顺序即优先级：先匹配更长的专属词，避免「会计」抢走「审计」这类误判）
_SUBJECTS = ("经济法", "税法", "财管", "财务管理", "审计", "战略", "会计")


def _subject_of(title: str, raw_path: str) -> str:
    """推科目：优先看标题（如「2027注会经济法…」），再看 raw 目录名，都没有就未分类。"""
    text = f"{title} {raw_path or ''}"
    for kw in _SUBJECTS:
        if kw in text:
            return "财管" if kw == "财务管理" else kw
    parts = [p for p in (raw_path or "").replace("\\", "/").split("/") if p]
    if len(parts) >= 3 and parts[0] == "raw":
        return parts[2]
    return "未分类"


def _source_index() -> Dict[str, Dict[str, Any]]:
    manifest = common.load_json(common.SOURCE_MANIFEST)
    return {s["source_id"]: s for s in manifest.get("sources", [])}


def _card_index() -> Dict[str, Dict[str, Any]]:
    manifest = common.load_json(common.CARD_MANIFEST)
    return {c["card_id"]: c for c in manifest.get("cards", [])}


def load_reports(report_path: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(report_path) if report_path else Config.RAQ_REPORT_PATH
    if not path.is_file():
        raise SystemExit(f"未找到 RAQ 报告 {common.rel_posix(path)}，先跑 `bc raq --all` 或 batch_raq")
    return common.load_json(path)


def _weakest_dim(scores: Dict[str, float]) -> str:
    return min(DIMS, key=lambda d: (scores.get(d, 0.0), DIMS.index(d)))


def build(report: Dict[str, Any], limit: int = 0) -> Dict[str, Any]:
    """汇总：总览统计 + 未过线条目（带科目 / 短板 / 建议动作）。"""
    cards, sources = _card_index(), _source_index()
    reports = [r for r in report.get("reports", []) if r.get("target_type") == "board"]
    passed = [r for r in reports if r.get("passed")]
    failed = [r for r in reports if not r.get("passed")]

    bands: Dict[str, int] = {}
    weak: Dict[str, int] = {}
    for r in reports:
        total = r["scores"]["total"]
        band = "优秀(≥0.90)" if total >= 0.9 else (
            "达标(0.75~0.90)" if total >= report.get("pass_score", 0.75) else "待复核(<0.75)")
        bands[band] = bands.get(band, 0) + 1
        weak[_weakest_dim(r["scores"])] = weak.get(_weakest_dim(r["scores"]), 0) + 1

    rows: List[Dict[str, Any]] = []
    for r in sorted(failed, key=lambda x: x["scores"]["total"]):
        card_id = (r.get("ref_ids") or [""])[0]
        card = cards.get(card_id, {})
        sid = (card.get("source_ids") or [card.get("source_id") or ""])[0]
        src = sources.get(sid, {})
        scores = r["scores"]
        weak_dim = _weakest_dim(scores)
        issues = r.get("issues") or []
        only_warn = bool(issues) and all(i.startswith("[WARN]") for i in issues)
        rows.append({
            "card_id": card_id,
            "title": r.get("title") or card.get("title", ""),
            "path": card.get("path", ""),
            "status": card.get("status", ""),
            "subject": _subject_of(
                f"{r.get('title') or ''} {card.get('title', '')}", src.get("raw_path", "")
            ),
            "scores": scores,
            "weak": weak_dim,
            "issues": issues,
            "only_warn": only_warn,
            "action": ACTIONS[weak_dim],
        })
    if limit > 0:
        rows = rows[:limit]

    totals = [r["scores"]["total"] for r in reports] or [0.0]
    means = {
        d: round(sum(r["scores"][d] for r in reports) / len(reports), 3) if reports else 0.0
        for d in DIMS
    }
    return {
        "generated_at": report.get("generated_at", ""),
        "pass_score": report.get("pass_score", 0.75),
        "sample": len(reports),
        "passed": len(passed),
        "failed": len(failed),
        "bands": bands,
        "weak": weak,
        "means": means,
        "total_mean": round(sum(totals) / len(totals), 3),
        "rows": rows,
        "all_failed": len(failed),
    }


def render(bundle: Dict[str, Any]) -> str:
    rows = bundle["rows"]
    means = bundle["means"]
    bands = "、".join(f"{k} {v}" for k, v in sorted(bundle["bands"].items()))
    weak = "、".join(f"{DIM_LABEL[k]} {v}" for k, v in sorted(bundle["weak"].items()))

    lines = [
        "# 低分板回流清单（RAQ）",
        "",
        "> 由 `python scripts/boardcraft.py raq-queue` 从 `manifests/raq-report.json` 生成，请勿手工编辑；",
        "> 每轮评测后重跑即刷新。本清单**不改卡片状态、不改 raw、不调评分**。",
        "",
        f"- 评测时间：{bundle['generated_at'] or '（报告未记录）'}",
        f"- PASS 线：{bundle['pass_score']}",
        f"- 样本 **{bundle['sample']}** 份板书：PASS **{bundle['passed']}** / 待复核 **{bundle['all_failed']}**"
        + (f"（本表列出 {len(rows)} 条）" if len(rows) != bundle["all_failed"] else ""),
        f"- 分数段：{bands}",
        f"- 四维均值：coverage {means['coverage']} / accuracy {means['accuracy']} / "
        f"traceability {means['traceability']} / clarity {means['clarity']}（总分均值 {bundle['total_mean']}）",
        f"- 集中短板：{weak}",
        "",
        "## 待复核条目",
        "",
    ]
    if not rows:
        lines.append("本轮没有未过线的板。")
        lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    lines += [
        "| 卡片 | 科目 | 总分 | 短板 | cov / acc / trace / clar | 建议动作 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        s = r["scores"]
        title = r["title"].replace("|", "\\|")[:26]
        lines.append(
            f"| `{r['card_id']}`<br>{title} | {r['subject']} | {s['total']} | "
            f"{DIM_LABEL[r['weak']]} | {s['coverage']} / {s['accuracy']} / "
            f"{s['traceability']} / {s['clarity']} | {r['action']} |"
        )
    lines.append("")

    lines += [
        "## 逐条处置底稿",
        "",
        "> 建议动作只是排查方向。是否扩写 / 拆卡，必须人工回查该卡 `raw/` 原文后决定；",
        "> 事实内容改动才算修订，重出板书与成片后重跑评测。",
        "",
    ]
    for r in rows:
        lines.append(f"### `{r['card_id']}` · {r['title']}")
        lines.append("")
        lines.append(f"- 卡片：`{r['path']}`（status: {r['status'] or '—'}）")
        lines.append(f"- 分数：总分 {r['scores']['total']}；短板 `{r['weak']}`")
        if r["issues"]:
            kind = "仅待核验 WARN（不判错）" if r["only_warn"] else "含缺陷级 issue"
            lines.append(f"- issue（{kind}）：")
            for issue in r["issues"][:6]:
                lines.append(f"  - {issue}")
            if len(r["issues"]) > 6:
                lines.append(f"  - …共 {len(r['issues'])} 条")
        else:
            lines.append("- issue：无（机检全过，纯语义分偏低）")
        lines.append(f"- 建议动作：{r['action']}")
        lines.append(f"- 复跑：`python scripts/boardcraft.py board --card {r['card_id']}` → "
                     f"`python scripts/boardcraft.py raq --board boards/<标题>.json`")
        lines.append("")

    lines += [
        "## 纪律",
        "",
        "- 低分不等于知识错误：`stable` 卡是人工回查过 `raw/` 的，语义分低只记在本清单，**不降状态**。",
        "- 不为过关调 `RAQ_PASS_SCORE` / 维度权重 / `RAQ_REPEAT`；`RAQ_REPEAT` 只是评测成本开关。",
        "- 要提升分数只有一条路：回查原文、把依据写进卡片、重出板书再评测。",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="生成低分板回流清单（Markdown）")
    parser.add_argument("--report", help="RAQ 报告路径（默认 manifests/raq-report.json）")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"输出路径（默认 {DEFAULT_OUT}）")
    parser.add_argument("--limit", type=int, default=0, help="只列总分最低的 N 条（0=全部）")
    args = parser.parse_args()

    report = load_reports(Path(args.report) if args.report else None)
    bundle = build(report, limit=args.limit)
    text = render(bundle)

    out = Path(args.out)
    if not out.is_absolute():
        out = common.ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")

    print(f"回流清单已写入 {common.rel_posix(out)}：样本 {bundle['sample']} 份，"
          f"PASS {bundle['passed']} / 待复核 {bundle['all_failed']}"
          + (f"（列出 {len(bundle['rows'])} 条）" if args.limit else ""))


if __name__ == "__main__":
    main()

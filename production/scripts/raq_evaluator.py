"""RAQ 质量评测 + 低分回流。

职责（遵守 AGENTS.md 第 6 节写回规则）：
- 对板书 JSON 或业务卡片做两层评测：**规则校验**（SlideMaster 契约、溯源存在、占位符、容量）
  + **LLM 维度打分**（覆盖度 / 准确性 / 溯源完整性 / 清晰度，无 LLM 时退化为规则分）；
- 汇总分数写入 ``manifests/raq-report.json``；
- 低于 ``RAQ_PASS_SCORE`` 的条目回流：对应卡片标记 ``needs_review``，动作追加 ``wiki/log.md``；
- 评测与回流都不改写 ``raw/`` 原始证据。

用法：
    python scripts/raq_evaluator.py --board templates/board-json.example.json
    python scripts/raq_evaluator.py --card cards/concepts/CARD-CON-0001-xxx.md
    python scripts/raq_evaluator.py --board x.json --no-review   # 只出报告，不回写标记
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from config import Config
from llm_client import LLMClient, LLMNotConfiguredError

PLACEHOLDER_RE = re.compile(r"\b(TODO|xxx|待补|待核验)\b")


class RaqEvaluator:
    """规则校验 + LLM 打分 + 回流标记。"""

    def __init__(self, allow_review: bool = True) -> None:
        self.allow_review = allow_review
        self.card_manifest = common.load_json(common.CARD_MANIFEST)
        self.source_manifest = common.load_json(common.SOURCE_MANIFEST)
        self.known_cards = {c["card_id"] for c in self.card_manifest.get("cards", [])}
        self.known_sources = {s["source_id"] for s in self.source_manifest.get("sources", [])}
        self.client = self._init_client()

    @staticmethod
    def _init_client() -> Optional[LLMClient]:
        try:
            return LLMClient()
        except LLMNotConfiguredError:
            return None

    # -- 对外评测入口 -------------------------------------------------------

    def evaluate_board(self, board: Dict[str, Any]) -> Dict[str, Any]:
        """评测一份板书 JSON。规则校验复用 board_gen.lint_board，避免两处副本漂移。"""
        from board_gen import lint_board

        issues: List[str] = lint_board(board, self.known_cards, self.known_sources)
        meta = board.get("meta") or {}

        text_blob = json.dumps(board, ensure_ascii=False)
        if PLACEHOLDER_RE.search(text_blob):
            issues.append("板书含占位符（TODO/待补/待核验）")

        review_text = self._board_review_text(board)
        bundle = self._score(issues, text_blob, target_type="board", review_text=review_text)
        return self._build_report(
            "board", meta.get("title", "未命名板书"), bundle, issues, meta.get("source_card_ids", [])
        )

    def evaluate_card(self, path: Path) -> Dict[str, Any]:
        """评测一张业务卡片。"""
        path = path.resolve()
        issues: List[str] = []
        meta, body = common.split_frontmatter(path.read_text(encoding="utf-8"))

        for field in ("card_id", "title", "source_id", "status"):
            if not meta.get(field):
                issues.append(f"缺少 frontmatter 字段 `{field}`")

        source_id = meta.get("source_id", "")
        if source_id and source_id not in self.known_sources:
            issues.append(f"source_id `{source_id}` 未在来源清单登记")

        if PLACEHOLDER_RE.search(body) and meta.get("status") != "draft":
            issues.append("含占位符但状态不是 draft")

        bundle = self._score(issues, body, target_type="card")
        report = self._build_report(
            "card", meta.get("title", path.stem), bundle, issues, [meta.get("card_id", "")]
        )
        report["path"] = common.rel_posix(path)
        report["card_id"] = meta.get("card_id", "")
        return report

    # -- 打分 ---------------------------------------------------------------

    @staticmethod
    def _board_review_text(board: Dict[str, Any]) -> str:
        """把板书压成纯文本喂评审 LLM：剥离 JSON 括号与字段名冗余，避免板数增多后被截断。

        各板 bullet / callout / table / formula / diagram 全部展开，保证易错点与后置板进入视野。
        """
        lines: List[str] = []
        for slide in board.get("slides", []):
            lines.append(f"【{slide.get('title', '')}】")
            for el in slide.get("elements", []):
                etype = el.get("type", "")
                if etype == "bullet":
                    lines.append("· " + el.get("text", ""))
                elif etype == "callout":
                    lines.append("⚠ " + el.get("text", ""))
                elif etype == "table":
                    cols = " | ".join(el.get("columns", []))
                    rows = "；".join("，".join(r) for r in el.get("rows", []))
                    lines.append(f"表 {cols}：{rows}")
                elif etype == "formula":
                    lines.append(f"公式 {el.get('label', '')} {el.get('latex', '')}".strip())
                elif etype == "diagram":
                    lines.append("流程 " + " → ".join(n.get("label", "") for n in el.get("nodes", [])))
        return "\n".join(lines)

    def _score(self, issues: List[str], text: str, target_type: str,
               review_text: Optional[str] = None) -> Dict[str, Any]:
        """打分：规则分（机检，始终计算）与语义分（LLM 校正，可缺）分离。

        - ``rule_score``：仅由可机检问题（溯源登记、字段齐全、占位符、契约）映射得到；
        - ``semantic_score``：LLM 维度分加权值；无 LLM 或调用失败时为 ``None``；
        - ``scores``：最终采用分（traceability 恒以机检为准，其余维度取规则分与语义分的较小值）；
        - ``evaluated_by``：``"llm"`` 或 ``"rules-only"``；``validated`` 恒为 False，
          表示语义结论尚未经人工核验，不得据此自动把 draft 升 stable。
        """
        weights = Config.RAQ_WEIGHTS
        rule = {"coverage": 1.0, "accuracy": 1.0, "traceability": 1.0, "clarity": 1.0}

        # 规则问题映射到维度扣分：只有 ERROR 级才算缺陷。
        # WARN 是「待核验」（如未登记的税率参数、偏密提示），按 AGENTS §5.1.1 不得臆断为错误，
        # 也不该把维度分扣光——否则一条待核验就足以把一张合格板判成待复核。
        for issue in issues:
            if not issue.startswith("[ERROR]"):
                continue
            if "溯源" in issue or "source_id" in issue or "清单" in issue:
                rule["traceability"] -= 0.4
            elif "占位" in issue or "缺少" in issue:
                rule["coverage"] -= 0.3
            else:
                rule["clarity"] -= 0.2

        for dim in rule:
            rule[dim] = round(max(0.0, min(1.0, rule[dim])), 3)

        def _weighted(score: Dict[str, float]) -> float:
            if not score:
                return 0.0
            wsum = sum(weights.get(d, 0.0) for d in score)
            if wsum == 0:
                return 0.0
            return round(sum(score[d] * weights.get(d, 0.0) for d in score) / wsum, 3)

        semantic: Optional[Dict[str, float]] = None
        evaluated_by = "rules-only"
        if self.client is not None:
            llm_scores = self._llm_score(review_text or text, target_type)
            if llm_scores:
                semantic = {}
                for dim in rule:
                    if dim == "traceability":
                        continue  # 溯源完整性以机检登记为准，不交 LLM 主观估分
                    if dim in llm_scores:
                        semantic[dim] = round(max(0.0, min(1.0, float(llm_scores[dim]))), 3)
                if semantic:
                    evaluated_by = "llm"

        adopted = dict(rule)
        if semantic:
            for dim in adopted:
                if dim in semantic:
                    adopted[dim] = min(adopted[dim], semantic[dim])
        for dim in adopted:
            adopted[dim] = round(max(0.0, min(1.0, adopted[dim])), 3)

        adopted["total"] = _weighted(adopted)
        return {
            "scores": adopted,
            "rule_score": _weighted(rule),
            "semantic_score": _weighted(semantic) if semantic else None,
            "evaluated_by": evaluated_by,
            "validated": False,
        }

    def _llm_score(self, text: str, target_type: str) -> Optional[Dict[str, float]]:
        """语义打分：同一份内容重复 ``Config.RAQ_REPEAT`` 次取逐维中位数。

        单次打分的抖动足以让同一份板在 PASS / REVIEW 之间翻转（实测 ±0.1），
        中位数让「要不要回流」基于稳定分而不是一次抽样的运气；全部失败才返回 None。
        """
        prompt = (
            f"你是 CPA 课件质量评审专家。对下面这份{target_type}内容按四个维度打 0~1 分。\n"
            "维度：coverage（依据覆盖度）、accuracy（准确性）、traceability（溯源完整性）、clarity（清晰度）。\n"
            "板书元素包括 bullet 要点、table 对比表（columns 表头 + rows 行数据）、formula 公式关系式、callout 易错提示；"
            "表格单元格与公式表达式均属于有效依据，评估覆盖度时应一并计入，不要只看 bullet。\n"
            "只依据内容本身，证据不足应给低分。\n\n"
            f"内容：\n{text[:6000]}\n\n"
            '按 JSON 返回：{"coverage": 0.0, "accuracy": 0.0, "traceability": 0.0, "clarity": 0.0}'
        )
        repeat = max(1, int(getattr(Config, "RAQ_REPEAT", 1)))
        samples: List[Dict[str, float]] = []
        for _ in range(repeat):
            try:
                result = self.client.chat_json([{"role": "user", "content": prompt}])  # type: ignore[union-attr]
            except Exception:
                continue
            if isinstance(result, dict):
                got = {k: float(v) for k, v in result.items() if k in Config.RAQ_WEIGHTS}
                if got:
                    samples.append(got)
        if not samples:
            return None
        if len(samples) == 1:
            return samples[0]
        merged: Dict[str, float] = {}
        for dim in Config.RAQ_WEIGHTS:
            values = [s[dim] for s in samples if dim in s]
            if values:
                merged[dim] = round(statistics.median(values), 3)
        return merged or None

    # -- 报告与回流 ---------------------------------------------------------

    def _build_report(
        self,
        target_type: str,
        title: str,
        bundle: Dict[str, Any],
        issues: List[str],
        ref_ids: List[str],
    ) -> Dict[str, Any]:
        scores = bundle["scores"]
        passed = scores["total"] >= Config.RAQ_PASS_SCORE
        return {
            "target_type": target_type,
            "title": title,
            "ref_ids": ref_ids,
            "scores": scores,
            "rule_score": bundle["rule_score"],
            "semantic_score": bundle["semantic_score"],
            "evaluated_by": bundle["evaluated_by"],
            "validated": bundle["validated"],
            "passed": passed,
            "issues": issues,
            "needs_review": not passed,
        }

    def persist(self, reports: List[Dict[str, Any]]) -> None:
        payload = {
            "pass_score": Config.RAQ_PASS_SCORE,
            "generated_at": common.now_iso(),
            "reports": reports,
        }
        common.save_json(Config.RAQ_REPORT_PATH, payload)

    def apply_review(self, report: Dict[str, Any]) -> None:
        """低分回流：把对应卡片置为 needs_review 并记日志；只改 cards，不动 raw。"""
        if not self.allow_review or not report["needs_review"]:
            return
        card_id = report.get("card_id") or next((r for r in report["ref_ids"] if r), "")
        if not card_id:
            return
        card_path = self._find_card_path(card_id)
        if card_path is None:
            common.append_log("raq-review", card_id, "低分但未找到卡片文件", "raq_evaluator", "needs_review")
            return
        self._mark_card_review(card_path, card_id, report["scores"]["total"], report["issues"])

    def _find_card_path(self, card_id: str) -> Optional[Path]:
        for card in self.card_manifest.get("cards", []):
            if card["card_id"] == card_id:
                return common.ROOT / card["path"]
        return None

    def _mark_card_review(self, path: Path, card_id: str, score: float, issues: List[str]) -> None:
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"^status: .*$", "status: needs_review", text, flags=re.MULTILINE)
        text = re.sub(r"^updated: .*$", f"updated: {common.today()}", text, flags=re.MULTILINE)
        path.write_text(text, encoding="utf-8")
        common.append_log(
            "raq-review",
            common.rel_posix(path),
            f"RAQ 低分 {score:.2f}，回流复核",
            "raq_evaluator",
            "; ".join(issues) or "待复核",
        )


def _load_board(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft RAQ 质量评测与回流")
    parser.add_argument("--board", action="append", help="板书 JSON 文件路径（可重复传入多份）")
    parser.add_argument("--card", action="append", help="业务卡片 Markdown 路径（可重复传入多张）")
    parser.add_argument("--no-review", action="store_true", help="只出报告，不回写 needs_review")
    args = parser.parse_args()

    evaluator = RaqEvaluator(allow_review=not args.no_review)
    reports: List[Dict[str, Any]] = []

    for board_path in args.board or []:
        board = _load_board(Path(board_path))
        reports.append(evaluator.evaluate_board(board))
    for card_path in args.card or []:
        reports.append(evaluator.evaluate_card(Path(card_path)))
    if not reports:
        parser.error("至少提供 --board 或 --card")

    for report in reports:
        evaluator.apply_review(report)
        flag = "PASS" if report["passed"] else "REVIEW"
        print(f"[{flag}] {report['title']}  total={report['scores']['total']}")
        for issue in report["issues"]:
            print(f"  - {issue}")

    evaluator.persist(reports)
    print(f"报告已写入 {Config.RAQ_REPORT_PATH}")


if __name__ == "__main__":
    main()

"""最小端到端冒烟：stable 卡 → 板书 JSON → 契约 Lint → RAQ 评测（只读，不写盘）。"""

import unittest

import board_gen
import common
from raq_evaluator import RaqEvaluator

from tests._support import requires_private_data


@requires_private_data
class TestEndToEndSmoke(unittest.TestCase):
    def _stable_card(self):
        manifest = common.load_json(common.CARD_MANIFEST)
        for c in manifest["cards"]:
            if c.get("status") == "stable" and c.get("type") in ("concept", "topic"):
                return c
        return None

    def test_board_lint_raq_chain(self):
        entry = self._stable_card()
        if entry is None:
            self.skipTest("暂无 stable concept/topic 卡可供冒烟")

        loaded = board_gen._load_card(entry["card_id"])
        self.assertIsNotNone(loaded, f"未加载到卡片 {entry['card_id']}")

        title = loaded["meta"].get("title", entry["card_id"])
        board = board_gen.build_board([loaded], title)

        # 板书结构合法
        self.assertTrue(board["slides"], "板书应至少含一张 slide")
        self.assertIn(entry["card_id"], board["meta"]["source_card_ids"])

        card_manifest = common.load_json(common.CARD_MANIFEST)
        source_manifest = common.load_json(common.SOURCE_MANIFEST)
        known_cards = {c["card_id"] for c in card_manifest["cards"]}
        known_sources = {s["source_id"] for s in source_manifest["sources"]}
        issues = board_gen.lint_board(board, known_cards, known_sources)
        self.assertFalse(any(i.startswith("[ERROR]") for i in issues), issues)

        # RAQ 出报告（不回流写盘）
        evaluator = RaqEvaluator(allow_review=False)
        report = evaluator.evaluate_board(board)
        self.assertIn("total", report["scores"])
        self.assertGreaterEqual(report["scores"]["total"], 0.0)
        self.assertLessEqual(report["scores"]["total"], 1.0)
        self.assertIn("rule_score", report)
        self.assertFalse(report["validated"])


if __name__ == "__main__":
    unittest.main()

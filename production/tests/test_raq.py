"""RAQ 评测（raq_evaluator.py）单元测试：规则/语义分离、无 LLM 降级、未验证标记。"""

import unittest

from raq_evaluator import RaqEvaluator


def _board():
    return {
        "meta": {"title": "测试板书", "source_card_ids": [], "source_ids": [],
                 "created": "2026-12-12", "version": "v0.1"},
        "slides": [{
            "slide_id": "SLD-001",
            "title": "测试板书",
            "layout": "list",
            "elements": [
                {"type": "heading", "text": "测试板书", "level": 2},
                {"type": "bullet", "text": "要点一", "level": 1, "highlight": False},
            ],
        }],
    }


class _FakeLLM:
    """返回固定维度分的假客户端，替代真实网络调用。"""

    def chat_json(self, messages):
        return {"coverage": 0.8, "accuracy": 0.7, "clarity": 0.9}


class TestRulesOnlyDegrade(unittest.TestCase):
    def setUp(self):
        self.evaluator = RaqEvaluator(allow_review=False)
        self.evaluator.client = None  # 强制无 LLM 降级

    def test_rules_only_report_shape(self):
        report = self.evaluator.evaluate_board(_board())
        self.assertEqual(report["evaluated_by"], "rules-only")
        self.assertIsNone(report["semantic_score"])
        self.assertFalse(report["validated"])  # 未经人工核验
        self.assertIn("rule_score", report)
        self.assertIn("total", report["scores"])
        self.assertGreaterEqual(report["scores"]["total"], 0.0)
        self.assertLessEqual(report["scores"]["total"], 1.0)

    def test_placeholder_flagged_as_issue(self):
        board = _board()
        board["slides"][0]["elements"].append(
            {"type": "bullet", "text": "TODO 待补要点", "level": 1, "highlight": False}
        )
        report = self.evaluator.evaluate_board(board)
        self.assertTrue(any("占位" in i for i in report["issues"]))


class TestSemanticSplit(unittest.TestCase):
    def test_llm_split_populates_semantic_score(self):
        evaluator = RaqEvaluator(allow_review=False)
        evaluator.client = _FakeLLM()
        report = evaluator.evaluate_board(_board())
        self.assertEqual(report["evaluated_by"], "llm")
        self.assertIsNotNone(report["semantic_score"])
        # traceability 恒走机检，不进语义分，但最终采用分保留该维度
        self.assertIn("traceability", report["scores"])

    def test_semantic_failure_falls_back_to_rules(self):
        class _Broken:
            def chat_json(self, messages):
                raise RuntimeError("network down")

        evaluator = RaqEvaluator(allow_review=False)
        evaluator.client = _Broken()
        report = evaluator.evaluate_board(_board())
        self.assertEqual(report["evaluated_by"], "rules-only")
        self.assertIsNone(report["semantic_score"])


class TestIssueSeverityWeighting(unittest.TestCase):
    """WARN（待核验）不进维度扣分，只有 ERROR 才算缺陷。"""

    def setUp(self):
        self.evaluator = RaqEvaluator(allow_review=False)
        self.evaluator.client = None

    def _score(self, issues):
        return self.evaluator._score(issues, "文本", "board")

    def test_warn不扣维度分(self):
        warns = [f"[WARN] 板内税率参数 `{v}` 未在 entities 登记表收录，待核验"
                 for v in ("1.2%", "3%", "4%", "5%", "12%", "30%", "35%", "40%", "50%", "60%")]
        result = self._score(warns)
        self.assertEqual(1.0, result["scores"]["clarity"])
        self.assertEqual(1.0, result["rule_score"])

    def test_error仍按维度扣分(self):
        result = self._score(["[ERROR] SLD-001 存在占位符 TODO"])
        self.assertLess(result["rule_score"], 1.0)
        self.assertEqual(1.0, result["scores"]["traceability"])

    def test_溯源错误扣traceability(self):
        result = self._score(["[ERROR] source_id 未在 source-manifest 登记"])
        self.assertLess(result["scores"]["traceability"], 1.0)


class TestRepeatMedian(unittest.TestCase):
    """语义分重复取样取中位数，抑制单次 LLM 抖动。"""

    class _Noisy:
        def __init__(self, values):
            self.values = list(values)

        def chat_json(self, messages):
            return self.values.pop(0)

    def test_取中位数而非单次采样(self):
        evaluator = RaqEvaluator(allow_review=False)
        evaluator.client = self._Noisy([
            {"coverage": 0.4, "accuracy": 0.5, "clarity": 0.3},
            {"coverage": 0.8, "accuracy": 0.9, "clarity": 0.9},
            {"coverage": 0.8, "accuracy": 0.8, "clarity": 0.8},
        ])
        got = evaluator._llm_score("文本", "board")
        self.assertEqual(0.8, got["coverage"])   # 三次 0.4/0.8/0.8
        self.assertEqual(0.8, got["accuracy"])

    def test_部分调用失败仍取成功样本(self):
        evaluator = RaqEvaluator(allow_review=False)

        class _Flaky:
            def __init__(self):
                self.n = 0

            def chat_json(self, messages):
                self.n += 1
                if self.n == 1:
                    raise RuntimeError("boom")
                return {"coverage": 0.7, "accuracy": 0.7, "clarity": 0.7}

        evaluator.client = _Flaky()
        got = evaluator._llm_score("文本", "board")
        self.assertEqual(0.7, got["coverage"])

    def test_全部失败返回None(self):
        evaluator = RaqEvaluator(allow_review=False)

        class _Broken:
            def chat_json(self, messages):
                raise RuntimeError("down")

        evaluator.client = _Broken()
        self.assertIsNone(evaluator._llm_score("文本", "board"))


if __name__ == "__main__":
    unittest.main()

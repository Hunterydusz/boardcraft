"""raq_queue.py 低分板回流清单生成：分组、短板判定、WARN 不判错、纪律口径。

临时目录隔离：不碰真实 cards/manifests，但复用 common 的清单路径 patch 方式。
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import raq_queue as rq


def _report(pass_score=0.75):
    def _entry(card_id, total, cov, acc, clar, issues=None):
        return {
            "target_type": "board",
            "title": f"{card_id} 的板书",
            "ref_ids": [card_id],
            "pass_score": pass_score,
            "scores": {"total": total, "coverage": cov, "accuracy": acc,
                       "traceability": 1.0, "clarity": clar},
            "issues": issues or [],
            "passed": total >= pass_score,
            "validated": False,
        }
    return {
        "generated_at": "2026-12-15T08:00:00",
        "pass_score": pass_score,
        "reports": [
            _entry("CARD-TOP-0001", 0.88, 0.8, 0.9, 0.85),
            _entry("CARD-TOP-0002", 0.70, 0.55, 0.8, 0.6,
                   ["[WARN] 税率参数未在 entities 登记，待核验"]),
            _entry("CARD-TOP-0003", 0.72, 0.9, 0.6, 0.5),
            {  # 非 board 目标不计入统计
                "target_type": "card", "title": "卡片级", "ref_ids": ["CARD-TOP-0009"],
                "scores": {"total": 0.1, "coverage": 0.1, "accuracy": 0.1,
                           "traceability": 0.1, "clarity": 0.1},
                "issues": [], "passed": False,
            },
        ],
    }


class TestRaqQueue(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.manifests = root / "manifests"
        self.manifests.mkdir()
        self.card_manifest = self.manifests / "card-manifest.json"
        self.source_manifest = self.manifests / "source-manifest.json"
        self.report_path = self.manifests / "raq-report.json"

        self._patches = [
            mock.patch.object(common, "ROOT", root),
            mock.patch.object(common, "CARD_MANIFEST", self.card_manifest),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
        ]
        for p in self._patches:
            p.start()

        common.save_json(self.card_manifest, {"cards": [
            {"card_id": "CARD-TOP-0001", "title": "第一章 增值税", "status": "stable",
             "path": "cards/topics/a.md", "source_ids": ["SRC-1"]},
            {"card_id": "CARD-TOP-0002", "title": "第二章 税法 企业所得税", "status": "stable",
             "path": "cards/topics/b.md", "source_ids": ["SRC-2"]},
            {"card_id": "CARD-TOP-0003", "title": "第三章 经济法 合同法", "status": "stable",
             "path": "cards/topics/c.md", "source_ids": ["SRC-2"]},
        ]})
        common.save_json(self.source_manifest, {"sources": [
            {"source_id": "SRC-1", "raw_path": "raw/textbooks/2027注会税法教材/01.pdf"},
            {"source_id": "SRC-2", "raw_path": "raw/slides/2026思维导图/x.pptx"},
        ]})
        common.save_json(self.report_path, _report())

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_只统计board且未过线条目按总分升序(self):
        bundle = rq.build(rq.load_reports(self.report_path))
        self.assertEqual(bundle["sample"], 3)      # card 级目标被排除
        self.assertEqual(bundle["passed"], 1)
        self.assertEqual(bundle["all_failed"], 2)
        self.assertEqual([r["card_id"] for r in bundle["rows"]],
                         ["CARD-TOP-0002", "CARD-TOP-0003"])

    def test_短板取最低维并给对应建议动作(self):
        bundle = rq.build(rq.load_reports(self.report_path))
        by_id = {r["card_id"]: r for r in bundle["rows"]}
        self.assertEqual(by_id["CARD-TOP-0002"]["weak"], "coverage")
        self.assertIn("体量不足", by_id["CARD-TOP-0002"]["action"])
        self.assertEqual(by_id["CARD-TOP-0003"]["weak"], "clarity")
        self.assertIn("压句", by_id["CARD-TOP-0003"]["action"])

    def test_仅有WARN标记为待核验不判错(self):
        bundle = rq.build(rq.load_reports(self.report_path))
        by_id = {r["card_id"]: r for r in bundle["rows"]}
        self.assertTrue(by_id["CARD-TOP-0002"]["only_warn"])
        self.assertFalse(by_id["CARD-TOP-0003"]["only_warn"])
        self.assertIn("不判错", rq.render(bundle))

    def test_limit截断但总数保留(self):
        bundle = rq.build(rq.load_reports(self.report_path), limit=1)
        self.assertEqual(len(bundle["rows"]), 1)
        self.assertEqual(bundle["all_failed"], 2)
        self.assertIn("列出 1 条", rq.render(bundle))

    def test_科目按标题推断(self):
        bundle = rq.build(rq.load_reports(self.report_path))
        by_id = {r["card_id"]: r for r in bundle["rows"]}
        self.assertEqual(by_id["CARD-TOP-0002"]["subject"], "税法")       # 标题「增值税」→ 税法
        self.assertEqual(by_id["CARD-TOP-0003"]["subject"], "经济法")

    def test_缺报告时明确报错(self):
        with self.assertRaises(SystemExit):
            rq.load_reports(self.manifests / "nope.json")


if __name__ == "__main__":
    unittest.main()

"""索引同步（wiki_index_sync.py）：决策记录与 Gap 校验单元测试。"""

import unittest
from pathlib import Path

import wiki_index_sync


def _decision(meta, path="docs/decisions/dec.md"):
    return {"meta": meta, "path": Path(path), "body": ""}


def _gap(meta, path="wiki/gaps/gap.md"):
    return {"meta": meta, "path": Path(path), "body": ""}


class TestDecisionLint(unittest.TestCase):
    def setUp(self):
        self.pipe = wiki_index_sync.IndexSyncPipeline(lint_only=True)

    def test_valid_decision_no_error(self):
        meta = {"decision_id": "DEC-0001", "title": "选型决策", "status": "accepted",
                "created": "2026-12-12", "updated": "2026-12-12", "owner": "owner"}
        errors = self.pipe._lint_decisions([_decision(meta)])
        self.assertEqual(errors, 0)

    def test_bad_id_status_and_missing_fields_counted(self):
        meta = {"decision_id": "DEC-X", "title": "", "status": "maybe"}
        errors = self.pipe._lint_decisions([_decision(meta)])
        self.assertGreater(errors, 0)
        self.assertTrue(any("decision_id" in i or "status" in i or "缺少" in i
                            for i in self.pipe.issues))

    def test_duplicate_decision_id_flagged(self):
        base = {"decision_id": "DEC-0002", "title": "t", "status": "proposed",
                "created": "2026-12-12", "updated": "2026-12-12", "owner": "o"}
        errors = self.pipe._lint_decisions([
            _decision(base, "docs/decisions/a.md"),
            _decision(base, "docs/decisions/b.md"),
        ])
        self.assertGreater(errors, 0)


class TestGapLint(unittest.TestCase):
    def setUp(self):
        self.pipe = wiki_index_sync.IndexSyncPipeline(lint_only=True)

    def test_valid_gap_no_error(self):
        meta = {"gap_id": "GAP-0001", "title": "资料覆盖范围", "status": "open",
                "created": "2026-12-12", "updated": "2026-12-12"}
        self.assertEqual(self.pipe._lint_gaps([_gap(meta)]), 0)

    def test_bad_id_status_and_missing_fields_counted(self):
        meta = {"gap_id": "GAP-X", "title": "缺口", "status": "unknown"}
        errors = self.pipe._lint_gaps([_gap(meta)])
        self.assertGreater(errors, 0)
        self.assertTrue(any("gap_id" in issue or "status" in issue or "缺少" in issue
                            for issue in self.pipe.issues))


if __name__ == "__main__":
    unittest.main()

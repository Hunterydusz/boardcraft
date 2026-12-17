"""人工核验清单（review_queue.py）单元测试：按来源聚合 + reviewed 进度渲染。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import review_queue


CARD = """---
card_id: {cid}
type: question
title: {title}
source_id: SRC-QES-0001
status: draft
created: 2026-12-01
updated: 2026-12-01
{extra}---

# {title}

## 题干

- 题干正文

## 答案

- 【答案】B
"""


class TestReviewQueue(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        (tmp / "cards" / "questions").mkdir(parents=True)
        (tmp / "manifests").mkdir(parents=True)
        self.cards = tmp / "cards" / "questions"
        self.card_manifest = tmp / "manifests" / "card-manifest.json"
        self.source_manifest = tmp / "manifests" / "source-manifest.json"

        rows = []
        for i, (cid, reviewed) in enumerate([("CARD-QES-0001", True), ("CARD-QES-0002", False)]):
            path = self.cards / f"{cid}.md"
            path.write_text(CARD.format(cid=cid, title=f"题集{i}",
                                        extra="reviewed: 2026-12-14\n" if reviewed else ""),
                            encoding="utf-8")
            rows.append({"card_id": cid, "type": "question", "status": "draft",
                         "title": f"题集{i}", "source_ids": ["SRC-QES-0001"],
                         "path": f"cards/questions/{cid}.md"})
        common.save_json(self.card_manifest, {"cards": rows})
        common.save_json(self.source_manifest, {"sources": [
            {"source_id": "SRC-QES-0001", "original_name": "会计.json",
             "category": "question-bank", "raw_path": "raw/question-bank/会计.json",
             "source_page": "wiki/sources/SRC-QES-0001.md", "status": "active"},
        ]})

        self._patches = [
            mock.patch.object(common, "ROOT", tmp),
            mock.patch.object(common, "CARD_MANIFEST", self.card_manifest),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_group_by_source(self):
        groups = review_queue.build("draft")
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertEqual(g["source_id"], "SRC-QES-0001")
        self.assertEqual(len(g["cards"]), 2)
        self.assertEqual(g["raw_path"], "raw/question-bank/会计.json")
        self.assertTrue(g["hint"], "question-bank 应给出核验方法提示")

    def test_render_shows_progress(self):
        text = review_queue.render(review_queue.build("draft"), "draft")

        self.assertIn("合计 **2** 张，已留痕 **1** 张", text)
        self.assertIn("`CARD-QES-0001`", text)
        self.assertIn("2026-12-14", text)
        self.assertIn("review --mark-reviewed", text)

    def test_render_flags_blocked_card(self):
        (self.cards / "CARD-QES-0002.md").write_text(
            CARD.format(cid="CARD-QES-0002", title="题集1", extra="")
            .replace("- 【答案】B", "- 待补"), encoding="utf-8")
        text = review_queue.render(review_queue.build("draft"), "draft")
        self.assertIn("占位符", text)


if __name__ == "__main__":
    unittest.main()

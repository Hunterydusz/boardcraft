"""人工核验入口（review_cards.py）单元测试：晋升校验与题卡 reviewed 留痕。

所有路径重定向到临时目录，不触碰真实 ``cards/ wiki/ manifests/``。
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import review_cards


CARD = """---
card_id: CARD-QES-0001
type: question
title: 会计·第一章 题集
source_id: SRC-QES-0001
status: draft
created: 2026-12-01
updated: 2026-12-01
---

# 会计·第一章 题集

## 题干

- 某公司 2026 年发生业务如下……

## 答案

- 【答案】B
"""


class TestReviewCards(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.root = tmp
        self.cards = tmp / "cards"
        self.wiki = tmp / "wiki"
        self.manifest = tmp / "manifests" / "card-manifest.json"
        self.source_manifest = tmp / "manifests" / "source-manifest.json"
        self.cards.mkdir(parents=True)
        self.wiki.mkdir(parents=True)
        self.manifest.parent.mkdir(parents=True)
        self.card = self.cards / "questions" / "CARD-QES-0001.md"
        self.card.parent.mkdir(parents=True)
        self.card.write_text(CARD, encoding="utf-8")
        common.save_json(self.manifest, {"cards": [
            {"card_id": "CARD-QES-0001", "type": "question", "status": "draft",
             "title": "会计·第一章 题集", "path": "cards/questions/CARD-QES-0001.md"},
        ]})
        self._patches = [
            mock.patch.object(common, "ROOT", tmp),
            mock.patch.object(common, "CARDS", self.cards),
            mock.patch.object(common, "WIKI", self.wiki),
            mock.patch.object(common, "WIKI_LOG_MD", self.wiki / "log.md"),
            mock.patch.object(common, "CARD_MANIFEST", self.manifest),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def test_question_card_cannot_promote(self):
        result = review_cards.promote("CARD-QES-0001", {"SRC-QES-0001"}, dry_run=True)
        self.assertFalse(result["ok"])
        self.assertIn("不进入 stable 知识层", result["reason"])

    def test_mark_reviewed_keeps_status(self):
        result = review_cards.mark_reviewed("CARD-QES-0001", "dupu", {"SRC-QES-0001"}, dry_run=False)

        self.assertTrue(result["ok"], result["reason"])
        text = self.card.read_text(encoding="utf-8")
        self.assertIn(f"reviewed: {common.today()}", text)
        self.assertIn("reviewed_by: dupu", text)
        self.assertIn("status: draft", text, "留痕不得改状态")
        self.assertNotIn("status: stable", text)

    def test_mark_reviewed_dry_run_no_write(self):
        before = self.card.read_text(encoding="utf-8")
        result = review_cards.mark_reviewed("CARD-QES-0001", "dupu", {"SRC-QES-0001"}, dry_run=True)

        self.assertTrue(result["ok"])
        self.assertEqual(self.card.read_text(encoding="utf-8"), before)

    def test_mark_reviewed_idempotent(self):
        src = {"SRC-QES-0001"}
        review_cards.mark_reviewed("CARD-QES-0001", "dupu", src, dry_run=False)
        review_cards.mark_reviewed("CARD-QES-0001", "dupu2", src, dry_run=False)

        text = self.card.read_text(encoding="utf-8")
        self.assertEqual(text.count("reviewed:"), 1, "重复留痕不得出现多个 reviewed 字段")
        self.assertEqual(text.count("reviewed_by:"), 1)
        self.assertIn("reviewed_by: dupu2", text)

    def test_mark_reviewed_blocks_placeholder_body(self):
        self.card.write_text(CARD.replace("## 答案\n\n- 【答案】B", "## 答案\n\n- 待补"),
                             encoding="utf-8")
        result = review_cards.mark_reviewed("CARD-QES-0001", "dupu", {"SRC-QES-0001"}, dry_run=False)
        self.assertFalse(result["ok"])
        self.assertIn("占位符", result["reason"])

    def test_mark_reviewed_blocks_unregistered_source(self):
        result = review_cards.mark_reviewed("CARD-QES-0001", "dupu", set(), dry_run=True)
        self.assertFalse(result["ok"])
        self.assertIn("未在来源清单登记", result["reason"])

    def test_promote_syncs_manifest_status(self):
        """晋升必须同时写正文与 card-manifest：只改正文会让台账统计失真。"""
        concept = self.cards / "concepts" / "CARD-CON-0001.md"
        concept.parent.mkdir(parents=True, exist_ok=True)
        concept.write_text(CARD.replace("CARD-QES-0001", "CARD-CON-0001")
                                 .replace("type: question", "type: concept"),
                           encoding="utf-8")
        manifest = common.load_json(self.manifest)
        manifest["cards"].append({
            "card_id": "CARD-CON-0001", "type": "concept", "status": "draft",
            "title": "会计·第一章 题集", "path": "cards/concepts/CARD-CON-0001.md",
        })
        common.save_json(self.manifest, manifest)

        result = review_cards.promote("CARD-CON-0001", {"SRC-QES-0001"}, dry_run=False)

        self.assertTrue(result["ok"], result["reason"])
        self.assertIn("status: stable", concept.read_text(encoding="utf-8"))
        entry = next(c for c in common.load_json(self.manifest)["cards"]
                     if c["card_id"] == "CARD-CON-0001")
        self.assertEqual(entry["status"], "stable", "manifest 状态必须与正文同步")

    def test_promote_替换草稿提示语(self):
        """晋升后正文不能还留着「人工复核前保持 draft」的自相矛盾提示。"""
        concept = self.cards / "concepts" / "CARD-CON-0003.md"
        concept.parent.mkdir(parents=True, exist_ok=True)
        concept.write_text(CARD.replace("CARD-QES-0001", "CARD-CON-0003")
                                 .replace("type: question", "type: concept")
                                 .replace("## 题干", "> 要点由 LLM 依据原始材料抽取，人工复核前保持 draft。\n\n## 题干"),
                           encoding="utf-8")
        manifest = common.load_json(self.manifest)
        manifest["cards"].append({
            "card_id": "CARD-CON-0003", "type": "concept", "status": "draft",
            "title": "会计·第一章 题集", "path": "cards/concepts/CARD-CON-0003.md",
        })
        common.save_json(self.manifest, manifest)

        review_cards.promote("CARD-CON-0003", {"SRC-QES-0001"}, dry_run=False)

        text = concept.read_text(encoding="utf-8")
        self.assertNotIn("人工复核前保持 draft", text)
        self.assertIn("状态 stable", text)

    def test_promote_dry_run_leaves_manifest_draft(self):
        concept = self.cards / "concepts" / "CARD-CON-0002.md"
        concept.parent.mkdir(parents=True, exist_ok=True)
        concept.write_text(CARD.replace("CARD-QES-0001", "CARD-CON-0002")
                                 .replace("type: question", "type: concept"),
                           encoding="utf-8")
        manifest = common.load_json(self.manifest)
        manifest["cards"].append({
            "card_id": "CARD-CON-0002", "type": "concept", "status": "draft",
            "title": "会计·第一章 题集", "path": "cards/concepts/CARD-CON-0002.md",
        })
        common.save_json(self.manifest, manifest)

        review_cards.promote("CARD-CON-0002", {"SRC-QES-0001"}, dry_run=True)

        entry = next(c for c in common.load_json(self.manifest)["cards"]
                     if c["card_id"] == "CARD-CON-0002")
        self.assertEqual(entry["status"], "draft", "dry-run 不得写盘")


if __name__ == "__main__":
    unittest.main()

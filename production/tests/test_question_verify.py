"""题卡 ↔ raw 题库核验（question_verify.py）单元测试。

覆盖：单题卡按题库 ID 精确比对、题集卡按摘要前缀对齐、摘要截断按前缀判一致、
真错答被识别、非题库来源跳过。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import question_verify


BANK = {"schema": "questionsbank-backup-v1", "meta": {}, "questions": [
    {"path": "注册会计师/税法/第二章/单选题/q1.json", "data": {
        "id": "aaaa1111bbbb2222", "kind": "注册会计师", "subject": "税法", "chapter": "第二章",
        "type": "单选题",
        "stem": "某企业2026年销售自产货物取得收入100万元，下列各项中正确的是（）。",
        "options": [{"key": "A", "text": "免税", "correct": True},
                    {"key": "B", "text": "减半征收", "correct": False}],
        "answer": "A", "analysis": "解析略"}},
    {"path": "注册会计师/税法/第二章/单选题/q2.json", "data": {
        "id": "cccc3333dddd4444", "kind": "注册会计师", "subject": "税法", "chapter": "第二章",
        "type": "单选题", "stem": "下列各项中，属于增值税视同销售行为的是（）。",
        "options": [{"key": "A", "text": "自产货物用于捐赠", "correct": True},
                    {"key": "B", "text": "外购货物用于集体福利", "correct": False}],
        "answer": "A", "analysis": "解析略"}},
    {"path": "注册会计师/税法/第二章/计算分析题/q3.json", "data": {
        "id": "eeee5555ffff6666", "kind": "注册会计师", "subject": "税法", "chapter": "第二章",
        "type": "计算分析题", "stem": "甲公司为增值税一般纳税人，2026年发生下列业务，请计算应纳增值税。",
        "options": [], "answer": "（1）销项税额=100×13%=13（万元）。\n（2）进项税额=8万元。",
        "analysis": "解析略"}},
]}

SINGLE = """---
card_id: CARD-QES-0001
type: question
title: 单选题·某企业销售自产货物
source_id: SRC-QES-0001
status: draft
created: 2026-12-01
updated: 2026-12-01
---

# 单选题

## 题干
某企业2026年销售自产货物取得收入100万元，下列各项中正确的是（）。

## 选项
- A. 免税 ✅
- B. 减半征收

## 答案
A

## 溯源
- 题库题目 ID：`aaaa1111bbbb2222`
"""

COLLECTION = """---
card_id: CARD-QES-0002
type: question
title: 税法·第二章 题集
source_id: SRC-QES-0001
status: draft
created: 2026-12-01
updated: 2026-12-01
---

# 税法·第二章 题集

| 序号 | 题型 | 题干摘要 | 答案 |
| --- | --- | --- | --- |
| 1 | 单选题 | 某企业2026年销售自产货物取得收入100万元，下列各项中正确的是（） | A |
| 2 | 单选题 | 下列各项中，属于增值税视同销售行为的是（）。 | A |
| 3 | 计算分析题 | 甲公司为增值税一般纳税人，2026年发生下列业务，请计算应纳增值税。 | （1）销项税额=100×13%=13（万元） |
"""


class TestQuestionVerify(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        raw = tmp / "raw" / "question-bank" / "税法.json"
        raw.parent.mkdir(parents=True)
        raw.write_text(json.dumps(BANK, ensure_ascii=False), encoding="utf-8")
        self.cards = tmp / "cards"
        self.cards.mkdir()
        self.tmp = tmp
        self.sources = {"SRC-QES-0001": {"source_id": "SRC-QES-0001", "category": "question-bank",
                                         "raw_path": "raw/question-bank/税法.json"}}
        self._patch = mock.patch.object(common, "ROOT", tmp)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def _card(self, name, text) -> Path:
        path = self.cards / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_single_card_matches_bank(self):
        path = self._card("single.md", SINGLE)
        result = question_verify.verify_card(path, self.sources, {})
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["mode"], "single")

    def test_single_card_wrong_answer_detected(self):
        path = self._card("single.md", SINGLE.replace("\nA\n", "\nB\n"))
        result = question_verify.verify_card(path, self.sources, {})
        self.assertFalse(result["ok"])
        self.assertTrue(any("答案不一致" in p for p in result["problems"]))

    def test_single_card_without_qb_id_flagged(self):
        path = self._card("single.md", SINGLE.replace("- 题库题目 ID：`aaaa1111bbbb2222`", ""))
        result = question_verify.verify_card(path, self.sources, {})
        self.assertFalse(result["ok"])
        self.assertIn("题库题目 ID", result["problems"][0])

    def test_collection_truncated_answer_is_consistent(self):
        path = self._card("collection.md", COLLECTION)
        result = question_verify.verify_card(path, self.sources, {})
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["rows"], 3)
        self.assertGreaterEqual(result["truncated"], 1, "第 3 行为摘要截断，应记 truncated")

    def test_collection_wrong_answer_detected(self):
        path = self._card("collection.md", COLLECTION.replace("| 2 | 单选题 | 下列各项中，属于增值税视同销售行为的是（）。 | A |",
                                                              "| 2 | 单选题 | 下列各项中，属于增值税视同销售行为的是（）。 | B |"))
        result = question_verify.verify_card(path, self.sources, {})
        self.assertFalse(result["ok"])
        self.assertTrue(any("第 2 行答案不一致" in p for p in result["problems"]))

    def test_collection_unmatched_summary_detected(self):
        path = self._card("collection.md", COLLECTION.replace(
            "下列各项中，属于增值税视同销售行为的是（）", "这道题在题库里根本不存在"))
        result = question_verify.verify_card(path, self.sources, {})
        self.assertFalse(result["ok"])
        self.assertTrue(any("无法在题库对齐" in p for p in result["problems"]))

    def test_non_bank_source_skipped(self):
        sources = {"SRC-SLD-0170": {"source_id": "SRC-SLD-0170", "category": "slides",
                                    "raw_path": "raw/slides/x.pptx"}}
        path = self._card("ppt.md", SINGLE.replace("SRC-QES-0001", "SRC-SLD-0170"))
        result = question_verify.verify_card(path, sources, {})
        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])


if __name__ == "__main__":
    unittest.main()

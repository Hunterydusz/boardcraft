"""chapter_split.py 证据窗口切分：装箱边界、标题分组、字数口径、落盘与计划表。

覆盖的是「大教材只喂前 6000 字」这个欠账的修法：窗口宽度必须真的不越界，
标题必须能起新窗口（否则一章被切散后无法判断归属），且切分只写派生层。
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chapter_split as cs
import common


class TestSplitUnits(unittest.TestCase):
    def test_标题单独成单元且正文按空行分段(self):
        text = "## 第一章 存货\n第一段内容。\n\n第二段内容。\n## 第二章 固定资产\n"
        units = cs.split_units(text)
        kinds = [(u["kind"], u["text"]) for u in units]
        self.assertEqual(kinds, [
            ("heading", "## 第一章 存货"),
            ("para", "第一段内容。"),
            ("para", "第二段内容。"),
            ("heading", "## 第二章 固定资产"),
        ])

    def test_空白文本返回空单元(self):
        self.assertEqual(cs.split_units("\n\n   \n"), [])


class TestPackWindows(unittest.TestCase):
    def test_标题起新窗口(self):
        units = cs.split_units("## 甲\n" + "字" * 10 + "\n## 乙\n" + "字" * 10)
        wins = cs.pack_windows(units, target=6000)  # 默认攒够一半才切，10 字不切
        self.assertEqual(len(wins), 1)
        wins = cs.pack_windows(units, target=6000, merge_floor=0)  # 强制见标题即切
        self.assertEqual(len(wins), 2)
        self.assertEqual([w["title"] for w in wins], ["甲", "乙"])

    def test_小页合并成大窗口(self):
        """按页切块的 PDF 每页两三百字：攒够 merge_floor 才切，避免切出一堆过小窗口。"""
        body = "".join(f"## 第 {i} 页\n" + "字" * 300 + "\n" for i in range(1, 11))
        wins = cs.pack_windows(cs.split_units(body), target=1000)
        self.assertLess(len(wins), 10)
        for w in wins[:-1]:  # 尾窗允许偏小；中间窗口至少攒到 target*merge_floor
            self.assertGreaterEqual(w["chars"], 500)

    def test_窗口字数不越界(self):
        units = [{"kind": "para", "text": "字" * 40} for _ in range(10)]
        wins = cs.pack_windows(units, target=100)
        for w in wins:
            self.assertLessEqual(w["chars"], 100)
        # 40 字一段、窗宽 100：两段一窗
        self.assertEqual(len(wins), 5)

    def test_单段超长按句号硬切(self):
        long_para = "。".join(["句子" * 10] * 20) + "。"
        wins = cs.pack_windows([{"kind": "para", "text": long_para}], target=100)
        self.assertGreater(len(wins), 1)
        for w in wins:
            self.assertLessEqual(w["chars"], 100)

    def test_无标题窗口标续上一节(self):
        units = cs.split_units("## 甲\n" + "字" * 60 + "\n\n" + "字" * 60)
        wins = cs.pack_windows(units, target=100)
        self.assertEqual(wins[0]["title"], "甲")
        self.assertTrue(wins[1]["title"].startswith("续 甲"))


class TestAnalyzeAndWrite(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.parsed = root / "parsed"
        (self.parsed / "textbooks").mkdir(parents=True)
        self.source_manifest = root / "manifests" / "source-manifest.json"
        self.source_manifest.parent.mkdir(parents=True)
        self._patches = [
            mock.patch.object(common, "ROOT", root),
            mock.patch.object(common, "PARSED", self.parsed),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _source(self, sid="SRC-T-1", text="## 甲\n" + "字" * 50, category="textbooks"):
        (self.parsed / category / f"{sid}.txt").write_text(text, encoding="utf-8")
        return {"source_id": sid, "original_name": f"{sid}.txt", "category": category,
                "status": "active"}

    def test_大来源标记需切分且首窗覆盖率低(self):
        row = cs.analyze(self._source(text="## 甲\n" + "字" * 100), target=50)
        self.assertEqual(row["status"], "需切分")
        self.assertEqual(row["chars"], 103)  # 含标题 3 字
        self.assertLess(row["first_window_ratio"], 0.6)

    def test_小来源单窗够用(self):
        row = cs.analyze(self._source(text="短文本十个字而已"), target=6000)
        self.assertEqual(row["status"], "单窗够用")
        self.assertEqual(row["windows"], 1)

    def test_无解析文本不报错(self):
        row = cs.analyze({"source_id": "SRC-X", "original_name": "x.pdf", "category": "textbooks"})
        self.assertEqual(row["status"], "无解析文本")
        self.assertEqual(row["chars"], 0)

    def test_落盘窗口带来源头且数量一致(self):
        row = cs.analyze(self._source(text="## 甲\n" + "字" * 200), target=60)
        written = cs.write_chunks(row, target=60)
        self.assertEqual(len(written), row["windows"])
        # written 是相对仓根的 posix 路径，交给 Path 解析，别在代码里硬换反斜杠
        first = (common.ROOT / written[0]).read_text(encoding="utf-8")
        self.assertIn("SRC-T-1 窗口 1/", first)
        self.assertIn("目标窗宽 60", first)

    def test_计划表列出需切分与口径(self):
        rows = [
            cs.analyze(self._source("SRC-T-1", "## 甲\n" + "字" * 200), target=60),
            cs.analyze(self._source("SRC-T-2", "短"), target=60),
        ]
        plan = cs.render_plan(rows, 60)
        self.assertIn("的来源 **1** 份", plan)
        self.assertIn("`SRC-T-1`", plan)
        self.assertIn("单窗够用的来源", plan)

    def test_清单只取active来源(self):
        common.save_json(self.source_manifest, {"sources": [
            {"source_id": "A", "status": "active"},
            {"source_id": "B", "status": "archived"},
        ]})
        self.assertEqual([s["source_id"] for s in cs._active_sources()], ["A"])


if __name__ == "__main__":
    unittest.main()

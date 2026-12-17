"""文本度量与分页预算测试：保证生成层与渲染层共用同一套字宽/行高口径。"""

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import board_gen
import board_pptx
import textmetrics


class TestTextMetrics(unittest.TestCase):
    def test_中文字宽大于半角(self):
        self.assertGreater(textmetrics.char_width("国"), textmetrics.char_width("A"))
        self.assertAlmostEqual(1.0, textmetrics.char_width("国"))
        self.assertAlmostEqual(0.55, textmetrics.char_width("A"))

    def test_折行每行不超宽(self):
        lines = textmetrics.fit_lines("这是很长的一段中文内容" * 6, 24, 400)
        self.assertGreater(len(lines), 1)
        for line in lines:
            self.assertLessEqual(textmetrics.measure(line, 24), 400)

    def test_折行不丢字(self):
        text = "内部控制审计的对象是对财务报告内部控制有效性发表审计意见"
        self.assertEqual(text, "".join(textmetrics.fit_lines(text, 24, 200)))

    def test_截断加省略号(self):
        out = textmetrics.truncate("很长的一段文字" * 10, 20, 120)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(textmetrics.measure(out, 20), 120)

    def test_正文预算落在画布内(self):
        budget = textmetrics.body_budget("普通板书标题")
        self.assertGreater(budget, 200)
        self.assertLess(budget, textmetrics.BOTTOM_LIMIT)

    def test_长标题压缩正文预算(self):
        short = textmetrics.body_budget("短标题")
        long = textmetrics.body_budget("这是一个明显更长的板书标题" * 3)
        self.assertLess(long, short)

    def test_横轴条目高度随折行增长(self):
        self.assertGreater(textmetrics.bullet_height("内容" * 80), textmetrics.bullet_height("短句"))


class TestBudgetChunks(unittest.TestCase):
    def test_条数上限仍然生效(self):
        chunks = board_gen._budget_chunks([f"要点{i}" for i in range(9)],
                                         textmetrics.bullet_height, "标题", limit=6)
        self.assertTrue(all(len(c) <= 6 for c in chunks))
        self.assertEqual(9, sum(len(c) for c in chunks))

    def test_长句按预算提前切页(self):
        long_point = ("内部控制审计的对象是对财务报告内部控制有效性发表审计意见，范围涵盖企业层面控制与业务流程层面控制，"
                      "需结合重要性水平与风险评估结果确定拟测试的控制及其覆盖期间")
        chunks = board_gen._budget_chunks([long_point] * 6, textmetrics.bullet_height, "内部控制审计")
        self.assertGreater(len(chunks), 1)

    def test_切页后每页高度不超预算(self):
        points = ["内控审计流程为：了解内控、确定重要性、识别关键控制、测试控制有效性、评价缺陷并出具报告"] * 7
        title = "企业内部控制审计：范围、测试、缺陷评价与报告"
        budget = textmetrics.body_budget(title)
        for chunk in board_gen._budget_chunks(points, textmetrics.bullet_height, title):
            used = textmetrics.heading_height(title, 2) + sum(
                textmetrics.bullet_height(t) for t in chunk)
            self.assertLessEqual(used, budget + 1e-6)

    def test_易错点按callout高度切页(self):
        pitfalls = ["控制缺陷分为重大缺陷、重要缺陷和一般缺陷，需按严重程度与可能性综合判断"] * 6
        chunks = board_gen._budget_chunks(pitfalls, textmetrics.callout_height, "易错点提示")
        self.assertGreater(len(chunks), 1)

    def test_空列表返回空(self):
        self.assertEqual([], board_gen._budget_chunks([], textmetrics.bullet_height, "t"))


class TestSharedConstants(unittest.TestCase):
    def test_渲染层常量取自度量模块(self):
        self.assertEqual(textmetrics.CANVAS_W, board_pptx.CANVAS_W)
        self.assertEqual(textmetrics.CANVAS_H, board_pptx.CANVAS_H)
        self.assertEqual(textmetrics.BOTTOM_LIMIT, board_pptx.BOTTOM_LIMIT)
        self.assertEqual(textmetrics.BODY_SIZE, board_pptx.BODY_SIZE)

    def test_生成的分页渲染不溢出(self):
        """生成层按预算切出的页，渲染层必须判不溢出（同一口径的端到端校验）。"""
        sections = {
            "points": ["所得税暂时性差异按是否可转回分为应纳税暂时性差异与可抵扣暂时性差异两类"] * 7,
            "pitfalls": ["商誉初始确认产生的应纳税暂时性差异不确认递延所得税负债"] * 6,
            "tip": [],
        }
        slides, _ = board_gen._build_slides("所得税（上篇）：计税基础、暂时性差异与递延税项确认", sections)
        palette = board_pptx._theme({"theme": {"mode": "light"}, "meta": {}})
        for slide in slides:
            svg = board_pptx.slide_to_svg(slide, palette)
            self.assertNotIn("超出画布", svg, f"{slide['title']} 溢出")


class TestCalloutSplit(unittest.TestCase):
    """易错点拆框宽时每条必须带标签，不许出现无主语残句。"""

    def test_超框宽按标签拆且每条带前缀(self):
        items = ["房产税征税范围易错：农村房屋不征房产税，仅城市、县城、建制镇、工矿区经营性房产纳入征税。"]
        pieces = board_gen._split_callout_items(items)
        self.assertGreater(len(pieces), 1)
        for piece in pieces:
            self.assertTrue(piece.startswith("房产税征税范围易错："), piece)

    def test_无标签长句按分号拆句(self):
        items = ["产权出典的由承典人缴纳；产权未确定的由代管人或使用人缴纳并承担相应义务"]
        pieces = board_gen._split_callout_items(items)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) >= 4 for p in pieces))

    def test_短句原样保留且不重复标签(self):
        items = ["控制缺陷分重大、重要和一般缺陷"]
        self.assertEqual(items, board_gen._split_callout_items(items))

    def test_无句读分界不硬切(self):
        long_text = "企业所得税法规定符合条件的居民企业之间的股息红利等权益性投资收益为免税收入不征企业所得税"
        self.assertEqual([long_text], board_gen._split_callout_items([long_text]))


if __name__ == "__main__":
    unittest.main()

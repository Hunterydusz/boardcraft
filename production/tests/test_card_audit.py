"""卡片证据覆盖体检（card_audit.py）单元测试。

覆盖三件事：比对归一化、要点词条抽取、算式自检；以及 audit_text 的覆盖判定。
不读写真实 ``cards/ manifests/ parsed/``，与 source 相关的能力用纯文本入参验证。
"""

import unittest
from pathlib import Path
from unittest import mock

import card_audit

CARD = """---
card_id: CARD-CON-9001
type: concept
title: 权益法示例
source_id: SRC-TXT-9001
status: draft
---

# 权益法示例

## 核心要点
- 顺流交易确认处置损益，例：700×38%=266万元。
- 逆流交易按调整后净利润确认投资收益，例：3200-1000=2200万元。
- 其他综合收益按持股比例调整，例：1500×25%=375万元。

## 溯源
- 来源：[SRC-TXT-9001](../../raw/textbooks/x.pdf)
- 依据范围：证据窗口 3（3773 字，目标窗宽 6000）
"""

SOURCE = """顺流交易中投资方确认全部利得700万元，归属于投资方的部分按38%计算为266万元；
逆流交易时应以调整后净利润（3200万元扣除未实现损益1000万元后为2200万元）为基础；
被投资单位其他综合收益变动1500万元，按25%比例确认375万元。
"""


class TestNormalize(unittest.TestCase):
    def test_去空白与全半角标点(self):
        self.assertEqual(card_audit._norm("1 500，万元。"), "1500万元")
        self.assertEqual(card_audit._norm("（甲）“乙”"), "甲乙")

    def test_全角数字与百分号(self):
        self.assertEqual(card_audit._norm("３８％"), "38%")

    def test_OCR把破折号读成一一时仍视作同串(self):
        # 原文「资本公积一一其他资本公积」vs 卡片「资本公积——其他资本公积」
        self.assertEqual(card_audit._norm("资本公积一一其他资本公积"),
                         card_audit._norm("资本公积——其他资本公积"))

    def test_长短横线归一(self):
        self.assertEqual(card_audit._norm("长期股权投资--损益调整"),
                         card_audit._norm("长期股权投资——损益调整"))

    def test_OCR把单个破折号读成一仍算命中(self):
        # 原文「产品一市场战略组合」，卡片写「产品—市场战略组合」
        body = '- 安索夫“产品—市场战略组合”矩阵\n'
        res = card_audit.audit_text('CARD-X', body, '安索夫的产品一市场战略组合矩阵如下')
        self.assertEqual(res['misses'], [])

    def test_破折号变体只作用于术语不污染常用字(self):
        # 「统一市场」里的「一」是词素，不该被当成破折号：归一化保持原样
        self.assertEqual(card_audit._norm("统一市场"), "统一市场")

    def test_OCR在科目名中插省略号仍视作同串(self):
        # 原文「长期借款一一…利息调整」vs 卡片「长期借款——利息调整」
        self.assertEqual(card_audit._norm("长期借款一一…利息调整"),
                         card_audit._norm("长期借款——利息调整"))


class TestTokens(unittest.TestCase):
    def test_抽数字与引号术语(self):
        tokens = card_audit.extract_tokens("借“长期股权投资——损益调整”266万元，按25%计算")
        self.assertIn("266", tokens)
        self.assertIn("25%", tokens)
        self.assertIn("长期股权投资——损益调整", tokens)

    def test_不抽过短的引号内容(self):
        self.assertEqual(card_audit.extract_tokens("谓之“是”"), [])

    def test_否定语境里的引号不算证据词条(self):
        # 易错点常把错误记法加引号提醒，那不是对原文的主张
        tokens = card_audit.extract_tokens("决策门包括继续推进、终止或修改三种，不可只记“继续或终止”")
        self.assertEqual(tokens, [])

    def test_否定说法后的引号不计(self):
        tokens = card_audit.extract_tokens("不是“继续或终止”这一种，还有重新修改")
        self.assertEqual(tokens, [])

    def test_易混句里的两个术语仍要抽(self):
        # 「易混淆 A 与 B」只是提示比较，两个都是原文主张，不能借语境把它们藏掉
        tokens = card_audit.extract_tokens("易混淆“可自由使用货币”与“可自由兑换货币”")
        self.assertIn("可自由使用货币", tokens)
        self.assertIn("可自由兑换货币", tokens)

    def test_正常引号术语仍要抽(self):
        tokens = card_audit.extract_tokens("按“专业化程度低、地理分布程度中”进入")
        self.assertIn("专业化程度低、地理分布程度中", tokens)


class TestArithmetic(unittest.TestCase):
    def test_正确算式不报错(self):
        self.assertEqual(card_audit.check_arithmetic("例：700×38%=266万元；1500×25%=375万元"), [])

    def test_百分号算式算错要报(self):
        problems = card_audit.check_arithmetic("例：700×38%=270万元")
        self.assertEqual(len(problems), 1)
        self.assertIn("266", problems[0])

    def test_减法算式算错要报(self):
        problems = card_audit.check_arithmetic("回冲 420-400=30万元")
        self.assertEqual(len(problems), 1)

    def test_带括号的复合式不误报(self):
        self.assertEqual(card_audit.check_arithmetic("3200-(1000-600)=2800万元"), [])

    def test_千分位空格不误报(self):
        # 卡片按教材写法留千分位空格：「10 500×80%=8 400」
        self.assertEqual(card_audit.check_arithmetic("例中10 500×80%=8 400万元"), [])
        self.assertEqual(card_audit.check_arithmetic("38 000×20%=7 600万元"), [])

    def test_除法链尾巴不误报(self):
        # 「240×5.5/5-240=24」按 / 截断后剩「5-240=24」，口径不同，跳过不报
        self.assertEqual(card_audit.check_arithmetic("调整增加股数=240×5.5/5-240=24万股"), [])

    def test_千分位空格里真算错仍要报(self):
        problems = card_audit.check_arithmetic("10 500×80%=8 300万元")
        self.assertEqual(len(problems), 1)


class TestAuditText(unittest.TestCase):
    def test_要点都有原文支撑时覆盖满(self):
        r = card_audit.audit_text("CARD-CON-9001", CARD, SOURCE)
        self.assertEqual(r["coverage"], 1.0, r["misses"])
        self.assertEqual(r["arithmetic"], [])
        self.assertEqual(r["points"], 3)

    def test_原文没有的数字记为未命中(self):
        r = card_audit.audit_text("CARD-CON-9001", CARD, SOURCE.replace("375", "370"))
        self.assertTrue(r["misses"])
        self.assertLess(r["coverage"], 1.0)
        self.assertTrue(any("375" in m["token"] for m in r["misses"]))

    def test_算式错误单独报(self):
        body = CARD.replace("700×38%=266", "700×38%=300")
        r = card_audit.audit_text("CARD-CON-9001", body, SOURCE)
        self.assertTrue(r["arithmetic"])

    def test_科目名账页写法的横线与教材行文不匹配时仍算命中(self):
        # 卡片写「应付债券—面值」，教材行文写「「应付债券」科目的「面值」明细科目」：
        # 横线不承载语义，去掉后能对上就不该判成未命中
        body = CARD.replace("- 借“长期股权投资——损益调整”266万元",
                           "- 借“应付债券—面值”合同负债，同时“应付债券——利息调整”不予确认")
        source = SOURCE + "\n企业按“应付债券”科目的“面值”明细科目，实际收到的金额计入。\n"
        r = card_audit.audit_text("CARD-CON-9001", body, source)
        self.assertFalse([m for m in r["misses"] if "面值" in m["token"]], r["misses"])

    def test_原文丢了百分号仍算命中(self):
        # 表格 OCR 常见「12.5 37.5 50」，卡里写「12.5%」
        r = card_audit.audit_text("CARD-CON-9001",
                                  CARD.replace("1500×25%=375", "1500×25%=375，分摊比例25%"),
                                  SOURCE.replace("25%", "25"))
        self.assertFalse([m for m in r["misses"] if m["token"] == "25%"], r["misses"])

    def test_溯源区路径不参与比对(self):
        # 「## 溯源」里的文件名 / 链接若混进要点池，会凭空造出未命中
        r = card_audit.audit_text("CARD-CON-9001", CARD, SOURCE)
        self.assertEqual(r["points"], 3)

    def test_stable卡提示语里的溯源字样不吃掉正文(self):
        # 晋升后的提示语写着「已人工回查「## 溯源」…」，按子串切会把整段正文切没，
        # 结果是「要点 0 / 覆盖 100%」的假达标
        stable = CARD.replace(
            "> 要点由 LLM 依据原始材料抽取，人工复核前保持 draft。",
            "> 要点由 LLM 依据原始材料抽取，已人工回查「## 溯源」的证据范围，状态 stable。",
        )
        r = card_audit.audit_text("CARD-CON-9001", stable, SOURCE)
        self.assertEqual(r["points"], 3)


class TestAuditCard(unittest.TestCase):
    def test_窗口取不到原文时报错而非放行(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CARD-CON-9001-权益法示例.md"
            path.write_text(CARD, encoding="utf-8")
            with mock.patch.object(card_audit, "_window_text", return_value=None):
                r = card_audit.audit_card(path, 0.9)
        self.assertFalse(r["passed"])
        self.assertIn("取不到", r["error"])

    def test_出窗词条不算编造(self):
        # 本窗没有、但全书别处有：属证据范围不足，不是卡片编造
        body = '- 我国《企业内部控制基本规范》于2008年印发\n'
        res = card_audit.audit_text('CARD-X', body, '本章只讲内部控制要素',
                                    book_text='本章只讲内部控制要素；另见财政部2008年印发的文件')
        self.assertEqual(res['misses'], [])
        self.assertEqual(len(res['out_of_window']), 1)
        self.assertEqual(res['coverage'], 1.0)

    def test_全书都没有的数字仍算未命中(self):
        body = '- 案例2.6中专家建议进入细分市场\n'
        res = card_audit.audit_text('CARD-X', body, '本窗原文', book_text='全书原文，没有任何案例编号')
        self.assertEqual(len(res['misses']), 1)
        self.assertLess(res['coverage'], 1.0)

    def test_不传全书原文时行为不变(self):
        body = '- 2008年印发\n'
        res = card_audit.audit_text('CARD-X', body, '本窗原文')
        self.assertEqual(len(res['misses']), 1)
        self.assertEqual(res['out_of_window'], [])

    def test_覆盖不足判不通过(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CARD-CON-9001-权益法示例.md"
            path.write_text(CARD, encoding="utf-8")
            with mock.patch.object(card_audit, "_window_text", return_value="完全无关的原文内容"):
                r = card_audit.audit_card(path, 0.9)
        self.assertFalse(r["passed"])
        self.assertLess(r["coverage"], 0.9)

    def test_跨窗证据范围按区间合并原文(self):
        # 卡片写「证据窗口 150–153」时，证据应取四窗合并文本，而不是只看 150
        import tempfile

        body = CARD.replace("依据范围：证据窗口 3", "依据范围：证据窗口 3–5")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CARD-CON-9001-权益法示例.md"
            path.write_text(body, encoding="utf-8")
            with mock.patch.object(card_audit, "_window_text",
                                   side_effect=lambda sid, i: "" if i == 3 else SOURCE):
                r = card_audit.audit_card(path, 0.9)
        self.assertEqual(r["coverage"], 1.0, r["misses"])
        self.assertIn("窗口 3–5", r["scope"])

    def test_跨窗超上限直接报错(self):
        import tempfile

        body = CARD.replace("依据范围：证据窗口 3", "依据范围：证据窗口 3–12")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CARD-CON-9001-权益法示例.md"
            path.write_text(body, encoding="utf-8")
            r = card_audit.audit_card(path, 0.9)
        self.assertFalse(r["passed"])
        self.assertIn("上限", r["error"])

    def test_跨窗里有一窗取不到原文时报错(self):
        import tempfile

        body = CARD.replace("依据范围：证据窗口 3", "依据范围：证据窗口 3–4")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CARD-CON-9001-权益法示例.md"
            path.write_text(body, encoding="utf-8")
            with mock.patch.object(card_audit, "_window_text",
                                   side_effect=lambda sid, i: SOURCE if i == 3 else None):
                r = card_audit.audit_card(path, 0.9)
        self.assertFalse(r["passed"])
        self.assertIn("取不到", r["error"])


class TestNormNumbers(unittest.TestCase):
    """中文数字写法归一：教材「三十日内」↔ 卡片「30 日」不能互相判未命中。"""

    def test_中文数字转阿拉伯(self):
        self.assertEqual(card_audit._norm("三十日内办理"), "30日内办理")
        self.assertEqual(card_audit._norm("百分之二十五以内"), "25%以内")
        self.assertEqual(card_audit._norm("一百二十万元"), "120万元")

    def test_单字数字不误伤常用词(self):
        # 长度 1 的中文数字不转，否则「一致」「一般」「一些」会被改成「1致」
        self.assertEqual(card_audit._norm("一致、一般、一些"), "一致一般一些")

    def test_卡片写阿拉伯原文写中文仍命中(self):
        body = "## 要点\n\n- 开业登记：自领取营业执照之日起 30 日内办理（百分之五十 以上）\n"
        source = "纳税人自领取营业执照之日起三十日内办理开业登记，持股百分之五十以上。"
        r = card_audit.audit_text("CARD-CON-9002", body, source)
        self.assertEqual(r["misses"], [])
        self.assertEqual(r["coverage"], 1.0)


class TestMetaPoints(unittest.TestCase):
    """素材挂载 / 溯源路径行不是知识要点，不能算进覆盖率分母。"""

    def test_素材挂载行不计入要点(self):
        body = (
            "## 要点\n\n"
            "- 收入确认分五步：识别合同、识别义务、确定价格、分摊价格、确认收入\n"
            "- 素材：raw/assets/revenue-five-steps.png｜caption：收入确认五步法流程示意｜来源：自制\n"
            "- 依据范围：证据窗口 12\n"
        )
        points = card_audit._body_points(body)
        self.assertEqual(len(points), 1)
        self.assertFalse(any("raw/assets" in p for p in points))

    def test_图文卡不再因素材行判低覆盖(self):
        body = (
            "## 要点\n\n"
            "- 收入确认五步法\n"
            "- 素材：raw/assets/x.png｜caption：流程示意\n"
        )
        source = "收入确认分为五个步骤：识别与客户订立的合同……"
        r = card_audit.audit_text("CARD-TOP-9003", body, source)
        self.assertNotIn(0.0, [r["coverage"]])


if __name__ == "__main__":
    unittest.main()

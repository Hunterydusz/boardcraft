"""text_clean：parsed 清洗层的行为约束。

红线：只动 parsed 缓存，不回写 raw；宁可不删，也不能把系数表当噪声删掉。
"""
import unittest

import text_clean


class TestWatermark(unittest.TestCase):
    def test_独占一行的水印整行删除(self):
        text = "# head\n正文第一段。\n高端押题加VX：ks100211\n正文第二段。\n"
        out, st = text_clean.clean_text(text)
        self.assertEqual(st["watermark_lines"], 1)
        self.assertNotIn("ks100211", out)
        self.assertIn("正文第一段", out)

    def test_行内水印片段被抠掉且不留断句(self):
        # 实况：句子中间被塞进「高端押题加 VX ：  II」
        text = "企业与企业之间的一次性交易关系，而是相 高端押题加 VX ：  II  对稳定的长期合作关系。\n"
        out, st = text_clean.clean_text(text)
        self.assertGreaterEqual(st["watermark_inline"], 1)
        self.assertNotIn("押题", out)
        self.assertIn("对稳定的长期合作关系", out)


class TestNoiseLine(unittest.TestCase):
    def test_带乱码符号的短行删除(self):
        text = "正常正文一行。\n@，：000孬轳骁了@诫、\n又一行正文。\n"
        out, st = text_clean.clean_text(text)
        self.assertEqual(st["noise_lines"], 1)
        self.assertNotIn("孬轳骁", out)

    def test_系数表这类无汉字行必须保留(self):
        # 财管复利现值系数表：汉字占比极低，但没有乱码符号，删了就是毁数据
        text = "复利现值系数表 (P/F,i,n)\n1  0.9901  0.9803\n2  0.9804  0.9612\n"
        out, st = text_clean.clean_text(text)
        self.assertEqual(st["noise_lines"], 0)
        self.assertIn("0.9901", out)


class TestHeader(unittest.TestCase):
    def test_高频重复短行按页眉删除(self):
        body = "".join(f"第十四章 租赁\n第{i}页正文内容。\n" for i in range(60))
        out, st = text_clean.clean_text(body, header_freq=50)
        self.assertGreaterEqual(st["header_lines"], 60)
        self.assertNotIn("第十四章 租赁", out)
        self.assertIn("第59页正文内容", out)

    def test_页锚点不当页眉删(self):
        body = "".join(f"<!-- 第 {i} 页 -->\n正文{i}。\n" for i in range(60))
        out, st = text_clean.clean_text(body, header_freq=50)
        self.assertEqual(st["header_lines"], 0)
        self.assertIn("<!-- 第 3 页 -->", out)


class TestApply(unittest.TestCase):
    def test_已清洗的文本不重复处理(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "SRC-TXT-9999.txt"
            stat1 = text_clean.clean_file(p, apply=False) if False else None  # noqa: F841
            p.write_text("# head\n高端押题加VX\n正文。\n", encoding="utf-8")
            r1 = text_clean.clean_file(p, apply=True)
            self.assertFalse(r1.get("skipped"))
            self.assertIn("文本清洗：v1", p.read_text(encoding="utf-8"))
            r2 = text_clean.clean_file(p, apply=True)
            self.assertTrue(r2.get("skipped"))


if __name__ == "__main__":
    unittest.main()
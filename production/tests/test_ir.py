"""统一文档 IR（scripts/ir.py）单元测试。"""

import unittest

import ir


def _doc():
    blocks = [
        ir.heading("第十七章 收入", 1, line=1),
        ir.para("收入是指……", line=2),
        ir.table([["项目", "合同资产", "应收账款"]], para=3),
        ir.diagram("mermaid", [{"id": "n1", "label": "识别合同"}], [], line=9),
    ]
    return ir.build_doc("SRC-TXT-0001", "markdown", blocks)


class TestIR(unittest.TestCase):
    def test_必填与块校验(self):
        doc = _doc()
        self.assertEqual([], ir.validate_doc(doc))
        self.assertEqual("SRC-TXT-0001", doc["source_id"])
        self.assertIn("# 第十七章 收入", doc["text"])

    def test_非法块被抓(self):
        doc = _doc()
        doc["blocks"].append({"type": "unknown", "text": "x", "anchor": {}})
        doc["blocks"].append({"type": "para", "text": "", "anchor": {}})
        errors = ir.validate_doc(doc)
        self.assertTrue(any("类型非法" in e for e in errors))
        self.assertTrue(any("文本为空" in e for e in errors))

    def test_统计(self):
        counts = ir.stats(_doc())
        self.assertEqual(4, counts["blocks"])
        self.assertEqual(1, counts["heading"])
        self.assertEqual(1, counts["table"])
        self.assertEqual(1, counts["diagram"])


if __name__ == "__main__":
    unittest.main()

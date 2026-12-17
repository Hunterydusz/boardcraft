"""BOM 专用导入通道（scripts/bom_import.py）单元测试。"""

import json
import tempfile
import unittest
from pathlib import Path

import bom_import
import board_gen


BOM = {
    "schemaVersion": "1.0.0",
    "root": {
        "id": "ACC26.C17",
        "type": "chapter",
        "title": "收入、费用和利润",
        "children": [
            {
                "id": "ACC26.C17.S01",
                "type": "section",
                "title": "收入",
                "children": [
                    {
                        "id": "ACC26.C17.S01.G01",
                        "type": "group",
                        "title": "收入的定义及其分类",
                        "children": [
                            {
                                "id": "ACC26.C17.S01.G01.K001",
                                "type": "topic",
                                "title": "收入的定义与适用范围",
                                "points": ["定义：日常活动中形成的", "不适用：租金"],
                            }
                        ],
                    },
                    {
                        "id": "ACC26.C17.S01.K002",
                        "type": "topic",
                        "title": "收入确认的核心原则",
                        "points": ["控制权转移时确认"],
                    },
                ],
            }
        ],
    },
}


class TestBomImport(unittest.TestCase):
    def test_卡片数量与来源(self):
        result = bom_import.build(BOM)
        self.assertEqual(3, len(result["cards"]), "1 topic + 2 concept")
        self.assertTrue(result["sourceId"].startswith("SRC-BOM-"))
        self.assertIn("CARD-TOP-B17", result["cards"])
        concept = result["cards"]["CARD-CON-B17-001"]
        self.assertIn("origin: bom", concept)
        self.assertIn("## 核心要点", concept)

    def test_板书结构可过V4_lint(self):
        result = bom_import.build(BOM)
        board = result["boards"]["ACC26.C17.S01"]
        self.assertEqual("bom", board["meta"]["origin"])
        errors = [i for i in board_gen.lint_board(board, set(result["cards"]),
                                                   {result["sourceId"]}, set())
                  if i.startswith("[ERROR]")]
        self.assertEqual([], errors)
        self.assertEqual("mindmap", board["slides"][0]["layout"])
        self.assertEqual(3, len(board["slides"]), "结构页 + 2 个知识点页")

    def test_命令行落盘(self):
        with tempfile.TemporaryDirectory() as tmp:
            bom_path = Path(tmp) / "ACC26.C17.json"
            bom_path.write_text(json.dumps(BOM, ensure_ascii=False), encoding="utf-8")
            code = bom_import.main(["--bom", str(bom_path), "--outdir", tmp, "--check"])
            self.assertEqual(0, code)
            out = Path(tmp) / "ACC26.C17"
            self.assertEqual(3, len(list((out / "cards").glob("*.md"))))
            self.assertEqual(1, len(list((out / "boards").glob("*.json"))))
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual("ACC26.C17", manifest["chapterId"])


if __name__ == "__main__":
    unittest.main()

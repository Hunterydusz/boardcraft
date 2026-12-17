"""板书契约 Lint（board_gen.lint_board）单元测试。"""

import unittest

import board_gen


def _board(bullets=1, layout="list"):
    elements = [{"type": "heading", "text": "标题", "level": 2}]
    for i in range(bullets):
        elements.append({"type": "bullet", "text": f"要点{i + 1}", "level": 1, "highlight": False})
    return {
        "meta": {
            "title": "标题",
            "source_card_ids": ["CARD-X"],
            "source_ids": ["SRC-X"],
            "created": "2026-12-12",
            "version": "v0.1",
        },
        "slides": [{
            "slide_id": "SLD-001",
            "title": "标题",
            "layout": layout,
            "elements": elements,
        }],
    }


CARDS = {"CARD-X"}
SOURCES = {"SRC-X"}


class TestLintBoard(unittest.TestCase):
    def _lint(self, board, cards=CARDS, sources=SOURCES, values=None):
        return board_gen.lint_board(board, cards, sources, registered_values=set() if values is None else values)

    def test_valid_board_has_no_error(self):
        issues = self._lint(_board())
        self.assertFalse(any(i.startswith("[ERROR]") for i in issues), issues)

    def test_missing_meta_field_is_error(self):
        board = _board()
        del board["meta"]["title"]
        issues = self._lint(board)
        self.assertTrue(any("缺少必填字段" in i and "[ERROR]" in i for i in issues))

    def test_unknown_layout_is_error(self):
        board = _board(layout="not-a-layout")
        issues = self._lint(board)
        self.assertTrue(any("非法布局" in i for i in issues))

    def test_too_many_bullets_is_error(self):
        board = _board(bullets=7)
        issues = self._lint(board)
        self.assertTrue(any("超过上限" in i for i in issues))

    def test_unregistered_card_is_error(self):
        board = _board()
        board["meta"]["source_card_ids"] = ["CARD-GHOST"]
        issues = self._lint(board, cards=set())
        self.assertTrue(any("未在卡片清单登记" in i for i in issues))

    def test_unknown_element_type_is_error(self):
        board = _board()
        board["slides"][0]["elements"].append({"type": "mystery", "text": "x"})
        issues = self._lint(board)
        self.assertTrue(any("未知元素类型" in i for i in issues))

    def test_unregistered_tax_rate_is_warn_not_error(self):
        board = _board()
        board["slides"][0]["elements"].append(
            {"type": "bullet", "text": "增值税税率 13%，适用一般纳税人", "level": 1, "highlight": False}
        )
        # 登记集含其他税率但不含 13%：未登记税率应 WARN，不臆断为 ERROR
        issues = self._lint(board, values={"9%"})
        self.assertTrue(any("13%" in i and "[WARN]" in i for i in issues))
        self.assertFalse(any("13%" in i and "[ERROR]" in i for i in issues))

    def test_asset_path_traversal_is_error(self):
        board = _board()
        board["slides"][0]["elements"].append({"type": "asset", "asset_path": "../secret.png"})
        issues = self._lint(board)
        self.assertTrue(any("路径越界" in i for i in issues))

    def test_asset_ref_structured_parsed(self):
        ref = board_gen._parse_asset_ref(
            "素材：raw/assets/a.png｜caption：流程示意｜source：SRC-AST-0001"
        )
        self.assertEqual(ref["asset_path"], "raw/assets/a.png")
        self.assertEqual(ref["caption"], "流程示意")
        self.assertEqual(ref["source_id"], "SRC-AST-0001")

    def test_asset_ref_markdown_parsed(self):
        ref = board_gen._parse_asset_ref("![图注](raw/assets/b.png)")
        self.assertEqual(ref["asset_path"], "raw/assets/b.png")
        self.assertEqual(ref["caption"], "图注")
        self.assertEqual(ref["source_id"], "")

    def _asset_card(self, body):
        return {
            "entry": {"card_id": "CARD-X"},
            "meta": {"type": "topic", "title": "标题"},
            "body": body,
        }

    def test_build_board_emits_asset_slide(self):
        body = (
            "## 核心要点\n- 要点一\n\n"
            "## 素材引用\n"
            "- 素材：raw/assets/revenue-five-steps.png｜caption：五步法示意｜source：SRC-AST-0001\n"
        )
        board = board_gen.build_board([self._asset_card(body)], "标题")
        asset_slides = [
            s for s in board["slides"]
            if any(e.get("type") == "asset" for e in s["elements"])
        ]
        self.assertEqual(len(asset_slides), 1)
        asset = [e for e in asset_slides[0]["elements"] if e["type"] == "asset"][0]
        self.assertEqual(asset["asset_path"], "raw/assets/revenue-five-steps.png")
        self.assertEqual(asset["source_id"], "SRC-AST-0001")

    def test_asset_missing_file_is_warn(self):
        board = _board()
        board["slides"][0]["elements"].append(
            {"type": "asset", "asset_path": "raw/assets/does-not-exist.png"}
        )
        issues = self._lint(board)
        self.assertTrue(any("素材文件不存在" in i and "[WARN]" in i for i in issues))
        self.assertFalse(any("素材文件不存在" in i and "[ERROR]" in i for i in issues))

    def test_asset_unregistered_source_is_error(self):
        board = _board()
        board["slides"][0]["elements"].append(
            {"type": "asset", "asset_path": "raw/assets/a.png", "source_id": "SRC-AST-9999"}
        )
        issues = self._lint(board)
        self.assertTrue(any("未在来源清单登记" in i and "[ERROR]" in i for i in issues))


if __name__ == "__main__":
    unittest.main()

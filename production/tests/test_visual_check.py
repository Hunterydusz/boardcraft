"""视觉检查器 asset 素材路径规范化单元测试。"""

import unittest

from tests._support import requires_private_data

import visual_check


def _board(asset_path):
    return {
        "meta": {"title": "标题"},
        "slides": [{
            "slide_id": "SLD-001",
            "title": "标题",
            "layout": "list",
            "elements": [
                {"type": "heading", "text": "标题", "level": 2},
                {"type": "asset", "asset_path": asset_path, "caption": "示意"},
            ],
        }],
    }


@requires_private_data
class TestVisualAsset(unittest.TestCase):
    def test_real_asset_with_raw_prefix_not_residual(self):
        # 真实素材以 raw/assets/ 前缀引用：规范化后应能命中，不报残留
        issues = visual_check.static_check(_board("raw/assets/revenue-five-steps.png"))
        residual = [i for i in issues if i["rule"] == "placeholder_residual"]
        self.assertEqual(residual, [], issues)

    def test_real_asset_with_assets_prefix_not_residual(self):
        issues = visual_check.static_check(_board("assets/revenue-five-steps.png"))
        residual = [i for i in issues if i["rule"] == "placeholder_residual"]
        self.assertEqual(residual, [], issues)

    def test_missing_asset_reported_residual(self):
        issues = visual_check.static_check(_board("raw/assets/does-not-exist.png"))
        residual = [i for i in issues if i["rule"] == "placeholder_residual"]
        self.assertTrue(any("asset 素材缺失" in i["detail"] for i in residual), issues)


if __name__ == "__main__":
    unittest.main()

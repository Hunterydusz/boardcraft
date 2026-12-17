"""KML → 板书 demo 的回归测试。

守两件事：

1. **求值器是白名单，不是 eval**——`__import__`、属性访问、下标必须被拒，
   否则 demo 会在不知不觉中变成 T804 的反面教材；
2. **生成的板书真能过 `board_gen.lint_board`**（真实卡片/来源清单），
   并且数字确实来自公式求值、带 `calc` 溯源块。

依赖 `data/`（私有仓），公开集不含，按 `_support.requires_private_data` 跳过。
"""

import sys
import unittest
from pathlib import Path

PRODUCTION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PRODUCTION / "scripts"))

import board_gen  # noqa: E402
import common  # noqa: E402
import kp_board_demo as demo  # noqa: E402

from tests._support import requires_private_data  # noqa: E402


class TestEvalWhitelist(unittest.TestCase):
    def test_四则与幂(self):
        self.assertEqual(demo.eval_expr("a - b", {"a": 10, "b": 4}), 6)
        self.assertEqual(demo.eval_expr("(a - b) / 2", {"a": 10, "b": 4}), 3)
        self.assertEqual(demo.eval_expr("a * b ** 2", {"a": 2, "b": 3}), 18)
        self.assertEqual(demo.eval_expr("-a", {"a": 5}), -5)

    def test_拒绝导入与属性访问(self):
        for expr in ("__import__('os').system('dir')", "a.__class__", "a[0]"):
            with self.subTest(expr=expr):
                with self.assertRaises((demo.DemoError, SyntaxError)):
                    demo.eval_expr(expr, {"a": 1})

    def test_缺入参报错而不是猜(self):
        with self.assertRaises(demo.DemoError):
            demo.eval_expr("a + missing", {"a": 1})

    def test_除零报错(self):
        with self.assertRaises(demo.DemoError):
            demo.eval_expr("a / b", {"a": 1, "b": 0})


@requires_private_data
class TestDemoBoard(unittest.TestCase):
    """真实考点 → 板书 → lint。数据缺失时整类跳过。"""

    KP = "kp-acc-19-02"

    @classmethod
    def setUpClass(cls):
        """本地完整仓给出强校验；CI / 精简仓数据不足时整类跳过，不判红。

        CI 会 checkout 带 manifests 的精简集（装饰器判据失效），但卡片清单里
        未必有能对上考点的卡片，这时 ``_pick_card`` 抛 DemoError——那是数据
        缺口，不是代码缺陷，按跳过处理。
        """
        try:
            cls.data_root = demo.resolve_data_root()
            cls.kp = demo.load_kp(cls.data_root, cls.KP)
            cls.registry = demo.load_registry(cls.data_root)
            manifest = common.load_json(common.CARD_MANIFEST)
            cls.known_cards = {c["card_id"] for c in manifest["cards"]}
            cls.card = demo._pick_card(manifest["cards"], None, cls.kp["title"])
            cls.known_sources = {s["source_id"]
                                 for s in common.load_json(common.SOURCE_MANIFEST)["sources"]}
        except demo.DemoError as exc:
            raise unittest.SkipTest(f"数据不足，跳过 demo 强校验：{exc}") from exc

    def _build(self):
        formulas = demo.formulas_for(self.registry, self.KP)
        self.assertTrue(formulas, "注册表里应有该考点的公式")
        board, calcs = demo.build_board(self.kp, self.card, formulas, self.data_root)
        return board, calcs

    def test_板书过结构门禁(self):
        board, _ = self._build()
        issues = board_gen.lint_board(board, self.known_cards, self.known_sources)
        errors = [i for i in issues if i.startswith("[ERROR]")]
        self.assertEqual(errors, [], "demo 版书出现结构错误")

    def test_至少三页且编号连续(self):
        board, _ = self._build()
        self.assertGreaterEqual(len(board["slides"]), 3)
        for i, slide in enumerate(board["slides"], start=1):
            self.assertEqual(slide["slide_id"], f"SLD-{i:03d}")

    def test_数字带calc块且与本条公式一致(self):
        _, calcs = self._build()
        self.assertTrue(calcs)
        for calc in calcs:
            self.assertEqual(calc["calc"]["formula_id"], "acc-deferred-tax")
            self.assertAlmostEqual(calc["value"], 50_000.0, places=2)

    def test_溯源字段指向真实卡片与来源(self):
        board, _ = self._build()
        meta = board["meta"]
        self.assertIn(meta["source_card_ids"][0], self.known_cards)
        for sid in meta["source_ids"]:
            self.assertIn(sid, self.known_sources)


if __name__ == "__main__":
    unittest.main()

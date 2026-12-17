"""门禁总入口 check_all.py 的选择与退出码聚合。"""

import sys
import unittest
from unittest.mock import patch

import check_all


class TestGateSelection(unittest.TestCase):
    def test_only_filters(self):
        names = [g[0] for g in check_all._select("lint,rag", "")]
        self.assertEqual(names, ["lint", "rag"])

    def test_skip_filters(self):
        names = [g[0] for g in check_all._select("", "skill,bot")]
        # 七道门禁：跳过 skill/bot 后剩 ruff / lint / tests / rag / license
        # （ruff 与公开仓 public-ci 第一道同口径；license 见 DEC-0007）
        self.assertEqual(names, ["ruff", "lint", "tests", "rag", "license"])

    def test_unknown_gate_rejected(self):
        with self.assertRaises(SystemExit):
            check_all._select("nope", "")


class TestExitCodeAggregation(unittest.TestCase):
    def _run(self, argv):
        with patch.object(sys, "argv", ["check_all.py", *argv]):
            check_all.main()

    def test_failing_gate_exits_nonzero(self):
        fake = [("bad", ["-c", "raise SystemExit(3)"], False)]
        with patch.object(check_all, "GATES", fake):
            with self.assertRaises(SystemExit) as ctx:
                self._run(["--quiet"])
        self.assertEqual(ctx.exception.code, 1)

    def test_passing_gate_exits_clean(self):
        fake = [("ok", ["-c", "print('ok')"], False)]
        with patch.object(check_all, "GATES", fake):
            self._run(["--quiet"])  # 不抛 SystemExit


if __name__ == "__main__":
    unittest.main()

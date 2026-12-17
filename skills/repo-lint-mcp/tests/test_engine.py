"""契约测试：断言每条规则能被触发、且不误报。

口径（T208 门禁）：
- 正例必须 ok=true，且 findings 中无 error；
- 负例必须 ok=false，且命中预期编号；
- 确定性：同一输入两次 lint 结果完全一致。
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lint_mcp.engine import lint  # noqa: E402
from lint_mcp.rules import RULES, RULES_VERSION, rules_catalog  # noqa: E402

CASES = ROOT / "tests" / "cases"
TRACE = "trace-unittest-000000-000000"


def run(name: str, trace: str = TRACE):
    return lint(str(CASES / name), trace)


class TestPositive(unittest.TestCase):
    def test_ok_board_passes(self):
        out = run("ok-board")
        errors = [f for f in out["findings"] if f["severity"] == "error"]
        self.assertTrue(out["ok"], f"正例不应阻断，实际 findings={out['findings']}")
        self.assertEqual(errors, [], "正例不得有 error")

    def test_stats_accounted(self):
        out = run("ok-board")
        s = out["stats"]
        self.assertEqual(s["frames"], 2)
        self.assertEqual(s["numbers"], 2)
        self.assertEqual(s["numbers_with_calc"], 2)
        self.assertEqual(s["numbers_without_calc"], 0)


class TestNegative(unittest.TestCase):
    def assertCode(self, out, code):
        self.assertFalse(out["ok"], f"应阻断，实际 {out}")
        codes = {f["code"] for f in out["findings"]}
        self.assertIn(code, codes, f"未命中 {code}，实际 {sorted(codes)}")

    def test_missing_kp(self):
        self.assertCode(run("bad-missing-kp"), "L102")

    def test_bare_number(self):
        self.assertCode(run("bad-bare-number"), "L201")

    def test_calc_mismatch(self):
        self.assertCode(run("bad-calc-mismatch"), "L203")

    def test_second_board_file(self):
        out = run("bad-second-board")
        self.assertCode(out, "L210")
        self.assertTrue(any("bom.json" in f["path"] for f in out["findings"]))


class TestContract(unittest.TestCase):
    def test_trace_required(self):
        out = lint(str(CASES / "ok-board"), "")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_INPUT")

    def test_not_found(self):
        out = lint(str(CASES / "no-such-dir"), TRACE)
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_NOTFOUND")

    def test_rule_level_filter(self):
        out = lint(str(CASES / "bad-bare-number"), TRACE, "L1")
        self.assertTrue(out["ok"], "只跑 L1 时不应看到 L2 的阻断")
        self.assertEqual(out["findings"], [])

    def test_deterministic(self):
        a = run("ok-board")
        b = run("ok-board")
        self.assertEqual(json.dumps(a, sort_keys=True, ensure_ascii=False),
                         json.dumps(b, sort_keys=True, ensure_ascii=False))

    def test_rules_catalog_wellformed(self):
        codes = [r["code"] for r in rules_catalog()]
        self.assertEqual(len(codes), len(set(codes)), "规则编号不得重复")
        for r in RULES:
            self.assertIn(r["severity"], ("error", "warning", "info"))
            self.assertIn(r["band"], ("L0", "L1", "L2", "L3"))
            self.assertTrue(r["message"] and r["hint"])
        self.assertTrue(RULES_VERSION)


class TestServer(unittest.TestCase):
    def test_tools_list_matches_skill_json(self):
        from lint_mcp.server import _tool_defs, handle

        names = [t["name"] for t in _tool_defs()]
        self.assertEqual(names, ["lint_run", "lint_rules_list"])
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual([t["name"] for t in resp["result"]["tools"]], names)

    def test_tools_call_returns_report(self):
        from lint_mcp.server import handle

        resp = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "lint_run",
                                  "arguments": {"target": str(CASES / "ok-board"),
                                                "trace_id": TRACE}}})
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertFalse(resp["result"]["isError"])

    def test_unknown_tool(self):
        from lint_mcp.server import handle

        resp = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(resp["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main(verbosity=2)

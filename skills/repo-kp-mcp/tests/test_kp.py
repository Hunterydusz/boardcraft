"""契约测试：四工具 + 数据根解析 + KP-01–KP-08 负例。

不依赖 pytest，纯 unittest，保证"装了 Python 就能跑"。
"""

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kp_mcp import tools  # noqa: E402
from kp_mcp.validate import find_cycle, validate_subject  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
BOARD = ROOT / "tests" / "data" / "board-coverage.json"


class FixtureRoot:
    """把 BOARDCRAFT_DATA_ROOT 指到某个 fixture 的上下文管理器。"""

    def __init__(self, name):
        self.name = name
        self.old = None

    def __enter__(self):
        self.old = os.environ.get("BOARDCRAFT_DATA_ROOT")
        os.environ["BOARDCRAFT_DATA_ROOT"] = str((FIXTURES / self.name).resolve())
        return self

    def __exit__(self, *a):
        if self.old is None:
            os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
        else:
            os.environ["BOARDCRAFT_DATA_ROOT"] = self.old
        return False


class TestTree(unittest.TestCase):
    def test_tree_shape(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_get_tree("acc", include_status=True)
        self.assertTrue(out["ok"])
        self.assertEqual(out["stats"]["chapters"], 1)
        self.assertEqual(out["stats"]["kps"], 3)
        self.assertEqual(out["stats"]["edges"], 2)
        self.assertEqual(out["chapters"][0]["status"]["kp-acc-01-02"], "draft")

    def test_bad_subject(self):
        out = tools.kp_get_tree("nope")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_INPUT")


class TestGet(unittest.TestCase):
    def test_get_node(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_get("kp-acc-01-02")
        self.assertTrue(out["ok"])
        self.assertEqual(out["node"]["prereq"], ["kp-acc-01-01"])
        self.assertEqual(out["node"]["status"], "draft")

    def test_not_found_hints_same_chapter(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_get("kp-acc-01-09")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_NOTFOUND")
        self.assertIn("kp-acc-01-01", out["message"])

    def test_bad_kp_id(self):
        out = tools.kp_get("acc-01-01")
        self.assertEqual(out["error_code"], "E_INPUT")


class TestValidate(unittest.TestCase):
    def codes(self, name):
        with FixtureRoot(name):
            out = tools.kp_validate("acc")
        return out, {f["code"] for f in out["findings"]}

    def test_ok(self):
        out, codes = self.codes("ok-3kp")
        self.assertTrue(out["ok"], out["findings"])
        self.assertEqual(codes, set())

    def test_cycle_reports_path(self):
        out, codes = self.codes("cycle")
        self.assertFalse(out["ok"])
        self.assertIn("KP-01", codes)
        msg = next(f["message"] for f in out["findings"] if f["code"] == "KP-01")
        # 必须给出具体环路径，而不是只报"有环"
        self.assertIn("→", msg)
        self.assertTrue(msg.rstrip().endswith(msg.split("：")[1].split(" → ")[0]))

    def test_unregistered_formula(self):
        out, codes = self.codes("bad-formula")
        self.assertFalse(out["ok"])
        self.assertIn("KP-02c", codes)

    def test_reviewed_without_source(self):
        out, codes = self.codes("empty-source")
        self.assertFalse(out["ok"])
        self.assertIn("KP-03", codes)
        self.assertIn("KP-03c", codes)

    def test_error_precedence_real_data(self):
        """真实库必须 0 error（T802 校对前也只允许 warning）。"""
        out = tools.kp_validate("acc")
        self.assertTrue(out["ok"], [f for f in out["findings"] if f["severity"] == "error"])
        self.assertEqual(out["stats"]["errors"], 0)


class TestCoverage(unittest.TestCase):
    def test_full_coverage(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_coverage(["kp-acc-01-01", "kp-acc-01-03"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["coverage"], 1.0)
        self.assertEqual(out["by_status"], {"draft": 2})

    def test_missing_kp(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_coverage(["kp-acc-01-01", "kp-acc-09-09"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["coverage"], 0.5)
        self.assertEqual(out["missing"], ["kp-acc-09-09"])

    def test_board_coverage_and_calc_ratio(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_coverage(["kp-acc-01-01", "kp-acc-01-02"], str(BOARD))
        self.assertTrue(out["ok"])
        b = out["board"]
        self.assertEqual(b["not_covered_by_board"], [])
        self.assertEqual(b["numbers"], 2)
        self.assertEqual(b["numbers_with_calc"], 1)
        self.assertEqual(b["calc_ratio"], 0.5)

    def test_board_not_covering(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_coverage(["kp-acc-01-03"], str(BOARD))
        self.assertFalse(out["ok"])
        self.assertEqual(out["board"]["not_covered_by_board"], ["kp-acc-01-03"])

    def test_board_missing_file(self):
        with FixtureRoot("ok-3kp"):
            out = tools.kp_coverage(["kp-acc-01-01"], str(ROOT / "tests" / "data" / "nope.json"))
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_NOTFOUND")


class TestDataRoot(unittest.TestCase):
    def test_env_points_to_nowhere(self):
        old = os.environ.get("BOARDCRAFT_DATA_ROOT")
        os.environ["BOARDCRAFT_DATA_ROOT"] = str(ROOT / "definitely-not-here")
        try:
            out = tools.kp_validate("acc")
        finally:
            if old is None:
                os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
            else:
                os.environ["BOARDCRAFT_DATA_ROOT"] = old
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_KPO_ROOT_NOT_FOUND")

    def test_default_root_is_repo_data(self):
        old = os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
        try:
            out = tools.kp_get_tree("acc")
        finally:
            if old is not None:
                os.environ["BOARDCRAFT_DATA_ROOT"] = old
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["stats"]["kps"], 20)


class TestCycleFinder(unittest.TestCase):
    def test_no_cycle(self):
        nodes = {"a": {"prereq": []}, "b": {"prereq": ["a"]}}
        self.assertIsNone(find_cycle(nodes))

    def test_cycle_path_closed(self):
        nodes = {"a": {"prereq": ["b"]}, "b": {"prereq": ["a"]}}
        path = find_cycle(nodes)
        self.assertIsNotNone(path)
        self.assertEqual(path[0], path[-1])
        self.assertEqual(len(path), 3)

    def test_validate_subject_signature(self):
        with FixtureRoot("ok-3kp"):
            from kp_mcp.store import load_subject
            index, nodes = load_subject("acc")
        rep = validate_subject(index, nodes, set())
        self.assertTrue(rep.ok)


class TestProvisional(unittest.TestCase):
    """暂认放行（BC-DEC-KML-005）的四条硬约束。

    这个状态存在的唯一理由是「签字排期，开发不等」。它一旦长得像签字，
    下游就再也分不清哪些考点真被人核过——所以负例比正例更重要。
    """

    def _base(self):
        with FixtureRoot("ok-3kp"):
            from kp_mcp.store import load_subject
            index, nodes = load_subject("acc")
        node = nodes["kp-acc-01-01"]
        node["status"] = "provisional"
        node["provisional"] = {"decided_by": "项目负责人", "decided_at": "2026-12-17",
                               "ticket": "T802", "reason": "先放行"}
        node.pop("reviewer", None)
        node["def"] = "会计是以货币为主要计量单位，反映和监督单位经济活动的一种经济管理工作。"
        for ref in node.get("source_refs") or []:
            ref["verified"] = False
        return index, nodes

    def _codes(self, rep):
        return {i["code"] for i in rep.items if i["severity"] == "error"}

    def test_provisional_ok(self):
        index, nodes = self._base()
        rep = validate_subject(index, nodes, set())
        self.assertTrue(rep.ok, [i for i in rep.items if i["severity"] == "error"])

    def test_provisional_with_reviewer_is_error(self):
        index, nodes = self._base()
        nodes["kp-acc-01-01"]["reviewer"] = "某甲"
        rep = validate_subject(index, nodes, set())
        self.assertIn("KP-03f", self._codes(rep))

    def test_provisional_without_block_is_error(self):
        index, nodes = self._base()
        nodes["kp-acc-01-01"].pop("provisional")
        self.assertIn("KP-03e", self._codes(validate_subject(index, nodes, set())))

    def test_provisional_placeholder_def_is_error(self):
        index, nodes = self._base()
        nodes["kp-acc-01-01"]["def"] = "【待校】会计的定义"
        self.assertIn("KP-03g", self._codes(validate_subject(index, nodes, set())))


class TestServer(unittest.TestCase):
    def test_tools_list(self):
        from kp_mcp.server import _tool_defs, handle
        names = [t["name"] for t in _tool_defs()]
        self.assertEqual(names, ["kp_get_tree", "kp_get", "kp_coverage", "kp_validate"])
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual([t["name"] for t in resp["result"]["tools"]], names)

    def test_call_tree(self):
        from kp_mcp.server import handle
        with FixtureRoot("ok-3kp"):
            resp = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                           "params": {"name": "kp_get_tree", "arguments": {"subject": "acc"}}})
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertFalse(resp["result"]["isError"])

    def test_unknown_tool(self):
        from kp_mcp.server import handle
        resp = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "kp_nope", "arguments": {}}})
        self.assertEqual(resp["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main(verbosity=2)

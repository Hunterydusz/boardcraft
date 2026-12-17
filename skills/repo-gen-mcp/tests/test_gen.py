"""契约测试：三工具 + 清单解析 + 脚本契约 + 唯一板书。

全部离线跑得动：不设 `BOARDCRAFT_LLM_*` 时走确定性模板，这正是门禁需要的行为——
门禁不能依赖网络与密钥，否则一断网就红，最后大家学会的是绕过门禁。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from gen_mcp import board as board_mod      # noqa: E402
from gen_mcp import manifest, script_lint, tools  # noqa: E402
from gen_mcp.server import handle           # noqa: E402

LLM_ENVS = ("BOARDCRAFT_LLM_BASE", "BOARDCRAFT_LLM_MODEL",
            "BOARDCRAFT_LLM_KEY", "BOARDCRAFT_LLM_TIMEOUT")


class EnvGuard:
    """清掉模型相关环境变量，保证测试不会偷偷调真端点。"""

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in LLM_ENVS + ("BOARDCRAFT_ADAPTER_MANIFEST",)}
        for k in LLM_ENVS:
            os.environ.pop(k, None)
        return self

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


class TestManifest(unittest.TestCase):
    def test_real_manifest_audit(self):
        with EnvGuard():
            out = manifest.audit()
        self.assertTrue(out["ok"], out["problems"])
        self.assertEqual(len(out["adapters"]), 6)

    def test_stub_adapter_counts_as_missing(self):
        man = {"base": {"endpoint_env": "X", "model_env": "Y"},
               "adapters": [{"subject": "acc", "id": "adapter:accounting", "status": "stub"}]}
        ad, code = manifest.resolve("acc", man)
        self.assertIsNone(ad)
        self.assertEqual(code, manifest.E_ADAPTER_MISSING)

    def test_ready_adapter_resolves(self):
        man = {"base": {}, "adapters": [
            {"subject": "acc", "id": "adapter:accounting", "status": "ready", "version": "1.0.0"}]}
        ad, code = manifest.resolve("acc", man)
        self.assertIsNone(code)
        self.assertEqual(ad["id"], "adapter:accounting")

    def test_duplicate_and_missing_subject(self):
        man = {"base": {"endpoint_env": "X", "model_env": "Y"}, "adapters": [
            {"subject": "acc", "id": "a", "status": "stub"},
            {"subject": "acc", "id": "b", "status": "stub"}]}
        probs = manifest.audit(man)["problems"]
        self.assertTrue(any("重复登记" in p for p in probs))
        self.assertTrue(any("aud：清单缺该科目条目" in p for p in probs))


class TestScriptLint(unittest.TestCase):
    def test_placeholder_ok(self):
        t = "## 折旧\n直线法年折旧为 {{calc:acc-dep-straight-line|cost=1000000,useful_life=5}}。"
        out = script_lint.lint(t)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calcs"][0]["formula_id"], "acc-dep-straight-line")
        self.assertEqual(out["calcs"][0]["inputs"]["cost"], 1000000)

    def test_bare_number_rejected(self):
        out = script_lint.lint("## 折旧\n年折旧额为 192000 元。")
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], script_lint.E_BARE_NUMBER)
        self.assertEqual(out["position"], 2)

    def test_year_allowed(self):
        t = "## 依据\n《会计法》2024 年修正，施行日为 2024-07-01。\n{{calc:acc-x|a=1}}"
        self.assertTrue(script_lint.lint(t)["ok"], script_lint.lint(t))

    def test_malformed_placeholder(self):
        out = script_lint.lint("## 页\n{{calc:acc-x|a=1} 少了括号")
        self.assertEqual(out["code"], script_lint.E_PLACEHOLDER_MALFORMED)

    def test_conflict_and_missing(self):
        self.assertEqual(script_lint.lint("{{calc:acc-x|a=1}}", no_formula=True)["code"],
                         script_lint.E_CONTRACT_CONFLICT)
        self.assertEqual(script_lint.lint("没有公式也没有占位")["code"],
                         script_lint.E_NO_CALC_PLACEHOLDER)
        self.assertTrue(script_lint.lint("本考点不含计算", no_formula=True)["ok"])

    def test_numbers_inside_placeholder_are_fine(self):
        t = "{{calc:acc-dep|cost=1000000,residual_value=40000,useful_life=5}}"
        self.assertTrue(script_lint.lint(t)["ok"])


class TestTools(unittest.TestCase):
    def test_gen_script_requires_decision(self):
        with EnvGuard():
            out = tools.gen_script("acc", ["kp-acc-03-02"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], script_lint.E_NO_CALC_PLACEHOLDER)

    def test_gen_script_calcs_ok_and_degraded(self):
        with EnvGuard():
            out = tools.gen_script("acc", ["kp-acc-03-02"],
                                   [{"formula_id": "acc-dep-straight-line",
                                     "inputs": {"cost": 1000000, "useful_life": 5}}])
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["degraded"])
        self.assertEqual(out["adapter_error"], manifest.E_ADAPTER_MISSING)
        self.assertIsNone(out["error_code"])
        self.assertEqual(out["provider"]["mode"], "offline")
        self.assertEqual(len(out["script"]["calcs"]), 1)

    def test_gen_script_no_formula_ok(self):
        with EnvGuard():
            out = tools.gen_script("acc", ["kp-acc-01-01"], no_formula=True)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["script"]["calcs"], [])

    def test_gen_outline_shape(self):
        with EnvGuard():
            out = tools.gen_outline("acc", ["kp-acc-01-01", "kp-acc-03-02"])
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["outline"]["nodes"]), 2)
        self.assertTrue(out["degraded"])

    def test_gen_board_single_file(self):
        with EnvGuard(), tempfile.TemporaryDirectory() as d:
            s = tools.gen_script("acc", ["kp-acc-03-02"],
                                 [{"formula_id": "acc-dep-straight-line",
                                   "inputs": {"cost": 1000000, "useful_life": 5}}])
            out = tools.gen_board("acc", ["kp-acc-03-02"], s["script"]["text"], d,
                                  created_at="2026-12-17T00:00:00")
            self.assertTrue(out["ok"], out)
            files = sorted(p.name for p in Path(d).iterdir())
            self.assertEqual(files, ["board.json"])
            b = json.loads((Path(d) / "board.json").read_text(encoding="utf-8"))
            self.assertEqual(b["meta"]["schema_version"], "1.0.0")
            self.assertTrue(b["meta"]["needs_calc"])
            self.assertEqual(sum(len(sl["calcs"]) for sl in b["slides"]), 1)
            self.assertIsNone(b["slides"][0]["calcs"][0]["value"])

    def test_gen_board_rejects_second_board(self):
        with EnvGuard(), tempfile.TemporaryDirectory() as d:
            (Path(d) / "bom-v1.json").write_text("{}", encoding="utf-8")
            out = tools.gen_board("acc", ["kp-acc-01-01"],
                                  tools._offline_script("acc", ["kp-acc-01-01"], [], True),
                                  d, no_formula=True)
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], board_mod.E_MULTI_BOARD)

    def test_board_id_is_content_addressed(self):
        t = "## 页\n{{calc:acc-x|a=1}}"
        b1 = board_mod.build("acc", ["kp-acc-01-01"], t)
        b2 = board_mod.build("acc", ["kp-acc-01-01"], t)
        self.assertEqual(b1["meta"]["board_id"], b2["meta"]["board_id"])
        b3 = board_mod.build("acc", ["kp-acc-01-01"], t + "多一行")
        self.assertNotEqual(b1["meta"]["board_id"], b3["meta"]["board_id"])


class TestServer(unittest.TestCase):
    def test_tools_list(self):
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = [t["name"] for t in resp["result"]["tools"]]
        self.assertEqual(names, ["gen_outline", "gen_script", "gen_board"])

    def test_initialize_name_matches_package(self):
        resp = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(resp["result"]["serverInfo"]["name"], "repo-gen-mcp")

    def test_unknown_tool(self):
        resp = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "gen_nope", "arguments": {}}})
        self.assertEqual(resp["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""repo-calc-mcp 单测：白名单边界 + 数值口径 + steps 复算 + 版本重放 + calc_verify 三类拦。

分六组，全部走真实代码路径（不起 server，直接调 tools / solver / safeexpr）：
1. 白名单：16 条注入用例必须被拒，且错误码是 E_EXPR_REJECTED 而不是别的
2. 数值：tests/cases.json 的 26 条基准必须逐条命中（精确字符串比对）
3. steps：每一步都要能靠 lhs/rhs 单独复算回 result
4. 版本重放：同一 formula_id 指定旧 version 要算出旧值
5. 状态闸：status=stub 的条目不得进入 calc_solve
6. calc_verify：正例放行；值不符、raw 被舍、宿主层越权舍入三类必须分别拦下
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[0] / "src"))

from calc_mcp import registry, safeexpr  # noqa: E402
from calc_mcp.tools import calc_solve, calc_verify, calc_list_formulas  # noqa: E402

FIXTURES = HERE / "fixtures"
CASES = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"]


class _RootMixin:
    """把 BOARDCRAFT_DATA_ROOT 临时指到 fixture，跑完必须还原，避免串味。"""

    def use_root(self, name: str) -> None:
        self._old = os.environ.get("BOARDCRAFT_DATA_ROOT")
        os.environ["BOARDCRAFT_DATA_ROOT"] = str((FIXTURES / name).resolve())

    def tearDown(self) -> None:  # noqa: D401
        old = getattr(self, "_old", None)
        if old is None:
            os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
        else:
            os.environ["BOARDCRAFT_DATA_ROOT"] = old


class TestWhitelist(unittest.TestCase):
    """白名单是安全边界，宁可全拒也不能放过一条。"""

    BAD = [
        "__import__('os').system('echo hi')",
        "os.system('x')",
        "cost.__class__",
        "cost.real",
        "inputs['cost']",
        "lambda x: x",
        "[x for x in y]",
        "cost if cost else 0",
        "cost ** 2",
        "cost // 2",
        "cost % 2",
        "cost & 1",
        "len(cost)",
        "abs(cost)",
        "'abc'",
        "True",
        "f(cost)",
        "min(cost, key=abs)",
    ]

    def test_bad_exprs_rejected(self):
        for expr in self.BAD:
            with self.subTest(expr=expr):
                with self.assertRaises(safeexpr.ExprError) as cm:
                    safeexpr.parse(expr)
                self.assertEqual(
                    cm.exception.code,
                    "E_EXPR_REJECTED",
                    f"{expr} 应以 E_EXPR_REJECTED 被拒，实际 {cm.exception.code}",
                )

    def test_bad_syntax_reports_parse_error(self):
        with self.assertRaises(safeexpr.ExprError) as cm:
            safeexpr.parse("cost +")
        self.assertEqual(cm.exception.code, "E_EXPR_PARSE")

    def test_min_max_allowed(self):
        v, steps = safeexpr.evaluate("min(a, b) + max(a, b)", {"a": 3, "b": 5})
        self.assertEqual(v, Decimal(8))
        # min 一步 + max 一步 + 加法一步
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0].op, "min")
        self.assertEqual(steps[1].op, "max")

    def test_function_names_not_treated_as_inputs(self):
        tree = safeexpr.parse("min(a, b)")
        self.assertEqual(safeexpr.referenced_names(tree), ["a", "b"])

    def test_division_by_zero(self):
        with self.assertRaises(safeexpr.ExprError) as cm:
            safeexpr.evaluate("a / b", {"a": 1, "b": 0})
        self.assertEqual(cm.exception.code, "E_DIV_ZERO")

    def test_missing_input(self):
        with self.assertRaises(safeexpr.ExprError) as cm:
            safeexpr.evaluate("a + b", {"a": 1})
        self.assertEqual(cm.exception.code, "E_INPUT_MISSING")

    def test_bool_input_rejected(self):
        with self.assertRaises(safeexpr.ExprError) as cm:
            safeexpr.evaluate("a + 1", {"a": True})
        self.assertEqual(cm.exception.code, "E_INPUT_TYPE")


class TestNumeric(unittest.TestCase):
    """26 条基准逐条比对精确字符串，防止 float 尾巴混进结果。"""

    def test_all_cases(self):
        self.assertEqual(len(CASES), 26, "cases.json 应覆盖 26 条公式")
        for c in CASES:
            with self.subTest(formula=c["formula_id"]):
                out = calc_solve(c["formula_id"], c["inputs"])
                self.assertTrue(out.get("ok"), out.get("message"))
                self.assertEqual(
                    out["value_str"],
                    c["expect_value"],
                    f"{c['formula_id']} 期望 {c['expect_value']}，实际 {out['value_str']}",
                )
                self.assertEqual(out["raw"], c.get("expect_raw", c["expect_value"]))

    def test_every_active_formula_has_a_case(self):
        listed = calc_list_formulas("acc")
        active = {f["formula_id"] for f in listed["formulas"] if f["status"] == "active"}
        covered = {c["formula_id"] for c in CASES}
        self.assertEqual(active - covered, set(), "有 active 公式没有数值自检")

    def test_kp_filter(self):
        out = calc_list_formulas(kp_id="kp-acc-03-02")
        self.assertTrue(out["ok"])
        self.assertEqual(
            sorted(f["formula_id"] for f in out["formulas"]),
            [
                "acc-dep-double-declining",
                "acc-dep-straight-line",
                "acc-dep-sum-of-years",
                "acc-dep-units-of-production",
            ],
        )


class TestStepsReplayable(unittest.TestCase):
    """工单验收项：steps 每步可单独复算。"""

    def test_steps_replay(self):
        for c in CASES:
            with self.subTest(formula=c["formula_id"]):
                out = calc_solve(c["formula_id"], c["inputs"])
                self.assertTrue(out["ok"], out.get("message"))
                memo = {}
                for st in out["steps"]:
                    lhs = self._resolve(st["lhs"], memo, c["inputs"])
                    rhs = (
                        self._resolve(st["rhs"], memo, c["inputs"])
                        if st["rhs"] != ""
                        else None
                    )
                    got = self._apply(st["op"], lhs, rhs)
                    want = Decimal(st["result"])
                    # 除法在 34 位精度下会有末位差，按相对误差 1e-30 比对
                    if got != want:
                        rel = abs(got - want) / max(abs(want), Decimal(1))
                        self.assertLess(rel, Decimal("1e-30"), f"{st} 复算不出 result")
                    memo[f"${st['index']}"] = want

    @staticmethod
    def _resolve(ref: str, memo, inputs) -> Decimal:
        if ref.startswith("$"):
            return memo[ref]
        if ref in inputs:
            return Decimal(str(inputs[ref]))
        return Decimal(ref)

    @staticmethod
    def _apply(op: str, lhs: Decimal, rhs) -> Decimal:
        if op == "add":
            return lhs + rhs
        if op == "sub":
            return lhs - rhs
        if op == "mul":
            return lhs * rhs
        if op == "div":
            return lhs / rhs
        if op == "neg":
            return -lhs
        if op == "pos":
            return lhs
        if op == "min":
            return min(lhs, rhs)
        if op == "max":
            return max(lhs, rhs)
        raise AssertionError(f"未知 op：{op}")


class TestVersionReplay(_RootMixin, unittest.TestCase):
    """同 formula_id 可指定历史 version 重放（fixture 里造了一条 2.0.0 新口径 + 1.0.0 旧口径）。"""

    def test_replay_old_version(self):
        self.use_root("replay")
        cur = calc_solve("acc-dep-straight-line",
                         {"cost": 1000000, "residual_value": 40000, "useful_life": 5})
        self.assertTrue(cur["ok"], cur.get("message"))
        self.assertEqual(cur["value_str"], "240000")  # 2.0.0 改成 /4
        self.assertFalse(cur["replayed"])

        old = calc_solve("acc-dep-straight-line",
                         {"cost": 1000000, "residual_value": 40000, "useful_life": 5},
                         version="1.0.0")
        self.assertTrue(old["ok"], old.get("message"))
        self.assertEqual(old["value_str"], "192000")  # 旧口径 /5
        self.assertTrue(old["replayed"])

    def test_unknown_version(self):
        self.use_root("replay")
        out = calc_solve("acc-dep-straight-line",
                         {"cost": 1, "residual_value": 0, "useful_life": 1},
                         version="9.9.9")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_VERSION_NOT_FOUND")


class TestStatusGate(_RootMixin, unittest.TestCase):
    """stub 条目只能被列出，不能被算。"""

    def test_stub_refused(self):
        self.use_root("stub")
        out = calc_solve("acc-dep-straight-line",
                         {"cost": 1000000, "residual_value": 40000, "useful_life": 5})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_FORMULA_NOT_ACTIVE")

    def test_unknown_formula(self):
        out = calc_solve("acc-not-exist", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_FORMULA_NOT_FOUND")


def _board(**over) -> dict:
    """一份合格的板书：一块含 calc 的数字。"""
    block = {
        "id": "b-dep",
        "type": "formula",
        "latex": "年折旧额=\\frac{1000000-40000}{5}",
        "value": 192000,
        "calc": {
            "formula_id": "acc-dep-straight-line",
            "inputs": {"cost": 1000000, "residual_value": 40000, "useful_life": 5},
        },
    }
    block.update(over)
    return {"schema_version": "1.0.0", "board_id": "board-dep", "blocks": [block]}


class TestVerify(unittest.TestCase):
    """calc_verify 的三类拦截，各来一条真用例。"""

    def test_ok(self):
        out = calc_verify(_board())
        self.assertTrue(out["ok"], out.get("message"))
        self.assertEqual(out["checked"], 1)
        self.assertEqual(out["blocks"][0]["recomputed_str"], "192000")

    def test_path_input(self):
        out = calc_verify(str(FIXTURES / "board-ok.json"))
        self.assertTrue(out["ok"], out.get("message"))

    def test_value_mismatch(self):
        out = calc_verify(_board(value=193000))
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_CALC_MISMATCH")

    def test_tolerance_allows(self):
        out = calc_verify(_board(value=192050, tolerance=100))
        self.assertTrue(out["ok"], out.get("message"))

    def test_raw_second_rounding(self):
        # 全精度应是 327324.80；把 raw 写成已舍入的 327325，必须被识别为二次舍入
        board = _board(value=377325, tolerance=100)
        board["blocks"][0]["calc"]["inputs"] = {
            "lease_liability": 272324.80,
            "initial_direct_cost": 5000,
            "prepaid_rent": 50000,
            "lease_incentive": 0,
        }
        board["blocks"][0]["calc"]["formula_id"] = "acc-rou-asset"
        board["blocks"][0]["raw"] = "327325"  # 全精度应是 327324.80
        out = calc_verify(board)
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_ROUNDING_LEAK")

    def test_host_level_rounding_key(self):
        out = calc_verify(_board(decimals=2))
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_ROUNDING_LEAK")

    def test_no_calc_block(self):
        out = calc_verify({"schema_version": "1.0.0", "blocks": [{"id": "t", "type": "text"}]})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_CALC_BLOCK_MISSING")

    def test_formula_filter(self):
        out = calc_verify(_board(), formula_id="acc-dep-sum-of-years")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "E_CALC_BLOCK_MISSING")


class TestRoundingBoundary(unittest.TestCase):
    """舍入只在 calc 内生效：solve 必须同时给出全精度 raw 与舍入 value。"""

    def test_raw_vs_value(self):
        out = calc_solve(
            "acc-lease-liability-pv",
            {"lease_payment": 100000, "annuity_present_factor": 2.723248},
        )
        self.assertTrue(out["ok"], out.get("message"))
        self.assertEqual(out["raw"], "272324.8")
        self.assertEqual(out["value_str"], "272324.8")
        self.assertEqual(out["rounding"], {"mode": "half_up", "scale": 2})

    def test_half_up(self):
        # 0.125 → scale=2、half_up → 0.13（不是银行家舍入的 0.12）
        out = calc_solve("acc-deferred-tax",
                         {"temporary_difference": "0.5", "tax_rate": "0.25"})
        self.assertEqual(out["value_str"], "0.13")


class TestRegistryAudit(unittest.TestCase):
    def test_audit_clean(self):
        out = registry.audit()
        self.assertTrue(out["ok"], out["findings"])
        self.assertEqual(out["total"], 26)
        self.assertEqual(out["active"], 26)
        self.assertEqual(out["stub"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

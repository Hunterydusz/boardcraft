"""repo-eval-mcp 单元/契约测试（零第三方依赖，只用 unittest）。

原则：不碰真实库。每个用例自己造临时 data root，测完即销毁——
这样测试既不会因为「今天补了第 3 个考点」而红，也不会把真实题集写坏。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eval_mcp import metrics, store, style, tools  # noqa: E402


def _item(i: int, typ: str = "single_choice", calc: dict | None = None,
          kp_ids=("kp-acc-19-02",), must_not=None) -> dict:
    it = {
        "item_id": f"gs-acc-19-02-{i:03d}",
        "type": typ,
        "stem": f"第 {i} 题的题干，长度足够通过最小长度校验。",
        "answer": "参考答案",
        "rubric": ["评分点一"],
        "difficulty": 2,
        "source": "自建",
        "kp_ids": list(kp_ids),
    }
    exp = {}
    if calc:
        exp["calc"] = calc
    if must_not:
        exp["must_not"] = list(must_not)
    if exp:
        it["expects"] = exp
    return it


def _gs(items=None, **kw) -> dict:
    doc = {
        "schema_version": "1.0.0",
        "gs_id": "gs-acc-19-02-v1",
        "kp_id": "kp-acc-19-02",
        "subject": "acc",
        "requires_kp_ids": ["kp-acc-19-01"],
        "style_rules": {"must_terms": ["递延所得税资产"], "must_not": ["按当期税率计量"], "units": ["元"]},
        "items": items if items is not None else [
            _item(1, "calculation", {"formula_id": "acc-deferred-tax", "value": 50000},
                  kp_ids=("kp-acc-19-01", "kp-acc-19-02")),
            _item(2, "calculation", {"formula_id": "acc-deferred-tax", "value": 100000}),
            *[_item(i) for i in range(3, 8)],
            _item(8, kp_ids=("kp-acc-19-01", "kp-acc-19-02")),
        ],
    }
    doc.update(kw)
    return doc


BOARD_OK = {
    "kp_ids": ["kp-acc-19-02", "kp-acc-19-01"],
    "blocks": [
        {"text": "应纳税暂时性差异 200,000 元", "value": 200000,
         "calc": {"formula_id": "acc-temporary-difference", "step_index": 1}},
        {"text": "递延所得税负债 = 200,000 × 25% = 50,000 元", "value": 50000,
         "calc": {"formula_id": "acc-deferred-tax", "step_index": 2}},
        {"text": "递延所得税资产 = 400,000 × 25% = 100,000 元，以很可能取得足够应纳税所得额为限",
         "value": 100000, "calc": {"formula_id": "acc-deferred-tax", "step_index": 3}},
        {"text": "按预期转回期间适用税率计量"},
    ],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "goldenset").mkdir()
        (self.root / "kpo" / "acc").mkdir(parents=True)
        (self.root / "formulas").mkdir()
        (self.root / "kpo" / "acc" / "kp-acc-19-02.json").write_text(
            json.dumps({"kp_id": "kp-acc-19-02", "formulas": ["acc-deferred-tax"]}), encoding="utf-8")
        (self.root / "formulas" / "registry.json").write_text(
            json.dumps({"formulas": [{"formula_id": "acc-deferred-tax"},
                                     {"formula_id": "acc-temporary-difference"}]}), encoding="utf-8")
        self._old = os.environ.get("BOARDCRAFT_DATA_ROOT")
        os.environ["BOARDCRAFT_DATA_ROOT"] = str(self.root)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
        else:
            os.environ["BOARDCRAFT_DATA_ROOT"] = self._old
        self.tmp.cleanup()

    def write_gs(self, doc):
        p = self.root / "goldenset" / f"{doc['gs_id']}.json"
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return p


class TestEvalRun(Base):
    def test_ok_all_four(self):
        self.write_gs(_gs())
        r = metrics.eval_run("kp-acc-19-02", BOARD_OK)
        self.assertEqual(r["coverage"], 1.0)
        self.assertEqual(r["calc_accuracy"], 1.0)
        self.assertEqual(r["style_score"], 1.0)
        self.assertEqual(r["cross_kp_pass"], 1.0)
        self.assertFalse(r["blocked"], r["blocked_reasons"])
        self.assertEqual(r["failed_items"], [])

    def test_missing_goldenset(self):
        r = tools.eval_run("kp-acc-19-02", BOARD_OK)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "E_EVAL_MISSING")

    def test_calc_wrong_value(self):
        self.write_gs(_gs())
        bad = json.loads(json.dumps(BOARD_OK))
        bad["blocks"][1]["value"] = 49500   # 差 500，超出 tolerance=0
        r = metrics.eval_run("kp-acc-19-02", bad)
        self.assertEqual(r["calc_accuracy"], 0.5)
        self.assertTrue(r["blocked"])
        reasons = {f["reason"] for f in r["failed_items"]}
        self.assertIn("calc", reasons)
        # 失败的条目必须带 item_id（下游训练队列靠它挑样本）
        self.assertTrue(all(f["item_id"].startswith("gs-acc-19-02-") for f in r["failed_items"]))

    def test_calc_tolerance(self):
        self.write_gs(_gs(items=[
            _item(1, "calculation", {"formula_id": "acc-deferred-tax", "value": 50000, "tolerance": 1000}),
            *[_item(i) for i in range(2, 9)],
        ]))
        bad = json.loads(json.dumps(BOARD_OK))
        bad["blocks"][1]["value"] = 50500
        r = metrics.eval_run("kp-acc-19-02", bad)
        self.assertEqual(r["calc_accuracy"], 1.0)

    def test_coverage_when_kp_not_declared(self):
        self.write_gs(_gs())
        art = json.loads(json.dumps(BOARD_OK))
        art["kp_ids"] = ["kp-acc-19-02"]      # 少声明前置考点
        r = metrics.eval_run("kp-acc-19-02", art)
        self.assertEqual(r["coverage"], 0.5)
        self.assertIn("kp-acc-19-01", r["missing_kp_ids"])
        self.assertEqual(r["cross_kp_pass"], 0.0)

    def test_no_kp_declared_at_all(self):
        self.write_gs(_gs())
        r = metrics.eval_run("kp-acc-19-02", {"blocks": []})
        self.assertEqual(r["coverage"], 0.0)
        # 空板书会同时因 coverage 与 calc 失败；两种失败都必须带合法 item_id
        self.assertTrue(any(f["reason"] == "coverage" for f in r["failed_items"]))
        self.assertTrue(all(f["item_id"].startswith("gs-acc-19-02-") for f in r["failed_items"]))

    def test_style_forbidden_and_missing_terms(self):
        self.write_gs(_gs())
        art = {"kp_ids": ["kp-acc-19-02", "kp-acc-19-01"],
               "blocks": [{"text": "按当期税率计量，100 元"}]}   # 命中禁用表述、缺必现术语
        r = metrics.eval_run("kp-acc-19-02", art)
        self.assertLess(r["style_score"], 1.0)
        self.assertIn("按当期税率计量", r["style_detail"]["forbidden_hits"])
        self.assertIn("递延所得税资产", r["style_detail"]["miss_terms"])

    def test_calc_accuracy_none_when_no_calc_items(self):
        self.write_gs(_gs(items=[_item(i) for i in range(1, 9)]))
        r = metrics.eval_run("kp-acc-19-02", BOARD_OK)
        self.assertIsNone(r["calc_accuracy"])
        # None 表示「不适用」，不应因此被判阻塞
        self.assertNotIn("calc_accuracy", " ".join(r["blocked_reasons"]))


class TestValidate(Base):
    def test_min_items(self):
        self.write_gs(_gs(items=[_item(1, "calculation", {"formula_id": "acc-deferred-tax", "value": 1}),
                                 _item(2, "calculation", {"formula_id": "acc-deferred-tax", "value": 2}),
                                 *[_item(i) for i in range(3, 8)]]))   # 7 题
        codes = {f["code"] for f in store.validate_all("acc")["findings"]}
        self.assertIn("GS-04", codes)

    def test_min_calc_items_when_formulas_registered(self):
        self.write_gs(_gs(items=[
            _item(1, "calculation", {"formula_id": "acc-deferred-tax", "value": 1}),
            *[_item(i) for i in range(2, 9)],
        ]))
        codes = {f["code"] for f in store.validate_all("acc")["findings"]}
        self.assertIn("GS-05", codes)

    def test_unregistered_formula(self):
        doc = _gs()
        doc["items"][0]["expects"]["calc"]["formula_id"] = "acc-not-registered"
        self.write_gs(doc)
        codes = {f["code"] for f in store.validate_all("acc")["findings"]}
        self.assertIn("GS-12", codes)

    def test_filename_must_equal_gs_id(self):
        doc = _gs()
        p = self.root / "goldenset" / "gs-acc-19-02-v9.json"
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        codes = {f["code"] for f in store.validate_all("acc")["findings"]}
        self.assertIn("GS-03", codes)

    def test_cover_progress_counts(self):
        self.write_gs(_gs())
        out = store.validate_all("acc")
        self.assertEqual(out["stats"]["covered"], 1)
        self.assertEqual(out["stats"]["expected"], 1)   # kpo 里只有 1 个考点

    def test_isolation_leak_by_path(self):
        self.write_gs(_gs())
        (self.root / "train").mkdir()
        (self.root / "train" / "manifest.json").write_text(json.dumps({
            "files": [{"uri": "../goldenset/gs-acc-19-02-v1.json"}]
        }), encoding="utf-8")
        iso = store.check_isolation()
        self.assertFalse(iso["ok"])
        self.assertEqual(iso["findings"][0]["code"], "E_DATA_LEAK")

    def test_isolation_leak_by_digest(self):
        p = self.write_gs(_gs())
        (self.root / "train").mkdir()
        (self.root / "train" / "manifest.json").write_text(json.dumps({
            "digests": [store.digest_of(p)]
        }), encoding="utf-8")
        iso = store.check_isolation()
        self.assertFalse(iso["ok"])

    def test_isolation_skipped_without_train(self):
        self.write_gs(_gs())
        iso = store.check_isolation()
        self.assertTrue(iso["ok"])
        self.assertFalse(iso["checked"])


class TestStyle(Base):
    def test_no_rules_is_not_perfect(self):
        out = style.score("随便一段话", {})
        self.assertEqual(out["score"], 1.0)
        self.assertFalse(out["scored"])   # 明确标注「没评分」，避免被读成「写得好」

    def test_unit_required_only_with_numbers(self):
        rules = {"must_terms": ["递延所得税资产"], "units": ["元"]}
        self.assertTrue(style.score("递延所得税资产", rules)["unit_ok"])       # 无数字 → 不算违规
        self.assertFalse(style.score("递延所得税资产 100", rules)["unit_ok"])  # 有数字无单位 → 违规

    def test_no_units_rule_does_not_inflate_score(self):
        """没有 units 规则时不得给「单位合规」白送一分（曾算出 1.3333）。"""
        rules = {"must_terms": ["折旧", "应计提折旧额"], "must_not": ["当月增加的固定资产当月计提折旧"]}
        out = style.score("应计提折旧额 与 折旧 的算法", rules)
        self.assertTrue(out["scored"])
        self.assertEqual(out["denominator"], 3)   # 2 术语 + 1 禁用，不含单位项
        self.assertEqual(out["score"], 1.0)

    def test_score_never_exceeds_one(self):
        """任何规则组合下分数都必须落在 [0, 1]，否则阈值与色阶都会失真。"""
        texts = ["", "折旧", "折旧 100元", "递延所得税资产 100", "说了禁用话术 折旧 100万元"]
        rule_sets = [
            {},
            {"must_terms": ["折旧"]},
            {"must_terms": ["折旧", "应计提折旧额"], "must_not": ["禁用话术"]},
            {"must_terms": ["折旧"], "units": ["元"]},
            {"must_not": ["禁用话术"], "units": ["元"]},
            {"must_terms": ["折旧", "应计提折旧额"], "must_not": ["禁用话术"], "units": ["元"]},
        ]
        for t in texts:
            for rules in rule_sets:
                s = style.score(t, rules)["score"]
                self.assertGreaterEqual(s, 0.0, f"{t!r} {rules} → {s}")
                self.assertLessEqual(s, 1.0, f"{t!r} {rules} → {s}")


if __name__ == "__main__":
    unittest.main()

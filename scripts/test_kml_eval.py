"""`scripts/kml_eval.py` 的门禁自测（T805）。

只测两条判定函数的**判定逻辑**，不复算真实数据——真实数据由 gate 里的
`kml_eval.py coverage --require-built` 现场跑。这样测试快、无数据耦合，
而且能构造出「降 0.05 必须被拦」这种真实数据里造不出来的反例。
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import kml_eval  # noqa: E402


def row(kp_id: str, **kw):
    base = {
        "kp_id": kp_id, "title": "", "chapter": "01", "status": "draft",
        "has_formulas": True, "set_covered": 1.0, "coverage": 1.0,
        "calc_accuracy": 1.0, "style_score": 1.0, "cross_kp_pass": None,
        "calc_verified": True, "failed_items": [],
        "gs_id": f"gs-{kp_id}-v1", "items": 8, "calc_items": 2,
        "set_health": 1.0, "set_health_parts": {},
    }
    base.update(kw)
    return base


def report(rows, **summary):
    s = {
        "kps_total": len(rows),
        "kps_built": len([r for r in rows if r["status"] != "missing"]),
        "kps_frozen": len([r for r in rows if r["status"] == "frozen"]),
        "kps_covered": len([r for r in rows if r["set_covered"] == 1.0]),
        "coverage_rate_built": 1.0,
        "coverage_rate_frozen": None,
        "weak_kps": [],
        "blocked": False,
        "blocked_reasons": [],
    }
    s.update(summary)
    return {"schema_version": "1.0.0", "date": "2026-12-17", "mode": "sets_only",
            "subject": "acc", "base_model": None, "adapters": {},
            "by_kp": rows, "summary": s}


class TestJudgeCoverage(unittest.TestCase):
    def test_frozen_empty_is_vacuous_and_says_so(self):
        """frozen=0 时 §7.3 字面口径是空集恒真——判定放行，但必须不是靠假绿。"""
        r = report([row("kp-a")], kps_frozen=0)
        ok, probs = kml_eval.judge_coverage(r, require_built=False)
        self.assertTrue(ok)
        self.assertEqual(probs, [])

    def test_require_built_catches_missing_set(self):
        rows = [row("kp-a"), row("kp-b", set_covered=0.0, items=0, set_health=0.0)]
        r = report(rows)
        ok, probs = kml_eval.judge_coverage(r, require_built=True)
        self.assertFalse(ok)
        self.assertIn("kp-b", "".join(probs))

    def test_frozen_missing_set_fails(self):
        rows = [row("kp-a", status="frozen", set_covered=0.0)]
        r = report(rows, kps_frozen=1, coverage_rate_frozen=0.0)
        ok, probs = kml_eval.judge_coverage(r, require_built=False)
        self.assertFalse(ok)
        self.assertIn("kp-a", "".join(probs))


class TestJudgeRegress(unittest.TestCase):
    def test_drop_beyond_tolerance_fails(self):
        """降 0.05 > 容差 0.02 → 必须拦，且报出考点与指标名。"""
        base = report([row("kp-a", set_health=1.0)])
        cur = report([row("kp-a", set_health=0.95)])
        ok, probs = kml_eval.judge_regress(cur, base, 0.02)
        self.assertFalse(ok)
        joined = "".join(probs)
        self.assertIn("kp-a", joined)
        self.assertIn("set_health", joined)

    def test_drop_within_tolerance_passes(self):
        base = report([row("kp-a", set_health=1.0)])
        cur = report([row("kp-a", set_health=0.99)])
        ok, probs = kml_eval.judge_regress(cur, base, 0.02)
        self.assertTrue(ok, probs)

    def test_kp_disappearing_fails(self):
        base = report([row("kp-a"), row("kp-b")])
        cur = report([row("kp-a")])
        ok, probs = kml_eval.judge_regress(cur, base, 0.02)
        self.assertFalse(ok)
        self.assertIn("kp-b", "".join(probs))

    def test_metric_turning_null_fails(self):
        """原本能测（有数）现在测不了（null），是退化，不能当「不适用」放过。"""
        base = report([row("kp-a", calc_accuracy=1.0)])
        cur = report([row("kp-a", calc_accuracy=None)])
        ok, probs = kml_eval.judge_regress(cur, base, 0.02)
        self.assertFalse(ok)
        self.assertIn("calc_accuracy", "".join(probs))

    def test_null_in_baseline_not_compared(self):
        """基线本来就没测过的指标，不在比对范围，不该凭空判退化。"""
        base = report([row("kp-a", style_score=None)])
        cur = report([row("kp-a", style_score=0.5)])
        ok, probs = kml_eval.judge_regress(cur, base, 0.02)
        self.assertTrue(ok, probs)

    def test_all_metrics_checked_not_just_health(self):
        """每个指标都要单独查，不能只看 set_health 一个。"""
        for name in ("coverage", "calc_accuracy", "style_score", "set_covered", "items"):
            base = report([row("kp-a", **{name: 1.0})])
            cur = report([row("kp-a", **{name: 0.5})])
            ok, _ = kml_eval.judge_regress(cur, base, 0.02)
            self.assertFalse(ok, f"{name} 的退化没被拦住")


class TestBuildReport(unittest.TestCase):
    def test_real_data_covers_all_20(self):
        """对真实数据根跑一遍：20 个考点必须全部有题集。"""
        root = REPO / "data"
        if not (root / "kpo" / "acc" / "index.json").is_file():
            self.skipTest("无数据根")
        r = kml_eval.build_report(root, "acc", None)
        self.assertEqual(len(r["by_kp"]), 20)
        self.assertEqual(r["summary"]["kps_covered"], 20)
        self.assertEqual(r["mode"], "sets_only")

    def test_artifact_metrics_are_null_without_boards(self):
        """没有板书时产物层四项必须是 null，不能拿题集健康度冒充。"""
        root = REPO / "data"
        if not (root / "kpo" / "acc" / "index.json").is_file():
            self.skipTest("无数据根")
        r = kml_eval.build_report(root, "acc", None)
        for x in r["by_kp"]:
            for k in ("coverage", "calc_accuracy", "style_score", "cross_kp_pass"):
                self.assertIsNone(x[k], f"{x['kp_id']}.{k} 应为 null")


class TestReportRoundtrip(unittest.TestCase):
    def test_regress_cli_on_files(self):
        """走一遍 CLI：造两份报告文件，降 0.05 的那次退出码必须是 1。"""
        base = report([row("kp-a", set_health=1.0)])
        cur = copy.deepcopy(base)
        cur["by_kp"][0]["set_health"] = 0.95

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "base.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            (d / "cur.json").write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")

            # 把报告目录指到临时目录，避免污染真实 _build
            orig = kml_eval.REPORT_DIR
            kml_eval.REPORT_DIR = d / "reports"
            try:
                bad = kml_eval.main(["regress", "--baseline", str(d / "base.json"),
                                     "--current", str(d / "cur.json")])
                self.assertEqual(bad, 1)

                cur["by_kp"][0]["set_health"] = 0.995
                (d / "cur2.json").write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
                good = kml_eval.main(["regress", "--baseline", str(d / "base.json"),
                                      "--current", str(d / "cur2.json")])
                self.assertEqual(good, 0)
            finally:
                kml_eval.REPORT_DIR = orig


if __name__ == "__main__":
    unittest.main()

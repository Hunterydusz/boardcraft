"""依赖前置探测（deps.py）单元测试。"""

import os
import tempfile
import unittest
from pathlib import Path

import deps


class TestCheckDeps(unittest.TestCase):
    def test_report_covers_known_keys(self):
        report, missing = deps.check_deps(())
        # 报告键覆盖全部已知依赖（未探测项为 False 占位）
        known = set(deps._LIB_MODULES) | set(deps._CMD_NAMES) | set(deps._PATH_PROBES)
        self.assertEqual(set(report), known)
        self.assertEqual(missing, [])

    def test_required_appears_in_report(self):
        report, missing = deps.check_deps(deps.RENDER_DEPS)
        for key in deps.RENDER_DEPS:
            self.assertIn(key, report)
        # missing 只能是 required 子集，不抛栈
        self.assertTrue(set(missing) <= set(deps.RENDER_DEPS))

    def test_stage_constants_nonempty(self):
        self.assertTrue(deps.RENDER_DEPS)
        self.assertTrue(deps.AUDIO_DEPS)
        self.assertTrue(deps.COMPOSE_DEPS)
        self.assertIn("ffmpeg", deps.COMPOSE_DEPS)

    def test_missing_hint_lists_keys(self):
        hint = deps.missing_hint(["ffmpeg", "manim"])
        self.assertIn("ffmpeg", hint)
        self.assertIn("manim", hint)
        self.assertEqual(deps.missing_hint([]), "")


class TestPptMasterProbe(unittest.TestCase):
    """ppt-master 属仓库外目录依赖：`bc deps` 要在出片前就报缺，而不是等 `bc pptx` 中途炸。"""

    def test_pptx_group_declared(self):
        self.assertIn("ppt_master", deps.PPTX_DEPS)
        self.assertIn("pptx", deps.PPTX_DEPS)

    def test_ppt_master_hint_points_to_install_paths(self):
        hint = deps.missing_hint(["ppt_master"])
        self.assertIn("BOARDCRAFT_PPTMASTER_SKILL", hint)
        self.assertIn("repos/ppt-master", hint)

    def test_detects_env_override(self):
        """设 BOARDCRAFT_PPTMASTER_SKILL 且目录内有 svg_to_pptx.py → 探测为可用。"""
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            (scripts / "svg_to_pptx.py").write_text("# stub\n", encoding="utf-8")
            old = os.environ.get("BOARDCRAFT_PPTMASTER_SKILL")
            os.environ["BOARDCRAFT_PPTMASTER_SKILL"] = tmp
            try:
                report, missing = deps.check_deps(("ppt_master",))
            finally:
                if old is None:
                    os.environ.pop("BOARDCRAFT_PPTMASTER_SKILL", None)
                else:
                    os.environ["BOARDCRAFT_PPTMASTER_SKILL"] = old
        self.assertTrue(report["ppt_master"])
        self.assertEqual(missing, [])

    def test_env_without_exporter_is_not_enough(self):
        """目录存在但没有 svg_to_pptx.py → 不能算可用（避免空目录骗过探测）。"""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "scripts").mkdir()
            orig = deps._ppt_master_dir
            deps._ppt_master_dir = lambda: Path(tmp)  # 固定解析结果，排除本机其它候选干扰
            try:
                self.assertFalse(deps._ppt_master_available())
            finally:
                deps._ppt_master_dir = orig


if __name__ == "__main__":
    unittest.main()

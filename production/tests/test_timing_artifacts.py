"""口播时长预算与 tts/manim 产物溯源（board_audit 的 --timing / --artifacts）单元测试。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import board_audit
import tts_script
import manim_render
import tts_script


def _board(points=None, title="内部控制审计", target=None):
    points = ["短期偿债能力指标包括流动比率与速动比率"] if points is None else points
    meta = {"title": title, "source_card_ids": ["CARD-TOP-0001"]}
    if target is not None:
        meta["target_minutes"] = target
    return {"meta": meta, "theme": {"mode": "light", "font": "Microsoft YaHei"},
            "slides": [{"slide_id": "SLD-001", "title": title, "layout": "list",
                        "elements": [{"type": "bullet", "text": p, "level": 1} for p in points],
                        "speaker_notes": ""}]}


class TestTiming(unittest.TestCase):
    def test_估算含字数与停顿(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        board["slides"][0]["pause_after"] = 3
        est = board_audit.estimate_timing(board)
        self.assertEqual(1, est["pages"])
        self.assertEqual(3, est["pauses"])
        self.assertGreater(est["seconds"], 3)
        self.assertEqual(len(est["per_page"]), 1)

    def test_无目标时长不臆造告警(self):
        errors, warnings = board_audit.check_timing(_board())
        self.assertEqual(([], []), (errors, warnings))

    def test_超目标20_给出告警(self):
        board = _board(["内部控制审计的对象是对财务报告内部控制有效性发表审计意见"] * 20)
        board["meta"]["target_minutes"] = 0.1
        _, warnings = board_audit.check_timing(board)
        self.assertTrue(any("超出目标" in w for w in warnings))

    def test_低于目标20_给出告警(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        board["meta"]["target_minutes"] = 30
        _, warnings = board_audit.check_timing(board)
        self.assertTrue(any("低于目标" in w for w in warnings))

    def test_超过上限记错误(self):
        board = _board(["内部控制审计的对象是对财务报告内部控制有效性发表审计意见"] * 20)
        errors, _ = board_audit.check_timing(board, max_minutes=0.1)
        self.assertTrue(any("超过上限" in e for e in errors))

    def test_有真配音时用实测时长(self):
        board = _board(["内部控制审计的对象是对财务报告内部控制有效性发表审计意见"])
        segs = tts_script.build_segments(board)
        for seg in segs:
            seg["voice_status"] = "synthesized"
            seg["voice_duration_ms"] = 40000        # 每页 40s，实测明显长于估算
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.tts.json"
            path.write_text(json.dumps({"meta": {}, "segments": segs}, ensure_ascii=False),
                            encoding="utf-8")
            est = board_audit.estimate_timing(board, path)
        self.assertEqual(40.0, est["measured_seconds"])
        self.assertGreater(est["drift_pct"], 0)
        self.assertIn("measured_minutes", est)

    def test_部分段未合成不算实测(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        second = json.loads(json.dumps(board["slides"][0]))
        second["slide_id"] = "SLD-002"
        second["elements"] = [{"type": "bullet", "text": "速动比率剔除了存货", "level": 1}]
        board["slides"].append(second)
        segs = tts_script.build_segments(board)
        segs[0].update({"voice_status": "synthesized", "voice_duration_ms": 30000})
        segs[1].update({"voice_status": "estimated", "voice_duration_ms": 9000})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.tts.json"
            path.write_text(json.dumps({"meta": {}, "segments": segs}, ensure_ascii=False),
                            encoding="utf-8")
            self.assertIsNone(board_audit.estimate_timing(board, path).get("measured_seconds"))
            self.assertIsNone(board_audit._measured_seconds(path))

    def test_实测时按实测判目标偏离(self):
        board = _board(["内部控制审计的对象是对财务报告内部控制有效性发表审计意见"])
        board["meta"]["target_minutes"] = 0.2           # 估算约 9s 不超，实测 40s 才超
        segs = tts_script.build_segments(board)
        for seg in segs:
            seg.update({"voice_status": "synthesized", "voice_duration_ms": 40000})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.tts.json"
            path.write_text(json.dumps({"meta": {}, "segments": segs}, ensure_ascii=False),
                            encoding="utf-8")
            _, warnings = board_audit.check_timing(board, 0, path)
        self.assertTrue(any(w.startswith("实测") for w in warnings))


class TestArtifacts(unittest.TestCase):
    def _write_board(self, tmp: str, board) -> Path:
        path = Path(tmp) / "board.json"
        path.write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
        return path

    def test_同版产物无告警(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_board(tmp, _board())
            tts_dir, manim_dir = Path(tmp) / "tts", Path(tmp) / "manim"
            tts_dir.mkdir()
            manim_dir.mkdir()
            slug = tts_script._slug("内部控制审计")
            sha = board_audit.common.sha256_of(path)
            (tts_dir / f"{slug}.tts.json").write_text(json.dumps(
                {"meta": {"board_sha256": sha}, "segments": []}), encoding="utf-8")
            (manim_dir / f"{slug}.py").write_text(f"# board_sha256: {sha}\nprint(1)\n",
                                                  encoding="utf-8")
            errors, warnings, stats = board_audit.check_artifacts([path], tts_dir, manim_dir)
        self.assertEqual(([], []), (errors, warnings))
        self.assertEqual(1, stats["tts"])
        self.assertEqual(1, stats["manim"])

    def test_板书改过后产物判过期(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_board(tmp, _board())
            tts_dir, manim_dir = Path(tmp) / "tts", Path(tmp) / "manim"
            tts_dir.mkdir()
            manim_dir.mkdir()
            slug = tts_script._slug("内部控制审计")
            (tts_dir / f"{slug}.tts.json").write_text(json.dumps(
                {"meta": {"board_sha256": "0" * 64}, "segments": []}), encoding="utf-8")
            (manim_dir / f"{slug}.py").write_text(f"# board_sha256: {'0' * 64}\nprint(1)\n",
                                                  encoding="utf-8")
            _, warnings, stats = board_audit.check_artifacts([path], tts_dir, manim_dir)
        self.assertEqual(1, stats["tts_stale"])
        self.assertEqual(1, stats["manim_stale"])
        self.assertTrue(all("过期" in w for w in warnings))

    def test_旧版产物缺哈希只告警(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_board(tmp, _board())
            tts_dir, manim_dir = Path(tmp) / "tts", Path(tmp) / "manim"
            tts_dir.mkdir()
            manim_dir.mkdir()
            slug = tts_script._slug("内部控制审计")
            (tts_dir / f"{slug}.tts.json").write_text(json.dumps({"meta": {}, "segments": []}),
                                                      encoding="utf-8")
            (manim_dir / f"{slug}.py").write_text("print(1)\n", encoding="utf-8")
            _, warnings, _ = board_audit.check_artifacts([path], tts_dir, manim_dir)
        self.assertEqual(2, len(warnings))
        self.assertTrue(all("旧版" in w for w in warnings))

    def test_产物缺失不告警(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_board(tmp, _board())
            errors, warnings, stats = board_audit.check_artifacts(
                [path], Path(tmp) / "tts", Path(tmp) / "manim")
        self.assertEqual(([], []), (errors, warnings))
        self.assertEqual(0, stats["tts"])

    def test_骨架首行写出处标记(self):
        script = manim_render.build_scene_script(_board(), "slug", "BoardScene", "a" * 64)
        self.assertTrue(script.startswith("# board_sha256: " + "a" * 64))
        self.assertNotIn("board_sha256", manim_render.build_scene_script(_board(), "s", "BoardScene"))


if __name__ == "__main__":
    unittest.main()

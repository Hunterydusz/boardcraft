"""batch_render 版面门禁测试：溢出板书必须在配音前被阻断。"""

import argparse
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import batch_render

LONG = ("内部控制审计的对象是对财务报告内部控制有效性发表审计意见，范围涵盖企业层面控制与业务流程层面控制，"
        "需结合重要性水平与风险评估结果确定拟测试的控制及其覆盖期间")


def _board(points):
    return {
        "meta": {"title": "内部控制审计：范围、测试、缺陷评价与报告"},
        "theme": {"mode": "light", "font": "Microsoft YaHei"},
        "slides": [{
            "slide_id": "SLD-001",
            "title": "内部控制审计：范围、测试、缺陷评价与报告",
            "layout": "list",
            "elements": [{"type": "heading", "text": "内部控制审计", "level": 2}]
                        + [{"type": "bullet", "text": p, "level": 1} for p in points],
            "speaker_notes": "",
        }],
    }


def _args(**kw):
    base = dict(board=None, top_k=3, voice=None, rate=None, render=False, final=False,
                no_audio=True, no_subtitles=True, no_audit=False, height=720)
    base.update(kw)
    return argparse.Namespace(**base)


class TestBatchAuditGate(unittest.TestCase):
    def _run(self, board, args):
        with mock.patch.object(batch_render.rp, "resolve_board",
                               return_value=(board, Path("boards/x.json"), [])), \
                mock.patch.object(batch_render.rp, "write_tts", return_value=Path("a.json")) as tts, \
                mock.patch.object(batch_render.rp, "write_manim", return_value=Path("b.py")) as manim:
            result = batch_render._process_one({"card_id": "CARD-TOP-0001"}, args)
        return result, tts, manim

    def test_溢出板书被阻断且不配音(self):
        result, tts, manim = self._run(_board([LONG] * 6), _args())
        self.assertEqual("blocked", result["status"])
        self.assertTrue(any("版面溢出" in i for i in result["issues"]))
        tts.assert_not_called()
        manim.assert_not_called()

    def test_正常板书继续走流水线(self):
        result, tts, manim = self._run(_board(["短期偿债能力指标包括流动比率与速动比率"]), _args())
        self.assertEqual("ok", result["status"])
        tts.assert_called_once()
        manim.assert_called_once()

    def test_no_audit可跳过体检(self):
        result, tts, _ = self._run(_board([LONG] * 6), _args(no_audit=True))
        self.assertEqual("ok", result["status"])
        tts.assert_called_once()

    def test_阻断信息带页码与页标题(self):
        result, _, _ = self._run(_board([LONG] * 6), _args())
        issue = result["issues"][0]
        self.assertIn("p001", issue)
        self.assertIn("SLD-001", issue)

    def test_空口播页被阻断且不配音(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        board["slides"][0]["speaker_notes"] = "这里待补讲稿"
        result, tts, manim = self._run(board, _args())
        self.assertEqual("blocked", result["status"])
        self.assertTrue(any("口播" in i and "占位符" in i for i in result["issues"]))
        tts.assert_not_called()
        manim.assert_not_called()

    def test_no_audit同时跳过口播门禁(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        board["slides"][0]["speaker_notes"] = "这里待补讲稿"
        result, tts, _ = self._run(board, _args(no_audit=True))
        self.assertEqual("ok", result["status"])
        tts.assert_called_once()


class TestBatchFinalUsesVideoLine(unittest.TestCase):
    """--final 必须只走 board_video 这条唯一视频线（写 mp4 导出登记）。"""

    def _run(self, args):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        plan = {"mp4": Path("exports/x.mp4"), "pages": 1, "seconds": 12.0}
        with mock.patch.object(batch_render.rp, "resolve_board",
                              return_value=(board, Path("boards/x.json"), [])), \
                mock.patch.object(batch_render.rp, "write_tts", return_value=Path("a.json")), \
                mock.patch.object(batch_render.rp, "synthesize_voice") as voice, \
                mock.patch.object(batch_render.rp, "write_manim", return_value=Path("b.py")), \
                mock.patch.object(batch_render.rp, "compose") as old_compose, \
                mock.patch.object(batch_render.board_video, "render_board_video",
                                  return_value=plan) as video:
            result = batch_render._process_one({"card_id": "CARD-TOP-0001"}, args)
        return result, video, old_compose, voice

    def test_final走board_video且不碰旧合成线(self):
        result, video, old_compose, _ = self._run(_args(final=True, no_audio=False))
        self.assertEqual("ok", result["status"])
        video.assert_called_once()
        old_compose.assert_not_called()
        self.assertEqual(1, result["pages"])
        self.assertEqual(12.0, result["seconds"])

    def test_final透传字幕与体检开关(self):
        _, video, _, _ = self._run(_args(final=True, no_audio=False,
                                        no_subtitles=True, no_audit=True))
        kwargs = video.call_args.kwargs
        self.assertTrue(kwargs["subtitles"] is False)
        self.assertTrue(kwargs["audit"] is False)

    def test_final透传输出档(self):
        """--height 必须传到唯一视频线，否则批量出厂统一被降回 720P。"""
        _, video, _, _ = self._run(_args(final=True, no_audio=False, height=1080))
        self.assertEqual(1080, video.call_args.kwargs["height"])

    def test_final不渲染manim只出骨架(self):
        """--final 的视觉由 board_video 负责，Manim 渲染是纯浪费；骨架仍要写。"""
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        plan = {"mp4": Path("exports/x.mp4"), "pages": 1, "seconds": 12.0}
        with mock.patch.object(batch_render.rp, "resolve_board",
                              return_value=(board, Path("boards/x.json"), [])), \
                mock.patch.object(batch_render.rp, "write_tts", return_value=Path("a.json")), \
                mock.patch.object(batch_render.rp, "synthesize_voice"), \
                mock.patch.object(batch_render.rp, "write_manim", return_value=Path("b.py")) as manim, \
                mock.patch.object(batch_render.board_video, "render_board_video", return_value=plan):
            batch_render._process_one({"card_id": "CARD-TOP-0001"}, _args(final=True, no_audio=False))
        self.assertFalse(manim.call_args.args[2])  # render=False：只写骨架不渲染

    def test_dry不合成成片(self):
        result, video, old_compose, voice = self._run(_args())
        self.assertEqual("ok", result["status"])
        video.assert_not_called()
        old_compose.assert_not_called()
        voice.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""render_pipeline 出片门禁测试：版面溢出 / 口播空稿必须在配音前阻断。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import render_pipeline

LONG = ("内部控制审计的对象是对财务报告内部控制有效性发表审计意见，范围涵盖企业层面控制与业务流程层面控制，"
        "需结合重要性水平与风险评估结果确定拟测试的控制及其覆盖期间")


def _board(points=None, note=""):
    points = ["短期偿债能力指标包括流动比率与速动比率"] if points is None else points
    title = "内部控制审计：范围、测试、缺陷评价与报告"
    return {
        "meta": {"title": title, "source_card_ids": ["CARD-TOP-0001"]},
        "theme": {"mode": "light", "font": "Microsoft YaHei"},
        "slides": [{
            "slide_id": "SLD-001",
            "title": title,
            "layout": "list",
            "elements": [{"type": "heading", "text": "内部控制审计", "level": 2}]
                        + [{"type": "bullet", "text": p, "level": 1} for p in points],
            "speaker_notes": note,
        }],
    }


def _run(board, argv):
    with mock.patch.object(render_pipeline, "resolve_board",
                           return_value=(board, Path("boards/x.json"), [])), \
            mock.patch.object(render_pipeline, "write_tts") as tts, \
            mock.patch.object(render_pipeline, "write_manim") as manim, \
            mock.patch.object(sys, "argv", ["render_pipeline.py"] + argv):
        try:
            render_pipeline.main()
        except SystemExit as exc:
            return exc.code, tts, manim
    return 0, tts, manim


class TestRenderGates(unittest.TestCase):
    def test_溢出板阻断且不写口播(self):
        code, tts, manim = _run(_board([LONG] * 6), ["--board", "boards/x.json"])
        self.assertEqual(2, code)
        tts.assert_not_called()
        manim.assert_not_called()

    def test_口播占位符阻断(self):
        code, tts, _ = _run(_board(note="这里待补讲稿"), ["--board", "boards/x.json"])
        self.assertEqual(3, code)
        tts.assert_not_called()

    def test_干净板正常走链路(self):
        code, tts, _ = _run(_board(), ["--board", "boards/x.json"])
        self.assertEqual(0, code)
        tts.assert_called_once()

    def test_no_audit跳过两道体检(self):
        code, tts, _ = _run(_board([LONG] * 6, note="这里待补讲稿"),
                            ["--board", "boards/x.json", "--no-audit"])
        self.assertEqual(0, code)
        tts.assert_called_once()


if __name__ == "__main__":
    unittest.main()

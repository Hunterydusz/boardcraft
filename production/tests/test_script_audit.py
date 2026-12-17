"""口播脚本体检（board_audit.check_scripts）与教案式讲稿识别（tts_script）单元测试。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import board_audit
import tts_script

POINTS = ["内部控制审计的对象是对财务报告内部控制有效性发表审计意见",
          "控制测试先评价设计有效性，再测试运行有效性"]


def _board(points=None, note="", title="内部控制审计"):
    points = POINTS if points is None else points
    return {
        "meta": {"title": title, "source_card_ids": ["CARD-TOP-0001"]},
        "slides": [{
            "slide_id": "SLD-001",
            "title": title,
            "layout": "list",
            "elements": [{"type": "bullet", "text": p, "level": 1} for p in points],
            "speaker_notes": note,
        }],
    }


def _seg(narration, cues=None):
    return [{"slide_id": "SLD-001", "title": "T", "narration": narration,
             "cues": cues if cues is not None else ["[要点] x"],
             "pause_after": 1, "tts_marks": []}]


class TestCheckScripts(unittest.TestCase):
    def test_正常板无问题(self):
        errors, warnings = board_audit.check_scripts(_board())
        self.assertEqual([], errors)
        self.assertEqual([], warnings)

    def test_空口播报错(self):
        errors, _ = board_audit.check_scripts(_board(), _seg(""))
        self.assertTrue(any("口播为空" in e for e in errors))

    def test_只有停顿标记等同空稿(self):
        errors, _ = board_audit.check_scripts(_board(), _seg("[Pause:2s]"))
        self.assertTrue(any("口播为空" in e for e in errors))

    def test_占位符报错(self):
        errors, _ = board_audit.check_scripts(_board(), _seg("这里待补具体金额。"))
        self.assertTrue(any("占位符" in e for e in errors))

    def test_段数不符报错(self):
        errors, _ = board_audit.check_scripts(_board(), _seg("随便一段") + _seg("再来一段"))
        self.assertTrue(any("段数与页数不符" in e for e in errors))

    def test_超长口播仅告警(self):
        long_text = "这一页讲得很细。" * 40  # 约 320 字，按 4.5 字/秒约 71s
        errors, warnings = board_audit.check_scripts(_board(), _seg(long_text))
        self.assertEqual([], errors)
        self.assertTrue(any("单页偏长" in w for w in warnings))

    def test_口播未覆盖要点告警(self):
        errors, warnings = board_audit.check_scripts(_board(points=["长期股权投资的初始计量按成本法"]),
                                                     _seg("今天我们讲讲资产。" ))
        self.assertEqual([], errors)
        self.assertTrue(any("未出现本页任何要点主干" in w for w in warnings))

    def test_无要点页不因空稿报错(self):
        board = _board(points=[])
        board["slides"][0]["elements"] = [{"type": "asset", "text": "示意图"}]
        errors, _ = board_audit.check_scripts(board, _seg(""))
        self.assertEqual([], errors)

    def test_探针去括号后能匹配(self):
        board = _board(points=["关键绩效指标法（KPI）以战略为导向提取关键成功因素"])
        errors, warnings = board_audit.check_scripts(
            board, _seg("第一，关键绩效指标法以战略为导向提取关键成功因素等要点。"))
        self.assertEqual(([], []), (errors, warnings))


class TestPlanNote(unittest.TestCase):
    def test_编号教案提纲被判为提纲(self):
        note = "1. 引出概念。 2. 讲长期投资的主体与客体。 3. 收尾讲资本结构。"
        self.assertTrue(tts_script._is_plan_note(note))

    def test_板书结构说明被判为提纲(self):
        note = "板书按“城建税→烟叶税→对比”三段展开：先画城建税主线，再画烟叶税主线，最后用对比表并列。"
        self.assertTrue(tts_script._is_plan_note(note))

    def test_正常口播稿不算提纲(self):
        note = "财务管理是对资金的管理，主要包括投资和筹资两大领域。"
        self.assertFalse(tts_script._is_plan_note(note))

    def test_提纲不被当口播朗读(self):
        board = _board(note="1. 引出概念。 2. 先讲主体，再讲客体。 3. 收尾小结。")
        narration = tts_script.build_segments(board)[0]["narration"]
        self.assertNotIn("引出概念", narration)
        self.assertIn("内部控制审计", narration)


if __name__ == "__main__":
    unittest.main()

"""tts_script 估算字段（4.22 字/秒口径）与 --est-only 合并行为。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import config
import tts_script


def _board(slides):
    return {"meta": {"title": "测试板"}, "slides": slides}


def _slide(sid, bullets, pause=2):
    return {"slide_id": sid, "title": "标题", "pause_after": pause,
            "elements": [{"type": "bullet", "text": t, "level": 1} for t in bullets]}


class TestEstFields(unittest.TestCase):
    def test_段估算用配置语速(self):
        board = _board([_slide("SLD-001", ["短期偿债能力指标包括流动比率与速动比率"])])
        seg = tts_script.build_segments(board)[0]
        rate = config.Config.TTS_CHARS_PER_SEC
        self.assertEqual(4.22, rate)
        self.assertEqual(int(round(tts_script._spoken_chars(seg["narration"]) / rate * 1000)),
                         seg["est_ms"])

    def test_空格不计朗读字数(self):
        self.assertEqual(8, tts_script._spoken_chars("保本量 = 固定成本"))   # 3+1+4，空格不算
        self.assertEqual(4, tts_script._spoken_chars("[Pause:2s] 你好 世界"))

    def test_est_only保留配音结果(self):
        board = _board([_slide("SLD-001", ["短期偿债能力指标包括流动比率与速动比率"])])
        with tempfile.TemporaryDirectory() as tmp:
            board_path = Path(tmp) / "b.json"
            board_path.write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
            out = Path(tmp) / "out.tts.json"
            out.write_text(json.dumps({
                "meta": {"board_title": "测试板", "audio_status": "synthesized"},
                "segments": [{"slide_id": "SLD-001", "narration": "旧稿",
                              "voice_status": "synthesized", "voice_duration_ms": 12345}],
            }, ensure_ascii=False), encoding="utf-8")
            subprocess.run([sys.executable, str(ROOT / "scripts/tts_script.py"),
                            "--board", str(board_path), "--out", str(out), "--est-only"],
                           check=True, capture_output=True)
            data = json.loads(out.read_text(encoding="utf-8"))
        seg = data["segments"][0]
        self.assertEqual("synthesized", seg["voice_status"])
        self.assertEqual(12345, seg["voice_duration_ms"])      # 配音结果原样保留
        self.assertIn("est_ms", seg)                            # 只补估算字段
        self.assertEqual("synthesized", data["meta"]["audio_status"])
        self.assertEqual(4.22, data["meta"]["chars_per_sec"])


if __name__ == "__main__":
    unittest.main()

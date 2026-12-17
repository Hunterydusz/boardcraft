"""tts_voice 无 pydub / 无 ffmpeg 的音轨拼接与静音补齐测试。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import mp3_duration
import tts_voice


def _frame(bitrate_index=6, sr_index=1):
    """MPEG-2 Layer III / 24kHz / 48kbps 帧（144 字节 / 576 采样 = 24ms）。"""
    b2 = 0xE0 | (2 << 3) | (0b01 << 1)
    b3 = (bitrate_index << 4) | (sr_index << 2)
    length = int(576 / 8 * 48000 / 24000)
    return bytes([0xFF, b2, b3, 0x00]) + b"\x00" * (length - 4)


class TestSilence(unittest.TestCase):
    def test_静音帧与edge输出同格式(self):
        info = mp3_duration.frames(tts_voice._SILENT_FRAME)[0]
        self.assertEqual(48000, info["bitrate"])
        self.assertEqual(24000, info["sample_rate"])
        self.assertEqual(576, info["samples"])

    def test_静音按24ms量化(self):
        self.assertEqual(0, len(tts_voice._silence_ms(20)))       # 不足一帧
        self.assertAlmostEqual(0.024, mp3_duration.duration_seconds(tts_voice._silence_ms(24)),
                               places=3)
        self.assertAlmostEqual(0.48, mp3_duration.duration_seconds(tts_voice._silence_ms(500)),
                               places=3)        # 500ms → 20 帧 = 480ms

    def test_静音与语音可字节拼接(self):
        data = _frame() + tts_voice._SILENT_FRAME * 10
        self.assertAlmostEqual(0.264, mp3_duration.duration_seconds(data), places=3)


class TestVoiceRun(unittest.TestCase):
    """用假 TTS 引擎跑一遍 main，验证真合成 → 实测时长 → 音轨落盘。"""

    def _run(self, tmp: str, synth):
        tts_path = Path(tmp) / "x.tts.json"
        tts_path.write_text(json.dumps({
            "meta": {"board_title": "内部控制审计", "board_sha256": "0" * 64},
            "segments": [
                {"slide_id": "SLD-001", "title": "T", "narration": "第一句口播。",
                 "cues": [], "pause_after": 2, "tts_marks": []},
                {"slide_id": "SLD-002", "title": "T", "narration": "第二句口播。",
                 "cues": [], "pause_after": 0, "tts_marks": []},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(tts_voice, "TTS_DIR", Path(tmp)), \
                mock.patch.object(tts_voice, "_synthesize", side_effect=synth), \
                mock.patch.object(sys, "argv", ["tts_voice.py", "--tts", str(tts_path)]):
            tts_voice.main()
        return tts_path, Path(tmp) / "内部控制审计"

    def test_合成成功写实测毫秒(self):
        async def fake(text, voice, rate, out_path):
            Path(out_path).write_bytes(_frame() * 5)      # 0.12s

        with tempfile.TemporaryDirectory() as tmp:
            tts_path, out_dir = self._run(tmp, fake)
            data = json.loads(tts_path.read_text(encoding="utf-8"))
            self.assertEqual("synthesized", data["meta"]["audio_status"])
            self.assertEqual([120, 120], [s["voice_duration_ms"] for s in data["segments"]])
            self.assertEqual([0, 2120], [s["start_ms"] for s in data["segments"]])
            track = (out_dir / "voice.mp3").read_bytes()
        # 两段各 0.12s + 2s 停顿（静音按 24ms 量化取 1.992s）≈ 2.232s
        self.assertAlmostEqual(2.232, mp3_duration.duration_seconds(track), places=2)

    def test_合成失败降级估时不伪造成实测(self):
        async def boom(text, voice, rate, out_path):
            raise RuntimeError("网关不可达")

        with tempfile.TemporaryDirectory() as tmp:
            tts_path, _ = self._run(tmp, boom)
            data = json.loads(tts_path.read_text(encoding="utf-8"))
        self.assertEqual("pending_voice", data["meta"]["audio_status"])
        self.assertTrue(all(s["voice_status"] == "pending_voice" for s in data["segments"]))
        self.assertIn("网关不可达", data["segments"][0]["voice_error"])


class TestSubtitles(unittest.TestCase):
    def test_按标点切条且不超限(self):
        text = "第一，销量敏感系数等于边际贡献除以利润。第二，单价敏感系数等于销售收入除以利润。"
        cues = tts_voice._pack_cues(text, limit=40)
        self.assertTrue(all(len(c) <= 40 for c in cues))
        self.assertTrue(cues[0].startswith("第一，"))
        self.assertTrue(cues[-1].endswith("。"))
        self.assertEqual(text, "".join(cues))          # 不丢字

    def test_尾部碎条并回上一条(self):
        cues = tts_voice._pack_cues("第一，保本量用单位边际贡献计算。利润。", limit=40)
        self.assertFalse(any(len(c) < 8 for c in cues[1:]))

    def test_超长无标点硬切(self):
        cues = tts_voice._pack_cues("甲" * 95, limit=40)
        self.assertEqual([40, 40, 15], [len(c) for c in cues])

    def test_折行不超两行且超限加省略(self):
        self.assertEqual("一二三", tts_voice._wrap_subtitle("一二三"))
        wrapped = tts_voice._wrap_subtitle("甲" * 50)
        self.assertEqual(2, len(wrapped.split("\n")))
        self.assertTrue(wrapped.endswith("…"))

    def test_srt按字数比例铺时间轴(self):
        segs = [
            {"slide_id": "S1", "narration": "第一句。第二句。", "start_ms": 0, "end_ms": 10000},
            {"slide_id": "S2", "narration": "", "start_ms": 10000, "end_ms": 12000},
        ]
        srt = tts_voice._build_srt(segs)
        self.assertIn("00:00:00,000", srt)
        self.assertNotIn("S2", srt)
        self.assertEqual(1, srt.count("-->"))


def _parse_ms(stamp: str) -> int:
    hms, ms = stamp.split(",")
    h, m, s = [int(x) for x in hms.split(":")]
    return ((h * 60 + m) * 60 + s) * 1000 + int(ms)


class TestTimedSubtitles(unittest.TestCase):
    """TTS 边界 → 字幕实测时间轴（不是整段按字数平均）。"""

    TEXT = "第一句，收入确认五步法。第二步识别履约义务，并分摊交易价格。"
    BOUNDARIES = [
        {"text": "第一句，收入确认五步法。", "start_ms": 100, "end_ms": 2862},
        {"text": "第二步识别履约义务，并分摊交易价格。", "start_ms": 2912, "end_ms": 6000},
    ]

    def _srt(self, boundaries=None, end_ms=6000):
        segs = [{"slide_id": "S1", "narration": self.TEXT, "start_ms": 0, "end_ms": end_ms}]
        return tts_voice._build_srt(segs, {"S1": boundaries} if boundaries is not None else {})

    def test_句级边界直接作为字幕起止(self):
        srt = self._srt(self.BOUNDARIES)
        self.assertIn("00:00:00,100 --> 00:00:02,862", srt)
        self.assertIn("00:00:02,912 --> 00:00:06,000", srt)
        self.assertEqual(2, srt.count("-->"))          # 一条字幕不跨句

    def test_句内多条字幕仍在句内且末条收句末(self):
        text = ("第一条比较长的口播内容需要拆成两条字幕来显示，第二条同样要落在同一句的"
                "真实起止之内，句号。")
        boundaries = [{"text": text, "start_ms": 500, "end_ms": 4500}]
        segs = [{"slide_id": "S1", "narration": text, "start_ms": 0, "end_ms": 5000}]
        srt = tts_voice._build_srt(segs, {"S1": boundaries})
        stamps = [[_parse_ms(x) for x in b.split(" --> ")]
                  for b in srt.splitlines() if " --> " in b]
        self.assertGreaterEqual(len(stamps), 2)
        self.assertEqual(500, stamps[0][0])
        self.assertEqual(4500, stamps[-1][1])
        self.assertTrue(all(a < b for a, b in stamps))          # 单调不倒流
        self.assertTrue(all(500 <= a and b <= 4500 for a, b in stamps))   # 全在句内

    def test_边界对不上退回比例但仍在段内(self):
        bad = [{"text": "完全不同的句子。", "start_ms": 100, "end_ms": 2000}]
        srt = self._srt(bad)
        self.assertIn("00:00:00,000", srt)
        self.assertEqual(len(tts_voice._pack_cues(self.TEXT)), srt.count("-->"))

    def test_时间戳不越出段尾(self):
        boundaries = [{"text": "第一句，收入确认五步法。", "start_ms": 100, "end_ms": 9999}]
        srt = self._srt(boundaries, end_ms=3000)
        for line in srt.splitlines():
            if " --> " not in line:
                continue
            self.assertLessEqual(_parse_ms(line.split(" --> ")[1]), 3000)


class TestTimingSidecar(unittest.TestCase):
    """timings.json 落盘 + --srt-only 复用。"""

    def _run(self, tmp, synth):
        tts_path = Path(tmp) / "x.tts.json"
        tts_path.write_text(json.dumps({
            "meta": {"board_title": "收入确认", "board_sha256": "0" * 64},
            "segments": [{"slide_id": "SLD-001", "title": "T",
                          "narration": "第一句口播。第二句口播。",
                          "cues": [], "pause_after": 0, "tts_marks": []}],
        }, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(tts_voice, "TTS_DIR", Path(tmp)), \
                mock.patch.object(tts_voice, "_synthesize", side_effect=synth), \
                mock.patch.object(sys, "argv", ["tts_voice.py", "--tts", str(tts_path)]):
            tts_voice.main()
        return tts_path, Path(tmp) / "收入确认"

    def test_合成写timings并标实测来源(self):
        async def fake(text, voice, rate, out_path):
            Path(out_path).write_bytes(_frame() * 5)
            return [{"text": "第一句口播。", "start_ms": 0, "end_ms": 60},
                    {"text": "第二句口播。", "start_ms": 60, "end_ms": 120}]

        with tempfile.TemporaryDirectory() as tmp:
            tts_path, out_dir = self._run(tmp, fake)
            data = json.loads(tts_path.read_text(encoding="utf-8"))
            sidecar = json.loads((out_dir / "timings.json").read_text(encoding="utf-8"))
        self.assertEqual("tts_boundary", data["meta"]["timing_source"])
        self.assertEqual(1, data["meta"]["timed_segments"])
        self.assertEqual("tts_boundary", data["segments"][0]["timing_source"])
        self.assertEqual(2, data["segments"][0]["boundary_count"])
        self.assertEqual("boardcraft-tts-timings/v1", sidecar["schema"])
        self.assertEqual(2, len(sidecar["segments"]["SLD-001"]))

    def test_无边界时标比例且不写残留timings(self):
        async def fake(text, voice, rate, out_path):
            Path(out_path).write_bytes(_frame() * 5)
            return []

        with tempfile.TemporaryDirectory() as tmp:
            tts_path, out_dir = self._run(tmp, fake)
            data = json.loads(tts_path.read_text(encoding="utf-8"))
            self.assertEqual("proportional", data["meta"]["timing_source"])
            self.assertFalse((out_dir / "timings.json").exists())

    def test_降级段不写实测边界(self):
        async def boom(text, voice, rate, out_path):
            raise RuntimeError("网关不可达")

        with tempfile.TemporaryDirectory() as tmp:
            tts_path, out_dir = self._run(tmp, boom)
            data = json.loads(tts_path.read_text(encoding="utf-8"))
            self.assertEqual("proportional", data["meta"]["timing_source"])
            self.assertFalse((out_dir / "timings.json").exists())

    def test_srt_only复用已有边界(self):
        with tempfile.TemporaryDirectory() as tmp:
            seg_dir = Path(tmp) / "收入确认"
            seg_dir.mkdir()
            (seg_dir / "timings.json").write_text(json.dumps({
                "schema": "boardcraft-tts-timings/v1",
                "voice": "zh-CN-XiaoxiaoNeural",
                "segments": {"SLD-001": [
                    {"text": "第一句口播。", "start_ms": 200, "end_ms": 900},
                    {"text": "第二句口播。", "start_ms": 900, "end_ms": 1800},
                ]},
            }, ensure_ascii=False), encoding="utf-8")
            tts_path = Path(tmp) / "x.tts.json"
            tts_path.write_text(json.dumps({
                "meta": {"board_title": "收入确认"},
                "segments": [{"slide_id": "SLD-001", "narration": "第一句口播。第二句口播。",
                              "start_ms": 0, "end_ms": 1800}],
            }, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(tts_voice, "TTS_DIR", Path(tmp)), \
                    mock.patch.object(sys, "argv",
                                      ["tts_voice.py", "--tts", str(tts_path), "--srt-only"]):
                tts_voice.main()
            srt = (seg_dir / "收入确认.srt").read_text(encoding="utf-8")
        self.assertIn("00:00:00,200 --> 00:00:00,900", srt)
        self.assertIn("00:00:00,900 --> 00:00:01,800", srt)


if __name__ == "__main__":
    unittest.main()

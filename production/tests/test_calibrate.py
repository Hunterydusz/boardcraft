"""MP3 时长解析与语速校准工具（mp3_duration / tts_calibrate）单元测试。"""

import sys
import unittest
from pathlib import Path

from tests._support import requires_private_data

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import mp3_duration
import tts_calibrate


def _mpeg2_frame(bitrate_index=8, sr_index=1, pad=0) -> bytes:
    """构造一个 MPEG-2 Layer III 帧（24kHz / 64kbps，576 采样/帧，192 字节）。"""
    b2 = 0xE0 | (2 << 3) | (0b01 << 1)          # sync + MPEG2 + Layer III
    b3 = (bitrate_index << 4) | (sr_index << 2) | (pad << 1)
    length = 192 + pad
    return bytes([0xFF, b2, b3, 0x00]) + b"\x00" * (length - 4)


def _mp3_with_frames(n: int) -> bytes:
    return b"".join(_mpeg2_frame() for _ in range(n))


class TestMp3Duration(unittest.TestCase):
    def test_单帧时长按采样数折算(self):
        got = mp3_duration.duration_seconds(_mpeg2_frame())
        self.assertAlmostEqual(576 / 24000, got, places=6)

    def test_多帧累加(self):
        got = mp3_duration.duration_seconds(_mp3_with_frames(10))
        self.assertAlmostEqual(10 * 576 / 24000, got, places=6)

    def test_垃圾数据返回零(self):
        self.assertEqual(0.0, mp3_duration.duration_seconds(b"\x00" * 100))
        self.assertEqual(0.0, mp3_duration.duration_seconds(b""))

    def test_帧信息含码率与采样率(self):
        info = mp3_duration.frames(_mpeg2_frame())[0]
        self.assertEqual(64000, info["bitrate"])
        self.assertEqual(24000, info["sample_rate"])
        self.assertEqual(576, info["samples"])


@requires_private_data
class TestCalibrate(unittest.TestCase):
    def test_按注入测量值算语速(self):
        def fake(text, voice, rate):
            return {"chars": 100, "seconds": 25.0}      # 4.0 字/秒

        result = tts_calibrate.calibrate(boards=1, max_segments=2, measure_fn=fake)
        self.assertEqual(2, result["samples"])
        self.assertEqual(200, result["chars"])
        self.assertEqual(50.0, result["seconds"])
        self.assertEqual(4.0, result["cps"])
        self.assertEqual(4.0, result["suggested"])
        self.assertAlmostEqual(result["baseline"], tts_calibrate.Config.TTS_CHARS_PER_SEC)

    def test_测量失败如实记录不猜时长(self):
        def boom(text, voice, rate):
            raise RuntimeError("网络不可达")

        result = tts_calibrate.calibrate(boards=1, max_segments=1, measure_fn=boom)
        self.assertEqual(0, result["samples"])
        self.assertIsNone(result["cps"])
        self.assertIn("网络不可达", result["rows"][0]["error"])

    def test_停顿标记不计入字数(self):
        self.assertEqual("你好世界", tts_calibrate._clean("你好 [Pause:2s]世界"))


if __name__ == "__main__":
    unittest.main()

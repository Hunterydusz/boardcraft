"""MP4 出片线（board_video）单元测试：时长拼装 / 字幕滤镜 / 登记与核对 / dry 不落盘。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from tests._support import requires_private_data

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import board_video


def _board(points=("短期偿债能力指标包括流动比率与速动比率",), title="内部控制审计",
           pause=2.0, dark=False):
    return {"meta": {"title": title, "source_card_ids": ["CARD-TOP-0001"],
                     "source_ids": ["SRC-TXT-0001"], "created": "2026-12-14",
                     "version": "1.0"},
            "theme": {"mode": "dark" if dark else "light", "font": "Microsoft YaHei"},
            "slides": [{"slide_id": "SLD-001", "title": title, "layout": "list",
                        "elements": [{"type": "bullet", "text": p, "level": 1} for p in points],
                        "pause_after": pause, "speaker_notes": ""}]}


def _tts(tmp, segments):
    path = Path(tmp) / "x.tts.json"
    path.write_text(json.dumps({"segments": segments}, ensure_ascii=False), encoding="utf-8")
    return path


class TestDurations(unittest.TestCase):
    def test_配音时长加段后停顿(self):
        board = _board(pause=2.5)
        with tempfile.TemporaryDirectory() as tmp:
            tts = _tts(tmp, [{"slide_id": "SLD-001", "voice_duration_ms": 8000}])
            self.assertEqual([10.5], board_video.slide_durations(board, tts))

    def test_无配音回退到停顿(self):
        board = _board(pause=3)
        self.assertEqual([3.0], board_video.slide_durations(board, None))

    def test_无配音无停顿回退常量(self):
        board = _board(pause=0)
        self.assertEqual([board_video.EMPTY_SLIDE_SECONDS],
                         board_video.slide_durations(board, None))

    def test_极短段受下限兜底(self):
        board = _board(pause=0)
        with tempfile.TemporaryDirectory() as tmp:
            tts = _tts(tmp, [{"slide_id": "SLD-001", "voice_duration_ms": 100}])
            self.assertEqual([board_video.MIN_SLIDE_SECONDS],
                             board_video.slide_durations(board, tts))

    def test_tts缺失文件按无配音处理(self):
        board = _board(pause=4)
        self.assertEqual([4.0], board_video.slide_durations(board, Path("不存在.tts.json")))

    def test_只有估算时按est_ms且不重复加停顿(self):
        # est_ms 已含段内停顿，再加 pause_after 会双计
        board = _board(pause=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            tts = _tts(tmp, [{"slide_id": "SLD-001", "est_ms": 9000}])
            self.assertEqual([9.0], board_video.slide_durations(board, tts))

    def test_有音轨时按实测总长缩放估算(self):
        board = _board(pause=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            tts = _tts(tmp, [{"slide_id": "SLD-001", "est_ms": 9000}])
            voice = Path(tmp) / "voice.mp3"
            voice.write_bytes(b"\x00")
            from unittest import mock
            import mp3_duration
            with mock.patch.object(mp3_duration, "duration_seconds", return_value=12.0):
                self.assertEqual([12.0], board_video.slide_durations(board, tts, voice))


class TestConcat(unittest.TestCase):
    def test_末帧重复一次(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pngs = [work / "001.png", work / "002.png"]
            listing = board_video._concat_list(pngs, [2.0, 3.5], work)
            lines = listing.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(5, len(lines))
            self.assertEqual("file '001.png'", lines[0])
            self.assertEqual("duration 2.000", lines[1])
            self.assertEqual("duration 3.500", lines[3])
            self.assertEqual("file '002.png'", lines[4])


class TestRasterizeWait(unittest.TestCase):
    """Edge 已装常驻实例时 --screenshot 会先返回 0、PNG 稍后才落盘，必须轮询等待。"""

    def test_进程先返回截图稍后落盘也算成功(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            svg = work / "001.svg"
            svg.write_text("<svg/>", encoding="utf-8")
            png = work / "001.png"

            def fake_run(*a, **kw):
                import threading

                def later():
                    import time as _t
                    _t.sleep(0.4)
                    png.write_bytes(b"\x89PNG" + b"0" * 5000)

                threading.Thread(target=later, daemon=True).start()

                class R:
                    returncode = 0
                    stdout = ""
                    stderr = ""
                return R()

            with mock.patch.object(board_video.subprocess, "run", side_effect=fake_run):
                board_video._rasterize(svg, png, Path("edge.exe"), wait_s=5)
            self.assertTrue(png.is_file())

    def test_始终无产物要报错(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            svg = work / "001.svg"
            svg.write_text("<svg/>", encoding="utf-8")

            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            with mock.patch.object(board_video.subprocess, "run", return_value=R()):
                with self.assertRaises(board_video.BoardVideoError):
                    board_video._rasterize(svg, work / "001.png", Path("edge.exe"), wait_s=0.5)


class TestSubtitleFilter(unittest.TestCase):
    def test_浅底深字无描边(self):
        expr = board_video._subtitle_filter(Path("tts/a/a.srt"), dark=False)
        self.assertIn("Fontsize=17", expr)
        self.assertIn("Outline=0", expr)
        self.assertIn("PrimaryColour=&H00202020", expr)

    def test_深底浅字带描边(self):
        expr = board_video._subtitle_filter(Path("tts/a/a.srt"), dark=True)
        self.assertIn("Outline=1", expr)
        self.assertIn("PrimaryColour=&H00F5F5F5", expr)

    def test_Windows路径冒号转义(self):
        expr = board_video._subtitle_filter(Path(r"E:\x\a.srt"))
        self.assertIn("E\\:/x/a.srt", expr)


class TestRegistry(unittest.TestCase):
    def test_登记字段与核对(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "board.json"
            board.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            mp4 = root / "内部控制审计.mp4"
            mp4.write_bytes(b"\x00" * 8192)
            board_video._write_registry(mp4, _board(), board, 1, True, True, 12.0)
            reg = json.loads(mp4.with_suffix(".mp4.json").read_text(encoding="utf-8"))
            self.assertEqual("boardcraft-mp4-export/v1", reg["schema"])
            self.assertEqual("内部控制审计.mp4", reg["mp4"])
            self.assertEqual(8192, reg["mp4_bytes"])
            self.assertEqual(1, reg["slides"])
            self.assertEqual(12.0, reg["timeline_s"])
            self.assertTrue(reg["subtitles"] and reg["audio"])
            self.assertEqual(64, len(reg["mp4_sha256"]))
            # 登记自洽 → 无 ERROR
            self.assertEqual(0, board_video.verify_registry(root))
            # 产物被替换 → ERROR
            mp4.write_bytes(b"\x01" * 8192)
            self.assertEqual(1, board_video.verify_registry(root))

    def test_缺登记只记WARN(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "旧样片.mp4").write_bytes(b"\x00" * 4096)
            self.assertEqual(0, board_video.verify_registry(root))


@requires_private_data
class TestDryRun(unittest.TestCase):
    def test_dry不落盘(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board_path = root / "board.json"
            board_path.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            out = root / "exports"
            plan = board_video.render_board_video(board_path, out_dir=out, dry=True)
            self.assertEqual(1, plan["pages"])
            self.assertIsNone(plan["mp4"])
            self.assertFalse(out.exists())

    def test_题集外板缺配音也能出计划(self):
        with tempfile.TemporaryDirectory() as tmp:
            board_path = Path(tmp) / "board.json"
            board_path.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            plan = board_video.render_board_video(board_path, dry=True, audit=False)
            self.assertFalse(plan["audio"])
            self.assertGreaterEqual(plan["seconds"], board_video.MIN_SLIDE_SECONDS)


@requires_private_data
class TestThemeOverride(unittest.TestCase):
    def test_深色主题换深底色与暗调callout(self):
        import board_pptx
        dark = _board(dark=True)
        dark["slides"][0]["elements"].append({"type": "callout", "text": "易错点", "tone": "warn"})
        svg = "".join(board_pptx.build_svgs(dark).values())
        self.assertIn("#111827", svg)          # 深底
        self.assertIn("#3A2A08", svg)          # 暗调 warn callout 底
        light = _board()
        light["slides"][0]["elements"].append({"type": "callout", "text": "易错点", "tone": "warn"})
        light_svg = "".join(board_pptx.build_svgs(light).values())
        self.assertIn("#FEF3C7", light_svg)    # 浅底仍用原浅色 callout

    def test_覆盖主题只改本次出片(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "board.json"
            path.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            board_video.render_board_video(path, dry=True, theme="dark", audit=False)
            self.assertEqual("light", json.loads(path.read_text(encoding="utf-8"))["theme"]["mode"])


@requires_private_data
class TestOutputTier(unittest.TestCase):
    """输出档：版面恒 1280×720，只放大截图位图；登记区分成片画布与板书画布。"""

    def test_720档与原产线一致(self):
        self.assertEqual((1280, 720, 1.0), board_video.output_size(720))

    def test_1080档出1920x1080(self):
        self.assertEqual((1920, 1080, 1.5), board_video.output_size(1080))

    def test_1440档出2560x1440(self):
        self.assertEqual((2560, 1440, 2.0), board_video.output_size(1440))

    def test_非法档位报错(self):
        with self.assertRaises(board_video.BoardVideoError):
            board_video.output_size(900)

    def test_截图按设备缩放因子放大而非改窗口(self):
        from unittest import mock
        calls = {}

        def fake_run(cmd, **kw):
            calls["cmd"] = cmd

            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            return R()

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            svg = work / "001.svg"
            svg.write_text("<svg/>", encoding="utf-8")
            with mock.patch.object(board_video.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(board_video.BoardVideoError):
                    board_video._rasterize(svg, work / "001.png", Path("edge.exe"),
                                           scale=1.5, wait_s=0.3)
            cmd = calls["cmd"]
        # 窗口仍是 1280×720（版面不缩放），倍率交给设备缩放因子
        self.assertIn("--window-size=1280,720", cmd)
        self.assertIn("--force-device-scale-factor=1.5", cmd)

    def test_png尺寸按IHDR读出(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "x.png"
            ihdr = (1920).to_bytes(4, "big") + (1080).to_bytes(4, "big")
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + ihdr + b"\x00" * 5000)
            self.assertEqual((1920, 1080), board_video._png_size(png))

    def test_截图降级成720P要报错而不是静默出错版(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            svg = work / "001.svg"
            svg.write_text("<svg/>", encoding="utf-8")
            png = work / "001.png"
            ihdr = (1280).to_bytes(4, "big") + (720).to_bytes(4, "big")
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + ihdr + b"\x00" * 5000)

            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            with mock.patch.object(board_video.subprocess, "run", return_value=R()):
                with self.assertRaises(board_video.BoardVideoError) as ctx:
                    board_video._rasterize(svg, png, Path("edge.exe"), scale=1.5,
                                           expect=(1920, 1080), wait_s=0.3)
            self.assertIn("截图尺寸不符", str(ctx.exception))

    def test_登记记成片画布与板书画布两套(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "board.json"
            board.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            mp4 = root / "内部控制审计-1080p.mp4"
            mp4.write_bytes(b"\x00" * 8192)
            board_video._write_registry(mp4, _board(), board, 1, True, True, 12.0,
                                        canvas=(1920, 1080))
            reg = json.loads(mp4.with_suffix(".mp4.json").read_text(encoding="utf-8"))
            self.assertEqual({"width": 1920, "height": 1080}, reg["canvas"])
            self.assertEqual({"width": 1280, "height": 720}, reg["board_canvas"])

    def test_1080档产物名加后缀不覆盖720P(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "board.json"
            path.write_text(json.dumps(_board(), ensure_ascii=False), encoding="utf-8")
            plan = board_video.render_board_video(path, dry=True, audit=False, height=1080)
            self.assertEqual((1920, 1080), plan["canvas"])


if __name__ == "__main__":
    unittest.main()

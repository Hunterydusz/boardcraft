"""板书 → SVG / spec_lock / PPTX 桥接层单元测试（不依赖 ppt-master 真实安装）。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import board_pptx

BOARD = {
    "meta": {
        "title": "增值税计税逻辑",
        "source_card_ids": ["CARD-TOP-0001"],
        "source_ids": ["SRC-SLD-0046"],
        "created": "2026-12-14",
        "version": "v0.1",
    },
    "theme": {"mode": "light", "font": "Microsoft YaHei", "palette": "default"},
    "slides": [
        {
            "slide_id": "SLD-001",
            "title": "第二章 增值税",
            "layout": "list",
            "elements": [
                {"type": "heading", "text": "计税方法", "level": 2},
                {"type": "bullet", "text": "一般计税：销项 − 进项", "level": 1, "highlight": True},
                {"type": "callout", "text": "易错：全额计税、凭票扣税", "tone": "warn"},
                {"type": "table", "columns": ["方法", "口径"], "rows": [["一般计税", "销项−进项"]]},
            ],
            "speaker_notes": "先讲链条，再讲扣税凭证。",
        }
    ],
}


class TestSvgGeneration(unittest.TestCase):
    def test_画布与页面角色(self):
        svg = board_pptx.slide_to_svg(BOARD["slides"][0], board_pptx._theme(BOARD))
        self.assertIn('viewBox="0 0 1280 720"', svg)
        self.assertIn('data-pptx-page-role="content"', svg)
        # ppt-master 的 compact authoring 要求 font-family 只在根节点声明
        self.assertEqual(1, svg.count("font-family="))
        self.assertTrue(svg.rstrip().endswith("</svg>"))

    def test_元素类型都渲染出内容(self):
        svg = board_pptx.slide_to_svg(BOARD["slides"][0], board_pptx._theme(BOARD))
        for text in ("第二章 增值税", "计税方法", "一般计税", "易错", "方法"):
            self.assertIn(text, svg)

    def test_文本做XML转义(self):
        slide = dict(BOARD["slides"][0])
        slide["elements"] = [{"type": "bullet", "text": "A<B & C>D", "level": 1}]
        svg = board_pptx.slide_to_svg(slide, board_pptx._theme(BOARD))
        self.assertIn("&lt;", svg)
        self.assertIn("&amp;", svg)

    def test_长标题按字宽折行不越界(self):
        slide = {"title": "很长的标题" * 30, "elements": []}
        svg = board_pptx.slide_to_svg(slide, board_pptx._theme(BOARD))
        body_w = board_pptx.CANVAS_W - 2 * board_pptx.MARGIN_X
        for line in svg.replace("</text>", "\n").split("\n"):
            if "font-size" not in line:
                continue
            text = line.split(">", 1)[1] if ">" in line else ""
            size = int(line.split('font-size="')[1].split('"')[0])
            self.assertLessEqual(board_pptx._measure(text, size), body_w)

    def test_超长正文截断且留提示(self):
        slide = {"title": "t", "elements": [{"type": "bullet", "text": "内容" * 400, "level": 1}]}
        svg = board_pptx.slide_to_svg(slide, board_pptx._theme(BOARD))
        self.assertIn("超出画布", svg)
        self.assertLessEqual(svg.count("<text "), 30)

    def test_单行截断加省略号(self):
        out = board_pptx._truncate("很长的一段文字" * 10, 20, 100)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(board_pptx._measure(out, 20), 100)

    def test_callout按tone取色(self):
        warn = board_pptx.slide_to_svg(
            {"title": "t", "elements": [{"type": "callout", "text": "x", "tone": "warn"}]},
            board_pptx._theme(BOARD))
        self.assertIn(board_pptx.CALLOUT_PALETTE["warn"][0], warn)

    def test_多页命名(self):
        board = dict(BOARD)
        board["slides"] = [BOARD["slides"][0], BOARD["slides"][0]]
        svgs = board_pptx.build_svgs(board)
        self.assertEqual(["001.svg", "002.svg"], sorted(svgs))

    def test_dark主题换底色(self):
        board = dict(BOARD, theme={"mode": "dark", "font": "Microsoft YaHei"})
        svg = board_pptx.slide_to_svg(BOARD["slides"][0], board_pptx._theme(board))
        self.assertIn(board_pptx.THEME_DARK["bg"], svg)


class TestSpecLock(unittest.TestCase):
    def test_锁字段齐备且字号锚点全覆盖(self):
        lock = board_pptx.build_spec_lock(BOARD)
        self.assertTrue(lock.startswith("<!-- ppt-master-schema: spec-lock/v1 -->"))
        for key in ("## canvas", "## communication", "## typography", "## page_rhythm"):
            self.assertIn(key, lock)
        self.assertIn(f"- title: {board_pptx.TITLE_SIZE}", lock)
        self.assertIn(f"- heading: {board_pptx.HEADING_SIZE}", lock)
        self.assertIn(f"- caption: {board_pptx.SMALL_SIZE}", lock)
        self.assertIn("- primary_language: zh-Hans", lock)
        self.assertIn("- consumption_mode: presentation", lock)
        self.assertIn("- P01:", lock)

    def test_密板标dense(self):
        board = json.loads(json.dumps(BOARD))
        board["slides"][0]["elements"] += [{"type": "bullet", "text": f"要点{i}", "level": 1}
                                           for i in range(5)]
        self.assertIn("- P01: dense", board_pptx.build_spec_lock(board))


DENSE_BOARD = {
    "meta": {"title": "内部控制审计：范围、测试、缺陷评价与报告", "source_card_ids": ["CARD-TOP-0001"]},
    "theme": {"mode": "light", "font": "Microsoft YaHei", "palette": "default"},
    "slides": [{
        "slide_id": "SLD-001",
        "title": "内部控制审计：范围、测试、缺陷评价与报告",
        "layout": "list",
        "elements": [{"type": "heading", "text": "内部控制审计", "level": 2}] + [
            {"type": "bullet", "level": 1,
             "text": "内部控制审计的对象是对财务报告内部控制有效性发表审计意见，范围涵盖企业层面控制与业务流程层面控制，"
                     "需结合重要性水平与风险评估结果确定拟测试的控制及其覆盖期间"} for _ in range(6)],
        "speaker_notes": "",
    }],
}


class TestExportGuards(unittest.TestCase):
    def _board_file(self, tmp: str) -> Path:
        path = Path(tmp) / "board.json"
        path.write_text(json.dumps(BOARD, ensure_ascii=False), encoding="utf-8")
        return path

    def test_lint不过直接拒绝(self):
        bad = {"meta": {}, "slides": []}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(board_pptx.BoardPptxError):
                board_pptx.export_board_pptx(path, check_only=True)

    def test_check_only不调pptm(self):
        with mock.patch.object(board_pptx, "_run", side_effect=AssertionError("不应调用 ppt-master")):
            with mock.patch.object(board_pptx, "lint_or_raise", return_value=[]):
                with tempfile.TemporaryDirectory() as tmp:
                    result = board_pptx.export_board_pptx(self._board_file(tmp), check_only=True)
        self.assertEqual(1, result["slides"])
        self.assertIsNone(result["pptx"])

    def test_缺pptm时报错可读(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(board_pptx, "lint_or_raise", return_value=[]):
                with self.assertRaises(board_pptx.BoardPptxError) as ctx:
                    board_pptx.export_board_pptx(
                        self._board_file(tmp), skill_dir=Path(tmp) / "nope")
        self.assertIn("ppt-master", str(ctx.exception))

    def test_产物文件名去掉非法字符(self):
        board = {"meta": {"title": 'a/b:c*?"<>|d'}}
        self.assertEqual("abcd", board_pptx._stem(board, Path("x.json")))

    def test_版面溢出在调pptm前被拦(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dense.json"
            path.write_text(json.dumps(DENSE_BOARD, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(board_pptx, "lint_or_raise", return_value=[]), \
                    mock.patch.object(board_pptx, "_run", side_effect=AssertionError("不应调用 ppt-master")):
                with self.assertRaises(board_pptx.BoardPptxError) as ctx:
                    board_pptx.export_board_pptx(path, check_only=True)
        self.assertIn("版面溢出", str(ctx.exception))

    def test_no_audit放行溢出板(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dense.json"
            path.write_text(json.dumps(DENSE_BOARD, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(board_pptx, "lint_or_raise", return_value=[]):
                result = board_pptx.export_board_pptx(path, check_only=True, audit=False)
        self.assertEqual(1, result["slides"])


if __name__ == "__main__":
    unittest.main()

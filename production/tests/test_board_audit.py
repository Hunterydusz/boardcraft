"""板书体检、拆页与导出登记核对（board_audit）单元测试。"""

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import board_audit
import board_pptx
import textmetrics

LONG = ("内部控制审计的对象是对财务报告内部控制有效性发表审计意见，范围涵盖企业层面控制与业务流程层面控制，"
        "需结合重要性水平与风险评估结果确定拟测试的控制及其覆盖期间")


def _board(points, title="内部控制审计：范围、测试、缺陷评价与报告"):
    return {
        "meta": {"title": title, "source_card_ids": ["CARD-TOP-0001"],
                 "source_ids": ["SRC-SLD-0046"], "created": "2026-12-14", "version": "v0.1"},
        "theme": {"mode": "light", "font": "Microsoft YaHei", "palette": "default"},
        "slides": [{
            "slide_id": "SLD-001",
            "title": title,
            "layout": "list",
            # 正文小标题故意与页头不同：与页头同主题的 heading 会被 board_pptx 去重，不占版面
            "elements": [{"type": "heading", "text": "范围与测试要点", "level": 2}]
                        + [{"type": "bullet", "text": p, "level": 1, "highlight": False} for p in points],
            "speaker_notes": "",
        }],
    }


class TestScan(unittest.TestCase):
    def test_密页被检出(self):
        board = _board([LONG] * 6)
        hits = board_audit.scan_board(board)
        self.assertEqual(1, len(hits))
        self.assertIn("超出画布", hits[0]["note"])

    def test_宽松页不报(self):
        board = _board(["短期偿债能力指标包括流动比率与速动比率"])
        self.assertEqual([], board_audit.scan_board(board))

    def test_元素高度随文本增长(self):
        short = {"type": "bullet", "text": "短句", "level": 1}
        long = {"type": "bullet", "text": LONG, "level": 1}
        self.assertGreater(board_audit._height(long), board_audit._height(short))

    def test_表格高度按行数(self):
        small = {"type": "table", "columns": ["a"], "rows": [["1"]]}
        big = {"type": "table", "columns": ["a"], "rows": [["1"]] * 5}
        self.assertGreater(board_audit._height(big), board_audit._height(small))


class TestSplit(unittest.TestCase):
    def test_拆页后不再溢出(self):
        board = _board([LONG] * 6)
        new, before, after = board_audit.split_board(board)
        self.assertEqual(1, before)
        self.assertGreater(after, 1)
        self.assertEqual([], board_audit.scan_board(new))

    def test_拆页不丢内容(self):
        board = _board([LONG] * 6)
        new, _, _ = board_audit.split_board(board)
        texts = [e["text"] for s in new["slides"] for e in s["elements"] if e.get("type") == "bullet"]
        self.assertEqual(6, len(texts))
        for t in texts:
            self.assertIn(t, LONG if isinstance(LONG, str) else t)

    def test_编号与页码重排(self):
        board = _board([LONG] * 6)
        new, _, after = board_audit.split_board(board)
        ids = [s["slide_id"] for s in new["slides"]]
        self.assertEqual([f"SLD-{i:03d}" for i in range(1, after + 1)], ids)
        # 标题页码总数与实际页数一致
        import re
        for s in new["slides"]:
            m = re.search(r"（(\d+)/(\d+)）$", s["title"])
            self.assertIsNotNone(m, s["title"])
            self.assertEqual(after, int(m.group(2)))

    def test_续页补heading(self):
        board = _board([LONG] * 6)
        new, _, _ = board_audit.split_board(board)
        for s in new["slides"]:
            self.assertTrue(any(e.get("type") == "heading" for e in s["elements"]))

    def test_无溢出板原样返回(self):
        board = _board(["短要点一", "短要点二"])
        new, before, after = board_audit.split_board(board)
        self.assertEqual(before, after)
        self.assertEqual(board, new)

    def test_易错点页也能拆(self):
        board = _board([])
        board["slides"][0]["elements"] = [{"type": "heading", "text": "易错点提示", "level": 2}] + [
            {"type": "callout", "text": LONG, "tone": "warn"} for _ in range(6)]
        new, _, after = board_audit.split_board(board)
        self.assertGreater(after, 1)
        self.assertEqual([], board_audit.scan_board(new))


class TestRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dir = self.root / "exports"
        self.dir.mkdir()
        self.board_rel = "boards/示例板书.json"
        board_file = self.root / self.board_rel
        board_file.parent.mkdir(parents=True, exist_ok=True)
        board_file.write_text(json.dumps({"slides": [{}, {}]}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _check(self):
        return board_audit.check_registry(self.dir, root=self.root)

    def _pptx(self, name="示例.pptx", slides=2):
        path = self.dir / name
        with zipfile.ZipFile(path, "w") as zf:
            for i in range(1, slides + 1):
                zf.writestr(f"ppt/slides/slide{i}.xml", "<p/>")
        return path

    def _reg(self, name="示例.pptx", **over):
        pptx_path = self.dir / name
        board_path = self.root / self.board_rel
        data = {
            "schema": board_audit.REGISTRY_SCHEMA,
            "board": self.board_rel,
            "board_sha256": board_pptx._sha256(board_path),
            "pptx": name,
            # 产物不存在时（测“登记无产物”分支）哈希留空，只验证成对性
            "pptx_sha256": board_pptx._sha256(pptx_path) if pptx_path.exists() else "",
            "pptx_bytes": pptx_path.stat().st_size if pptx_path.exists() else 0,
            "canvas": {"width": board_pptx.CANVAS_W, "height": board_pptx.CANVAS_H},
            "slides": 2,
            "warnings": [],
            "generated": "2026-12-14",
        }
        data.update(over)
        (self.dir / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_成对且一致时无错误(self):
        self._pptx()
        self._reg()
        errors, warnings = self._check()
        self.assertEqual([], errors)
        self.assertEqual([], warnings)

    def test_缺登记报错(self):
        self._pptx()
        errors, _ = self._check()
        self.assertTrue(any("缺导出登记" in e for e in errors))

    def test_登记无产物报错(self):
        self._reg()
        errors, _ = self._check()
        self.assertTrue(any("产物缺失" in e for e in errors))

    def test_页数与PPTX实际不符报错(self):
        self._pptx(slides=3)
        self._reg(slides=2)
        errors, _ = self._check()
        self.assertTrue(any("登记 2 页，PPTX 实际 3 页" in e for e in errors))

    def test_画布常量不符报错(self):
        self._pptx()
        self._reg(canvas={"width": 1920, "height": 1080})
        errors, _ = self._check()
        self.assertTrue(any("登记画布" in e for e in errors))

    def test_pptx字段与文件名不符报错(self):
        self._pptx()
        self._reg(pptx="别的名字.pptx")
        errors, _ = self._check()
        self.assertTrue(any("pptx 字段" in e for e in errors))

    def test_schema不符报错(self):
        self._pptx()
        self._reg(schema="other/v1")
        errors, _ = self._check()
        self.assertTrue(any("schema 应为" in e for e in errors))

    def test_板书页数变化给警告(self):
        self._pptx(slides=3)
        self._reg(slides=3)  # 登记与 PPTX 都是 3 页，但板书只有 2 页 → “产物过期”警告
        errors, warnings = self._check()
        self.assertEqual([], errors)
        self.assertTrue(any("产物已过期" in w for w in warnings))

    def test_产物被替换报错(self):
        self._pptx()
        self._reg()
        self._pptx(slides=5)  # 产物被重写：哈希与页数都对不上
        errors, _ = self._check()
        self.assertTrue(any("pptx_sha256 与实际产物不符" in e for e in errors))

    def test_旧版登记缺哈希只警告(self):
        self._pptx()
        self._reg(pptx_sha256=None, pptx_bytes=None, board_sha256=None)
        path = self.dir / "示例.pptx.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("pptx_sha256", "pptx_bytes", "board_sha256"):
            data.pop(key, None)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        errors, warnings = self._check()
        self.assertEqual([], errors)
        self.assertTrue(any("缺 pptx_sha256" in w for w in warnings))

    def test_板书改动报产物过期(self):
        self._pptx()
        self._reg()
        board_path = self.root / self.board_rel
        board_path.write_text(json.dumps({"slides": [{}, {}], "meta": {"v": 2}},
                                          ensure_ascii=False), encoding="utf-8")
        errors, warnings = self._check()
        self.assertEqual([], errors)
        self.assertTrue(any("board_sha256" in w for w in warnings))

    def test_板书缺失给警告(self):
        self._pptx()
        self._reg(board="boards/不存在的板书.json")
        errors, warnings = self._check()
        self.assertEqual([], errors)
        self.assertTrue(any("无法溯源" in w for w in warnings))

    def test_损坏产物报错(self):
        (self.dir / "坏文件.pptx").write_bytes(b"not a zip")
        self._reg(name="坏文件.pptx")
        errors, _ = self._check()
        self.assertTrue(any("无法读取" in e for e in errors))

    def test_幻灯片计数忽略非slide条目(self):
        path = self.dir / "混合.pptx"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("ppt/slides/slide1.xml", "<p/>")
            zf.writestr("ppt/slides/_rels/slide1.xml.rels", "<r/>")
            zf.writestr("ppt/slideLayouts/slideLayout1.xml", "<l/>")
        self.assertEqual(1, board_audit.pptx_slide_count(path))


if __name__ == "__main__":
    unittest.main()

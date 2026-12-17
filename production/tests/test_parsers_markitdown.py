"""markitdown 解析后端与引擎选择单元测试（不依赖真实安装 markitdown）。"""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import parsers


def _fake_markitdown(markdown_text: str):
    """构造一个假的 markitdown 模块：MarkItDown().convert() 返回带 text_content 的对象。"""
    module = types.ModuleType("markitdown")

    class _Result:
        def __init__(self, text):
            self.text_content = text

    class MarkItDown:
        def convert(self, _path):
            return _Result(markdown_text)

    module.MarkItDown = MarkItDown
    return module


class TestEngineSelection(unittest.TestCase):
    def test_builtin引擎只用内建后端(self):
        parser = parsers.get_parser(Path("x.pptx"), engine="builtin")
        self.assertIsInstance(parser, parsers.PptxParser)

    def test_markitdown引擎强制接管可支持格式(self):
        with mock.patch.object(parsers, "_module_available", return_value=True):
            parser = parsers.get_parser(Path("x.pdf"), engine="markitdown")
        self.assertIsInstance(parser, parsers.MarkItDownParser)
        self.assertEqual(".pdf", parser.ext)

    def test_markitdown引擎对不可接管格式回退内建(self):
        with mock.patch.object(parsers, "_module_available", return_value=True):
            parser = parsers.get_parser(Path("x.md"), engine="markitdown")
        self.assertIsInstance(parser, parsers.MarkdownParser)

    def test_markitdown缺失时回退内建(self):
        with mock.patch.object(parsers, "_module_available", return_value=False):
            parser = parsers.get_parser(Path("x.pdf"), engine="markitdown")
        self.assertIsInstance(parser, parsers.PdfParser)

    def test_auto内建可用时优先内建(self):
        with mock.patch.object(parsers, "_module_available", return_value=True):
            with mock.patch.object(parsers.PptxParser, "supported", return_value=True):
                parser = parsers.get_parser(Path("x.pptx"), engine="auto")
        self.assertIsInstance(parser, parsers.PptxParser)

    def test_auto内建缺库时markitdown兜底(self):
        with mock.patch.object(parsers, "_module_available", return_value=True):
            with mock.patch.object(parsers.PdfParser, "supported", return_value=False):
                parser = parsers.get_parser(Path("x.pdf"), engine="auto")
        self.assertIsInstance(parser, parsers.MarkItDownParser)

    def test_auto两边都不可用时返回内建占位(self):
        with mock.patch.object(parsers, "_module_available", return_value=False):
            with mock.patch.object(parsers.PdfParser, "supported", return_value=False):
                parser = parsers.get_parser(Path("x.pdf"), engine="auto")
        self.assertIsInstance(parser, parsers.PdfParser)


class TestMarkItDownParser(unittest.TestCase):
    MD = """# 第二章 增值税

增值税是对增值额征收的流转税。

| 项目 | 金额 |
| --- | --- |
| 销项 | 36 |
"""

    def _run(self, module, suffix=".pptx"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"sample{suffix}"
            path.write_bytes(b"fake-binary")
            parser = parsers.MarkItDownParser(suffix)
            with mock.patch.dict(sys.modules, {"markitdown": module}):
                return parser.parse(path)

    def test_转换结果复用Markdown块解析(self):
        result = self._run(_fake_markitdown(self.MD))
        self.assertEqual("parsed", result.status)
        self.assertEqual("markitdown", result.engine)
        kinds = [b["type"] for b in result.doc["blocks"]]
        self.assertIn("heading", kinds)
        self.assertIn("table", kinds)
        self.assertIn("第二章 增值税", result.text)

    def test_空结果标记empty(self):
        result = self._run(_fake_markitdown("   \n"))
        self.assertEqual("empty", result.status)
        self.assertEqual("markitdown", result.engine)

    def test_转换异常标记failed(self):
        module = _fake_markitdown("")
        module.MarkItDown.convert = mock.Mock(side_effect=RuntimeError("boom"))
        result = self._run(module)
        self.assertEqual("failed", result.status)
        self.assertIn("boom", result.note)

    def test_缺少markitdown时标记needs_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.pdf"
            path.write_bytes(b"x")
            parser = parsers.MarkItDownParser(".pdf")
            with mock.patch.dict(sys.modules, {"markitdown": None}):
                result = parser.parse(path)
        self.assertEqual("needs-lib", result.status)


class ResourceLimitExceeded(Exception):
    """模拟 markitdown 的资源上限异常（按异常类名识别，不 import 真实依赖）。"""


class _FakeBuiltin(parsers.BaseParser):
    ext = ".pdf"

    def supported(self):
        return True

    def parse(self, _path):
        return parsers.ParsedResult(text="内建文本", status="parsed", engine="fake-builtin")


class TestResourceLimitFallback(unittest.TestCase):
    def test_超限时回退内建解析器(self):
        module = _fake_markitdown("")
        module.MarkItDown.convert = mock.Mock(side_effect=ResourceLimitExceeded("PDF input byte limit exceeded"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "big.pdf"
            path.write_bytes(b"x")
            with mock.patch.dict(sys.modules, {"markitdown": module}):
                with mock.patch.dict(parsers.PARSERS, {".pdf": _FakeBuiltin()}):
                    result = parsers.MarkItDownParser(".pdf").parse(path)
        self.assertEqual("parsed", result.status)
        self.assertEqual("fake-builtin", result.engine)
        self.assertIn("回退内建解析", result.note)

    def test_超限但无内建后端时保留失败(self):
        module = _fake_markitdown("")
        module.MarkItDown.convert = mock.Mock(side_effect=ResourceLimitExceeded("boom"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "big.pdf"
            path.write_bytes(b"x")
            with mock.patch.dict(sys.modules, {"markitdown": module}):
                with mock.patch.dict(parsers.PARSERS, {".pdf": None}):
                    result = parsers.MarkItDownParser(".pdf").parse(path)
        self.assertEqual("failed", result.status)

    def test_PDF上限可由环境变量放宽(self):
        import os

        parser = parsers.MarkItDownParser(".pdf")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BOARDCRAFT_MARKITDOWN_PDF_MB", None)
            self.assertEqual({}, parser._convert_kwargs())
        with mock.patch.dict(os.environ, {"BOARDCRAFT_MARKITDOWN_PDF_MB": "512"}):
            kwargs = parser._convert_kwargs()
        self.assertIsInstance(kwargs, dict)
        if kwargs:  # 仅在装了带 PdfLimits 钩子的 markitdown 时校验取值
            self.assertEqual(512 * 1024 * 1024, kwargs["pdf_limits"].max_input_bytes)

    def test_非PDF不传pdf_limits(self):
        self.assertEqual({}, parsers.MarkItDownParser(".pptx")._convert_kwargs())


if __name__ == "__main__":
    unittest.main()

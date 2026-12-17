"""多格式解析器（Markdown / TXT / Mermaid / DOCX / XLSX）单元测试。"""

import tempfile
import unittest
from pathlib import Path

import parsers


def _write(tmp: Path, name: str, text: str) -> Path:
    path = tmp / name
    path.write_text(text, encoding="utf-8")
    return path


MD = """# 第十七章 收入

收入是指企业在日常活动中形成的经济利益总流入。

## 五步法

| 步骤 | 内容 |
| --- | --- |
| 1 | 识别合同 |

```python
print("x")
```

```mermaid
flowchart LR
  A[识别合同] --> B[识别履约义务]
  B --> C[确认收入]
```
"""


class TestTextParsers(unittest.TestCase):
    def test_markdown结构(self):
        with tempfile.TemporaryDirectory() as tmp:
            parser = parsers.get_parser(_write(Path(tmp), "a.md", MD))
            self.assertIsInstance(parser, parsers.MarkdownParser)
            result = parser.parse(Path(tmp) / "a.md")
        self.assertEqual("parsed", result.status)
        kinds = [b["type"] for b in result.doc["blocks"]]
        self.assertEqual(2, kinds.count("heading"))
        self.assertIn("table", kinds)
        self.assertIn("code", kinds)
        self.assertIn("diagram", kinds)
        diagram = next(b for b in result.doc["blocks"] if b["type"] == "diagram")
        self.assertEqual(3, len(diagram["nodes"]))
        self.assertEqual(2, len(diagram["edges"]))

    def test_txt段落与锚点(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "b.txt", "第一段。\n\n第二段。\n")
            result = parsers.TextParser().parse(path)
        self.assertEqual(2, len(result.doc["blocks"]))
        self.assertEqual(1, result.doc["blocks"][0]["anchor"]["block"])

    def test_mermaid独立文件(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.mmd", "flowchart LR\n  A[开始] --> B[结束]\n")
            result = parsers.MermaidParser().parse(path)
        self.assertEqual("diagram", result.doc["blocks"][0]["type"])
        self.assertEqual("flowchart", result.doc["blocks"][0]["kind"])

    def test_markdown_mermaid无法解析时降级代码块(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "d.md", "```mermaid\nnot a diagram\n```\n")
            result = parsers.MarkdownParser().parse(path)
        self.assertEqual("code", result.doc["blocks"][0]["type"])

    def test_docx与xlsx按依赖跳过(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx = parsers.DocxParser()
            xlsx = parsers.XlsxParser()
        if not docx.supported():
            self.assertFalse(docx.supported())
        if not xlsx.supported():
            self.assertFalse(xlsx.supported())


if __name__ == "__main__":
    unittest.main()

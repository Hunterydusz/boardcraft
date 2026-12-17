"""来源摘要页补页（wiki_source_backfill.py）单元测试。

重点覆盖三件事：
1. 文件名 → 章节定位解析（分章导图路径里科目不能被 mindmaps 抢走）；
2. 无文本层材料页只写可核验事实，且明确声明缺语义摘要（不拿文件名冒充内容）；
3. 缺口收集与 force 保护（不覆盖人工/LLM 写的既有页）。
"""

import unittest

import wiki_source_backfill as wsb


class TestChapterInfo(unittest.TestCase):
    def test_parses_chapter_and_subject(self):
        info = wsb.parse_chapter_info(
            "第一章 总论.pdf",
            "raw/textbooks/mindmaps/简略思维导图/会计/第一章 总论.pdf",
        )
        self.assertEqual(info["chapter_no"], "一")
        self.assertEqual(info["chapter_name"], "总论")
        self.assertEqual(info["subject"], "会计")  # 不能被 mindmaps / 简略思维导图 抢走
        self.assertEqual(info["series"], "mindmaps")

    def test_label_keeps_chapter_prefix(self):
        info = {"chapter_no": "二十三", "chapter_name": "财务报告", "subject": "会计"}
        self.assertEqual(wsb._chapter_label(info), "会计 · 第二十三章 财务报告")

    def test_unparsable_name_yields_empty(self):
        info = wsb.parse_chapter_info("CPA税法100母题.doc", "raw/textbooks/question-bank/CPA600母题/CPA税法100母题.doc")
        self.assertEqual(info["chapter_no"], "")
        self.assertEqual(info["chapter_name"], "")
        # 目录层（question-bank）跳过，落到真正的子目录
        self.assertEqual(info["subject"], "CPA600母题")


class TestRenderNoTextPage(unittest.TestCase):
    def _source(self):
        return {
            "source_id": "SRC-TXT-0108",
            "original_name": "第一章 总论.pdf",
            "category": "textbooks",
            "imported_at": "2026-12-14T22:31:04",
            "status": "active",
            "raw_path": "raw/textbooks/mindmaps/简略思维导图/会计/第一章 总论.pdf",
            "sha256": "deadbeef",
            "parse_status": "empty",
        }

    def test_marks_missing_text_layer(self):
        facts = {
            "chapter": wsb.parse_chapter_info(self._source()["original_name"], self._source()["raw_path"]),
            "bytes": 411483,
            "pages": 2,
            "no_text_reason": "该 PDF 无文本层（图片型导出/扫描件），现有解析后端抽取字数为 0。",
            "evidence": [],
        }
        page = wsb.render_no_text_page(self._source(), facts, [])
        self.assertIn("page_kind: no-text", page)
        self.assertIn("无文本层", page)
        self.assertIn("411,483 字节", page)
        self.assertIn("会计 · 第一章 总论", page)
        # 不能出现伪造的语义摘要口吻
        self.assertNotIn("该材料解析后共", page)

    def test_renders_evidence_pointer(self):
        facts = {
            "chapter": {"chapter_no": "一", "chapter_name": "总论", "subject": "会计", "series": "mindmaps"},
            "bytes": 1,
            "pages": 1,
            "no_text_reason": "无文本层",
            "evidence": ["整册教材 `SRC-TXT-0056`（会计教材，已解析 1,069,154 字）"],
        }
        page = wsb.render_no_text_page(self._source(), facts, [])
        self.assertIn("## 正文证据", page)
        self.assertIn("SRC-TXT-0056", page)

    def test_no_evidence_says_so(self):
        facts = {"chapter": {}, "bytes": 1, "pages": None, "no_text_reason": "无文本层", "evidence": []}
        page = wsb.render_no_text_page(self._source(), facts, [])
        self.assertIn("暂无同科目整册教材来源可指", page)


class TestCollectMissing(unittest.TestCase):
    def test_skips_archived_and_existing(self):
        # 用 9900 段占位号，避开真实来源（9001 是样本、9002 起是本地生产来源）
        manifest = {
            "sources": [
                {"source_id": "SRC-TXT-9901", "status": "archived", "source_page": "_archive/wiki-sources/SRC-TXT-9901.md"},
                {"source_id": "SRC-TXT-9902", "status": "active", "source_page": "wiki/sources/SRC-TXT-9902.md"},
            ]
        }
        missing = wsb.collect_missing(manifest)
        self.assertNotIn("SRC-TXT-9901", [s["source_id"] for s in missing])
        # 9902 指向的页在真实仓库里不存在 → 仍算缺口（真值以文件为准，不信清单）
        self.assertIn("SRC-TXT-9902", [s["source_id"] for s in missing])

    def test_force_includes_existing(self):
        manifest = {"sources": [{"source_id": "SRC-TXT-9003", "status": "active",
                                 "source_page": "wiki/sources/SRC-TXT-9003.md"}]}
        self.assertEqual(len(wsb.collect_missing(manifest, force=True)), 1)


class TestRealRepoGap(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        stats = wsb.backfill(dry_run=True)
        self.assertEqual(stats["written"], 0)


class TestRawImmutable(unittest.TestCase):
    """解析产物必须落在 parsed/，绝不写回 raw/（raw 一旦入库即只读）。"""

    def test_parsed_path_under_parsed_dir(self):
        import common
        import parse_raw

        raw = common.ROOT / "raw" / "textbooks" / "某教材.pdf"
        source = {"source_id": "SRC-TXT-9999", "category": "textbooks"}
        parsed = parse_raw.ParsePipeline._parsed_path(source, raw)
        self.assertTrue(str(parsed).replace("\\", "/").startswith(str(common.PARSED).replace("\\", "/")))
        self.assertEqual(parsed.name, "SRC-TXT-9999.txt")


if __name__ == "__main__":
    unittest.main()

"""Ingest 落库（wiki_ingest.py）单元测试：去重、版本归档标记、dry-run 不写盘。

所有路径重定向到临时目录，不触碰真实 ``inbox/ raw/ manifests/``。
"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import wiki_ingest


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TestParseTextSanitize(unittest.TestCase):
    """解析文本里的孤立代理字符会直接崩掉 utf-8 写盘，必须先清洗。"""

    def test_lone_surrogate_replaced(self):
        from parse_raw import _clean_text

        cleaned = _clean_text("中文\ud835abc结尾")
        cleaned.encode("utf-8")  # 不清洗会抛 UnicodeEncodeError
        self.assertIn("中文", cleaned)
        self.assertIn("结尾", cleaned)

    def test_plain_text_untouched(self):
        from parse_raw import _clean_text

        self.assertEqual(_clean_text("正常文本 \n表格"), "正常文本 \n表格")


class TestIngest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.inbox = tmp / "inbox"
        self.raw = tmp / "raw"
        self.archive = tmp / "_archive"
        self.wiki = tmp / "wiki"
        self.manifest = tmp / "manifests" / "source-manifest.json"
        self.inbox.mkdir(parents=True)
        self.raw.mkdir(parents=True)

        self._patches = [
            mock.patch.object(common, "INBOX", self.inbox),
            mock.patch.object(common, "RAW", self.raw),
            mock.patch.object(common, "ARCHIVE", self.archive),
            mock.patch.object(common, "WIKI", self.wiki),
            mock.patch.object(common, "SOURCE_MANIFEST", self.manifest),
            mock.patch.object(common, "ROOT", tmp),
            mock.patch.object(common, "WIKI_LOG_MD", self.wiki / "log.md"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _write_inbox(self, name: str, text: str) -> Path:
        f = self.inbox / name
        f.write_text(text, encoding="utf-8")
        return f

    def _make_pipeline(self, dry_run: bool) -> wiki_ingest.IngestPipeline:
        return wiki_ingest.IngestPipeline(dry_run=dry_run)

    def test_dry_run_does_not_write_or_register(self):
        f = self._write_inbox("a.txt", "hello inbox")
        pipe = self._make_pipeline(dry_run=True)
        result = pipe._ingest_one(f, "textbooks")

        self.assertEqual(result.action, "added")
        self.assertFalse(result.raw_path.exists(), "dry-run 不应复制 raw 文件")
        self.assertEqual(pipe.manifest["sources"], [], "dry-run 不应登记清单")

    def test_dedupe_by_hash_skips(self):
        text = "same content"
        f = self._write_inbox("a.txt", text)
        pipe = self._make_pipeline(dry_run=True)
        pipe.manifest["sources"].append({
            "source_id": "SRC-TXT-0001", "original_name": "other.txt",
            "status": "active", "sha256": _sha(text), "raw_path": "raw/textbooks/other.txt",
        })
        result = pipe._ingest_one(f, "textbooks")
        self.assertEqual(result.action, "skipped-duplicate")
        self.assertEqual(result.source_id, "SRC-TXT-0001")

    def test_version_archive_marked_in_dry_run_but_not_moved(self):
        new_text = "new version"
        f = self._write_inbox("a.txt", new_text)
        pipe = self._make_pipeline(dry_run=True)
        old = {
            "source_id": "SRC-TXT-0001", "original_name": "a.txt",
            "status": "active", "sha256": _sha("old version"),
            "raw_path": "raw/textbooks/a.txt",
        }
        pipe.manifest["sources"].append(old)

        result = pipe._ingest_one(f, "textbooks")
        self.assertEqual(result.action, "archived-version")
        # dry-run：旧条目保持 active，不移动、不改写
        self.assertEqual(old["status"], "active")
        self.assertFalse(result.raw_path.exists())

    def test_real_run_copies_and_registers(self):
        f = self._write_inbox("a.txt", "real content")
        pipe = self._make_pipeline(dry_run=False)
        results = pipe.run()

        self.assertEqual(len(results), 1)
        self.assertTrue((self.raw / "textbooks" / "a.txt").exists())
        self.assertEqual(len(pipe.manifest["sources"]), 1)
        entry = pipe.manifest["sources"][0]
        self.assertEqual(entry["status"], "active")
        self.assertEqual(entry["sha256"], _sha("real content"))
        # 溯源页落 wiki/sources
        self.assertTrue((self.wiki / "sources").exists())

    def test_same_batch_source_ids_unique(self):
        # 同批落库多份同类物料：source_id 必须唯一递增，不得重号（dry-run 也占号）
        for i in range(3):
            self._write_inbox(f"doc-{i}.txt", f"content {i}")
        pipe = self._make_pipeline(dry_run=True)
        results = pipe.run()
        ids = [r.source_id for r in results]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3, f"同批编号不得重复：{ids}")
        self.assertEqual(ids, ["SRC-TXT-0001", "SRC-TXT-0002", "SRC-TXT-0003"])

    def test_nested_inbox_scanned_recursively(self):
        # inbox 物料按主题分目录存放：只扫顶层会整批漏掉，必须递归到子目录
        self._write_inbox("top.txt", "top content")
        sub = self.inbox / "textbooks" / "chapter"
        sub.mkdir(parents=True)
        (sub / "deep.txt").write_text("deep content", encoding="utf-8")

        results = self._make_pipeline(dry_run=False).run()
        names = sorted(r.original_name for r in results)
        self.assertEqual(names, ["deep.txt", "top.txt"])
        # 落点保留 inbox 子目录层级
        self.assertTrue((self.raw / "textbooks" / "textbooks" / "chapter" / "deep.txt").exists())

    def test_same_name_in_different_subdirs_coexist(self):
        # 不同子目录下的同名物料是两份物料：不得互相归档覆盖
        a_dir = self.inbox / "注会-模拟卷"
        b_dir = self.inbox / "注会100母题"
        a_dir.mkdir(parents=True)
        b_dir.mkdir(parents=True)
        (a_dir / "会计.txt").write_text("mock paper version", encoding="utf-8")
        (b_dir / "会计.txt").write_text("100 questions version", encoding="utf-8")

        pipe = self._make_pipeline(dry_run=False)
        results = pipe.run()

        self.assertEqual([r.action for r in results], ["added", "added"])
        self.assertTrue((self.raw / "textbooks" / "注会-模拟卷" / "会计.txt").exists())
        self.assertTrue((self.raw / "textbooks" / "注会100母题" / "会计.txt").exists())
        active = [s for s in pipe.manifest["sources"] if s["status"] == "active"]
        self.assertEqual(len(active), 2, "同名异目录两份物料都应保持 active")

    def test_asset_source_page_has_no_placeholder(self):
        # 图片素材来源页不写「待补/待核验」占位，避免进入 RAG 噪声与 Lint WARN
        f = self._write_inbox("fig.png", "binary")
        pipe = self._make_pipeline(dry_run=False)
        pipe.run()
        page = self.wiki / "sources" / "SRC-AST-0001.md"
        self.assertTrue(page.exists())
        text = page.read_text(encoding="utf-8")
        self.assertNotIn("待补", text)
        self.assertNotIn("待 LLM 补全", text)

    def _seed_placeholder_source(self, text: str = "教材正文：长期股权投资成本法与权益法转换。") -> dict:
        """造一条 active 来源登记 + 占位来源页，模拟「已入库但摘要未回溯」。"""
        raw = self.raw / "textbooks" / "a.txt"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(text, encoding="utf-8")
        page = self.wiki / "sources" / "SRC-TXT-0001.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            "---\nsource_id: SRC-TXT-0001\noriginal_name: a.txt\nstatus: active\n---\n\n"
            "# 来源摘要：a.txt\n\n- 原始文件：`raw/textbooks/a.txt`\n\n"
            "## 内容摘要\n（待 LLM 补全）\n\n## 提取要点\n- （待补）\n",
            encoding="utf-8",
        )
        entry = {
            "source_id": "SRC-TXT-0001", "original_name": "a.txt", "category": "textbooks",
            "raw_path": "raw/textbooks/a.txt", "sha256": _sha(text),
            "source_page": "wiki/sources/SRC-TXT-0001.md", "status": "active",
        }
        return entry

    def test_summarize_dry_run_only_reports(self):
        entry = self._seed_placeholder_source()
        pipe = self._make_pipeline(dry_run=True)
        pipe.manifest["sources"].append(entry)

        rows = pipe.backfill_summaries()

        self.assertEqual(rows, [{"source_id": "SRC-TXT-0001", "action": "would-summarize"}])
        page = self.wiki / "sources" / "SRC-TXT-0001.md"
        self.assertIn("（待 LLM 补全）", page.read_text(encoding="utf-8"), "dry-run 不得改写页面")

    def test_summarize_rewrites_placeholder_page(self):
        entry = self._seed_placeholder_source()
        pipe = self._make_pipeline(dry_run=False)
        pipe.manifest["sources"].append(entry)
        pipe.gen = mock.Mock()
        pipe.gen.summarize_source.return_value = {
            "summary": "本章讲长期股权投资成本法与权益法转换的处理。",
            "points": ["成本法转权益法需追溯调整"],
        }

        rows = pipe.backfill_summaries()

        self.assertEqual([r["action"] for r in rows], ["summarized"])
        text = (self.wiki / "sources" / "SRC-TXT-0001.md").read_text(encoding="utf-8")
        self.assertIn("成本法转权益法需追溯调整", text)
        self.assertNotIn("（待 LLM 补全）", text)

    def test_summarize_keeps_page_when_llm_unavailable(self):
        entry = self._seed_placeholder_source()
        pipe = self._make_pipeline(dry_run=False)
        pipe.manifest["sources"].append(entry)
        pipe.gen = mock.Mock()
        pipe.gen.summarize_source.return_value = None

        rows = pipe.backfill_summaries()

        self.assertEqual([r["action"] for r in rows], ["llm-unavailable"])
        self.assertIn("（待 LLM 补全）", (self.wiki / "sources" / "SRC-TXT-0001.md").read_text(encoding="utf-8"))

    def test_prune_removes_empty_text_page_and_keeps_provenance(self):
        # 解析为空的物料永远补不出摘要：删页，但 manifest 仍保留 raw_path 与哈希
        entry = self._seed_placeholder_source()
        raw = self.raw / "textbooks" / "a.txt"
        raw.unlink()  # 模拟图片型 PDF：无可读文本
        pipe = self._make_pipeline(dry_run=False)
        pipe.manifest["sources"].append(entry)

        rows = pipe.prune_empty_source_pages()

        self.assertEqual([r["action"] for r in rows], ["pruned"])
        self.assertFalse((self.wiki / "sources" / "SRC-TXT-0001.md").exists())
        self.assertEqual(entry["source_page"], "")
        self.assertEqual(entry["raw_path"], "raw/textbooks/a.txt")
        self.assertEqual(entry["sha256"], _sha("教材正文：长期股权投资成本法与权益法转换。"))

    def test_prune_keeps_page_when_text_available(self):
        entry = self._seed_placeholder_source()
        pipe = self._make_pipeline(dry_run=False)
        pipe.manifest["sources"].append(entry)

        rows = pipe.prune_empty_source_pages()

        self.assertEqual(rows, [], "有可读文本的占位页应留给 --summarize，不得删")
        self.assertTrue((self.wiki / "sources" / "SRC-TXT-0001.md").exists())

    def test_real_run_archives_old_version(self):
        # 既有旧版 raw 文件 + active 登记
        old_dir = self.raw / "textbooks"
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "a.txt").write_text("old version", encoding="utf-8")

        pipe = self._make_pipeline(dry_run=False)
        pipe.manifest["sources"].append({
            "source_id": "SRC-TXT-0001", "original_name": "a.txt",
            "status": "active", "sha256": _sha("old version"),
            "raw_path": "raw/textbooks/a.txt",
        })
        self._write_inbox("a.txt", "new version")

        results = pipe.run()
        new_entry = next(s for s in pipe.manifest["sources"] if s["status"] == "active")
        old_entry = next(s for s in pipe.manifest["sources"] if s["source_id"] == "SRC-TXT-0001")

        self.assertEqual(results[0].action, "archived-version")
        self.assertEqual(old_entry["status"], "archived")
        self.assertEqual(old_entry["superseded_by"], new_entry["source_id"])
        # 旧文件已移入归档，raw 内为新版本
        archived = list((self.archive / "raw" / "textbooks").glob("a-*.txt"))
        self.assertTrue(archived, "旧版应归档留存")
        self.assertEqual((old_dir / "a.txt").read_text(encoding="utf-8"), "new version")


if __name__ == "__main__":
    unittest.main()

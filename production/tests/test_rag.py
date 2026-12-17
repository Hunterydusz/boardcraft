"""RAG 检索器（rag_retriever.py）单元测试：嵌入、段落切块、新旧索引兼容、字面命中。"""

import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rag_retriever import Chunk, HashEmbedder, RagRetriever
from rag_eval import _check_baseline, _hit


class TestEmbedder(unittest.TestCase):
    def test_deterministic_and_normalized(self):
        emb = HashEmbedder(dim=256)
        v1 = emb.embed(["增值税 税率"])[0]
        v2 = emb.embed(["增值税 税率"])[0]
        self.assertEqual(v1, v2)
        norm = sum(x * x for x in v1) ** 0.5
        self.assertAlmostEqual(norm, 1.0, places=5)

    def test_empty_text_is_zero_vector_without_crash(self):
        emb = HashEmbedder()
        vec = emb.embed([""])[0]
        self.assertEqual(sum(vec), 0.0)


class TestSectionSplit(unittest.TestCase):
    def test_split_by_headings(self):
        body = "## 核心要点\n- 甲\n- 乙\n\n## 易错点\n- 丙\n"
        sections = RagRetriever._split_sections(body)
        titles = [t for t, _ in sections]
        self.assertIn("核心要点", titles)
        self.assertIn("易错点", titles)
        self.assertEqual(len(sections), 2)

    def test_long_segment_is_split(self):
        long_body = "## 要点\n" + "句子内容。" * 500
        sections = RagRetriever._split_sections(long_body)
        self.assertGreaterEqual(len(sections), 1)
        for _, seg in sections:
            self.assertLessEqual(len(seg), 2000)

    def test_no_heading_yields_single_block(self):
        sections = RagRetriever._split_sections("纯文本没有标题")
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0][0], "")


class TestLegacyIndexCompat(unittest.TestCase):
    def test_legacy_chunk_without_section_loads(self):
        # 旧版索引块没有 section 字段，加载时应回退空串而不抛错
        old = {"chunk_id": "x", "path": "cards/x.md", "layer": "card",
               "title": "旧块", "text": "旧文本", "card_id": "CARD-OLD", "source_id": "SRC-OLD"}
        chunk = Chunk(
            chunk_id=old["chunk_id"], path=old["path"], layer=old["layer"],
            title=old["title"], text=old["text"],
            section=old.get("section", ""),
            card_id=old.get("card_id", ""), source_id=old.get("source_id", ""),
        )
        self.assertEqual(chunk.section, "")
        self.assertEqual(chunk.card_id, "CARD-OLD")


class TestSearchInMemory(unittest.TestCase):
    def test_literal_title_hit(self):
        retriever = RagRetriever()
        text = "增值税 增值税 增值税税率与征税范围进出口计税"
        retriever.chunks = [Chunk(
            chunk_id="v", path="cards/vat.md", layer="card", title="增值税法思维导图",
            text=text, card_id="CARD-TOP-0080", source_id="SRC-SLD-0125",
            vector=retriever.embedder.embed([text])[0],
        )]
        hits = retriever.search("增值税税率")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["card_id"], "CARD-TOP-0080")
        self.assertIn("section", hits[0])


class TestSearchDedupe(unittest.TestCase):
    """同一张卡的多块不得同时占住榜位，否则真正该命中的卡被挤出 top-k。"""

    def _retriever(self):
        retriever = RagRetriever()
        body_top = "公司法律 公司法律 设立 股东出资 治理结构 核心要点"
        body_trace = "公司法律 公司法律 公司法律 第六章 设立 治理 溯源"
        other = "公司治理 公司治理 内部结构 外部机制 治理问题"
        chunks = [
            Chunk(chunk_id="a1", path="cards/a.md", layer="card", title="第六章 公司法律制度",
                  text=body_trace, card_id="CARD-TOP-0098", source_id="SRC-TXT-0001",
                  vector=retriever.embedder.embed([body_trace])[0],
                  title_vector=retriever.embedder.embed(["第六章 公司法律制度"])[0]),
            Chunk(chunk_id="a2", path="cards/a.md", layer="card", title="第六章 公司法律制度",
                  text=body_top, card_id="CARD-TOP-0098", source_id="SRC-TXT-0001",
                  vector=retriever.embedder.embed([body_top])[0],
                  title_vector=retriever.embedder.embed(["第六章 公司法律制度"])[0]),
            Chunk(chunk_id="b1", path="cards/b.md", layer="card", title="公司治理",
                  text=other, card_id="CARD-TOP-0051", source_id="SRC-TXT-0002",
                  vector=retriever.embedder.embed([other])[0],
                  title_vector=retriever.embedder.embed(["公司治理"])[0]),
        ]
        retriever.chunks = chunks
        return retriever

    def test_dedupe_keeps_best_chunk_per_card(self):
        hits = self._retriever().search("公司设立条件 股东出资 公司治理结构", top_k=5)
        ids = [h["card_id"] for h in hits]
        self.assertEqual(len(ids), len(set(ids)), f"同一张卡重复占位：{ids}")
        self.assertIn("CARD-TOP-0098", ids)

    def test_dedupe_can_be_disabled(self):
        hits = self._retriever().search("公司设立条件 股东出资 公司治理结构", top_k=5, dedupe=False)
        ids = [h["card_id"] for h in hits]
        self.assertGreater(len(ids), len(set(ids)), "dedupe=False 时应保留逐块明细")


class TestChunkIdUniqueness(unittest.TestCase):
    def test_pieces_of_same_section_get_distinct_ids(self):
        path = Path("cards/x.md")
        ids = {RagRetriever._chunk_id(path, "正文", i) for i in range(3)}
        self.assertEqual(len(ids), 3, "同小节的多个分片必须各有独立 chunk_id")


class TestCollectionBoundary(unittest.TestCase):
    def test_excludes_gaps_and_decisions(self):
        retriever = RagRetriever()
        files = retriever._collect_files()
        for path in files:
            self.assertNotIn("gaps", path.parts, f"Gap 目录不应进事实检索：{path}")
            self.assertNotIn("decisions", path.parts, f"Decision 目录不应进事实检索：{path}")


class TestCollectedFiles(unittest.TestCase):
    def test_gap_pages_are_excluded_from_wiki_evidence(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            wiki = root / "wiki"
            cards = root / "cards"
            gap_file = wiki / "gaps" / "nested" / "gap.md"
            entity_file = wiki / "entities" / "entity.md"
            gap_file.parent.mkdir(parents=True)
            entity_file.parent.mkdir(parents=True)
            cards.mkdir()
            gap_file.write_text("# Uncovered topic", encoding="utf-8")
            entity_file.write_text("# Entity evidence", encoding="utf-8")

            with ExitStack() as stack:
                stack.enter_context(patch("rag_retriever.common.WIKI", wiki))
                stack.enter_context(patch("rag_retriever.common.CARDS", cards))
                stack.enter_context(patch("rag_retriever.Config.RAG_SEARCH_CARDS", False))
                stack.enter_context(patch("rag_retriever.Config.RAG_SEARCH_WIKI", True))
                files = RagRetriever()._collect_files()

        self.assertEqual(files, [entity_file])


class TestPlaceholderPage(unittest.TestCase):
    """未回溯摘要的来源页只有占位符，进索引只会稀释排序，应被挡在索引外。"""

    def test_placeholder_source_page_is_detected(self):
        page = (
            "# 来源摘要：某教材.pdf\n\n"
            "- 原始文件：`raw/textbooks/某教材.pdf`\n"
            "- 分类：textbooks\n"
            "- 哈希：`" + "a1b2c3d4" * 8 + "`\n\n"
            "## 内容摘要\n（待 LLM 补全）\n\n"
            "## 提取要点\n- （待补）\n"
        )
        self.assertTrue(RagRetriever._is_placeholder_page(page))

    def test_page_with_real_summary_is_kept(self):
        page = (
            "# 来源摘要：某教材.pdf\n\n"
            "- 原始文件：`raw/textbooks/某教材.pdf`\n"
            "- 分类：textbooks\n"
            "- 哈希：`" + "a1b2c3d4" * 8 + "`\n\n"
            "## 内容摘要\n本章讲长期股权投资的成本法与权益法转换，含同一控制下合并的抵销处理。\n\n"
            "## 提取要点\n- 成本法转权益法需追溯调整\n"
        )
        self.assertFalse(RagRetriever._is_placeholder_page(page))

    def test_placeholder_pages_excluded_from_index(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            wiki = root / "wiki"
            cards = root / "cards"
            sources = wiki / "sources"
            sources.mkdir(parents=True)
            cards.mkdir()
            (sources / "SRC-TXT-0001.md").write_text(
                "# 来源摘要：x.pdf\n\n- 原始文件：`raw/x.pdf`\n- 哈希：`"
                + "f" * 64 + "`\n\n## 内容摘要\n（待 LLM 补全）\n\n## 提取要点\n- （待补）\n",
                encoding="utf-8",
            )
            (sources / "SRC-TXT-0002.md").write_text(
                "# 来源摘要：y.pdf\n\n## 内容摘要\n"
                "本题讲解收入确认五步法在建造合同中的应用与履约进度确认。\n",
                encoding="utf-8",
            )

            with ExitStack() as stack:
                stack.enter_context(patch("rag_retriever.common.WIKI", wiki))
                stack.enter_context(patch("rag_retriever.common.CARDS", cards))
                stack.enter_context(patch("rag_retriever.Config.RAG_SEARCH_CARDS", False))
                stack.enter_context(patch("rag_retriever.Config.RAG_SEARCH_WIKI", True))
                retriever = RagRetriever()
                stack.enter_context(patch.object(retriever, "_persist"))
                retriever.index()

        indexed = {Path(c.path).name for c in retriever.chunks}
        self.assertNotIn("SRC-TXT-0001.md", indexed)
        self.assertIn("SRC-TXT-0002.md", indexed)


class TestWeighting(unittest.TestCase):
    def test_weight_by_layer_and_type(self):
        knowledge = Chunk(chunk_id="k", path="cards/k.md", layer="card", title="T", text="x", card_type="topic")
        question = Chunk(chunk_id="q", path="cards/q.md", layer="card", title="T", text="x", card_type="question")
        wiki = Chunk(chunk_id="w", path="wiki/w.md", layer="wiki", title="T", text="x")
        r = RagRetriever()
        self.assertEqual(r._weight(knowledge), 1.0)
        self.assertEqual(r._weight(question), RagRetriever._QUESTION_WEIGHT)
        self.assertEqual(r._weight(wiki), RagRetriever._WIKI_WEIGHT)

    def test_unverified_cards_are_demoted(self):
        """draft / needs_review 未核验卡降权，stable 卡保持 1.0；题卡仍走题卡权重。"""
        draft = Chunk(chunk_id="d", path="cards/d.md", layer="card", title="T", text="x",
                      card_type="concept", status="draft")
        pending = Chunk(chunk_id="n", path="cards/n.md", layer="card", title="T", text="x",
                        card_type="concept", status="needs_review")
        stable = Chunk(chunk_id="s", path="cards/s.md", layer="card", title="T", text="x",
                       card_type="concept", status="stable")
        qes = Chunk(chunk_id="q", path="cards/q.md", layer="card", title="T", text="x",
                    card_type="question", status="draft")
        r = RagRetriever()
        self.assertEqual(r._weight(draft), RagRetriever._DRAFT_WEIGHT)
        self.assertEqual(r._weight(pending), RagRetriever._DRAFT_WEIGHT)
        self.assertEqual(r._weight(stable), RagRetriever._KNOWLEDGE_WEIGHT)
        self.assertEqual(r._weight(qes), RagRetriever._QUESTION_WEIGHT)
        self.assertLess(RagRetriever._DRAFT_WEIGHT, RagRetriever._KNOWLEDGE_WEIGHT)

    def test_stable_ranks_above_draft_on_equal_cosine(self):
        """同分时人工核验过的 stable 卡必须排在 draft 草稿卡之前。"""
        r = RagRetriever()
        text = "存货跌价准备 可变现净值 转回"
        vec = r.embedder.embed([text])[0]
        draft = Chunk(chunk_id="d", path="cards/d.md", layer="card", title="存货跌价准备",
                      text=text, card_id="CARD-CON-0100", card_type="concept",
                      status="draft", vector=vec)
        stable = Chunk(chunk_id="s", path="cards/s.md", layer="card", title="存货跌价准备",
                       text=text, card_id="CARD-CON-0101", card_type="concept",
                       status="stable", vector=vec)
        r.chunks = [draft, stable]
        hits = r.search("存货跌价准备")
        self.assertEqual(hits[0]["card_id"], "CARD-CON-0101")
        self.assertEqual(hits[0]["status"], "stable")

    def test_knowledge_ranks_above_question_on_equal_cosine(self):
        r = RagRetriever()
        text = "公司治理 股东 出资 设立"
        vec = r.embedder.embed([text])[0]
        knowledge = Chunk(chunk_id="k", path="cards/k.md", layer="card", title="公司法律制度",
                          text=text, card_id="CARD-TOP-0098", card_type="topic", vector=vec)
        question = Chunk(chunk_id="q", path="cards/q.md", layer="card", title="公司法律制度题集",
                         text=text, card_id="CARD-QES-0102", card_type="question", vector=vec)
        r.chunks = [question, knowledge]
        hits = r.search("公司法律")
        self.assertEqual(hits[0]["card_id"], "CARD-TOP-0098")


class TestHitJudgement(unittest.TestCase):
    def test_question_excluded_from_keyword_fallback(self):
        item = {"card_id": "CARD-TOP-0098", "title_kw": "公司法律"}
        qes_hit = {"card_id": "CARD-QES-0102", "card_type": "question",
                   "title": "经济法·第六章 公司法律制度 题集"}
        self.assertFalse(_hit(item, qes_hit))

    def test_exact_card_id_match_wins_regardless_of_type(self):
        item = {"card_id": "CARD-QES-0102", "title_kw": "公司法律"}
        qes_hit = {"card_id": "CARD-QES-0102", "card_type": "question", "title": "...题集"}
        self.assertTrue(_hit(item, qes_hit))


class TestBaselineGate(unittest.TestCase):
    baseline = {"aggregate": {"recall": {"recall@1": 0.971, "recall@3": 1.0, "recall@5": 1.0}, "mrr": 0.986}}

    def _agg(self, r1=0.971, r3=1.0, r5=1.0, mrr=0.986):
        return {"recall": {"recall@1": r1, "recall@3": r3, "recall@5": r5}, "mrr": mrr}

    def test_equal_to_baseline_passes(self):
        self.assertEqual(_check_baseline(self._agg(), self.baseline), [])

    def test_small_dip_within_tolerance_passes(self):
        self.assertEqual(_check_baseline(self._agg(r1=0.957), self.baseline), [])

    def test_recall1_regression_blocks(self):
        failed = _check_baseline(self._agg(r1=0.914), self.baseline)
        self.assertEqual([f["metric"] for f in failed], ["recall@1"])

    def test_mrr_regression_blocks(self):
        failed = _check_baseline(self._agg(mrr=0.90), self.baseline)
        self.assertEqual([f["metric"] for f in failed], ["mrr"])

    def test_multiple_regressions_all_reported(self):
        failed = _check_baseline(self._agg(r1=0.8, r5=0.94), self.baseline)
        self.assertEqual({f["metric"] for f in failed}, {"recall@1", "recall@5"})


class TestIndexSchemaFreshness(unittest.TestCase):
    """索引缓存除源文件指纹外还要比对 schema：块字段结构变化必须触发重建。"""

    def _write(self, root, payload):
        path = root / "rag-index.json"
        path.write_text(__import__("json").dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def _chunks(self):
        return [{"chunk_id": "c1", "path": "cards/x.md", "layer": "card", "title": "标题",
                 "section": "", "text": "正文", "card_id": "CARD-TOP-0001",
                 "source_id": "SRC-TXT-0001", "card_type": "topic"}]

    def test_legacy_index_without_schema_rebuilds(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._write(root, {"embedder": "HashEmbedder", "fingerprint": {"a": [1, 2]},
                                      "chunks": self._chunks()})
            r = RagRetriever()
            with patch("rag_retriever.Config.RAG_INDEX_PATH", path), \
                 patch.object(r, "_fingerprint", return_value={"a": [1, 2]}), \
                 patch.object(r, "index") as rebuild:
                r._load_or_index()
            rebuild.assert_called_once()

    def test_current_schema_loads_cache(self):
        from rag_retriever import INDEX_SCHEMA
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = self._write(root, {"schema": INDEX_SCHEMA, "embedder": "HashEmbedder",
                                      "fingerprint": {"a": [1, 2]}, "chunks": self._chunks()})
            r = RagRetriever()
            with patch("rag_retriever.Config.RAG_INDEX_PATH", path), \
                 patch.object(r, "_fingerprint", return_value={"a": [1, 2]}), \
                 patch.object(r, "index") as rebuild:
                r._load_or_index()
            rebuild.assert_not_called()
            self.assertEqual(r.chunks[0].card_type, "topic")


if __name__ == "__main__":
    unittest.main()

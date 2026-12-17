"""wiki_card_gen 逐窗派生（--by-chunk）：一章一张卡、溯源、去重与保护边界。

为什么要这组测试：默认派生一来源一卡且只看 `text[:6000]`，大教材 99% 内容进不了
卡片。逐窗派生把每窗文本单独喂给抽取，必须保证：喂进去的是**窗口**而不是文件头、
重跑不重复造卡、过小窗口（前言/目录）不成卡、新卡一律 draft、必须显式指定 --source。
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import wiki_card_gen as wcg


class _EchoGen:
    """假 LLM：把收到的材料开头回显进标题，便于断言"喂进去的是哪段文本"。"""

    def __init__(self):
        self.seen = []

    def fill_card(self, text, name):
        self.seen.append(text)
        head = text.replace("\n", "")[:12]
        return {"title": "", "points": [f"要点：{head}"], "pitfalls": [], "board_tip": "先讲主线"}


class TestByChunk(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.parsed = root / "parsed" / "textbooks"
        self.parsed.mkdir(parents=True)
        (root / "cards" / "concepts").mkdir(parents=True)
        (root / "cards" / "topics").mkdir(parents=True)
        self.card_manifest = root / "manifests" / "card-manifest.json"
        self.source_manifest = root / "manifests" / "source-manifest.json"
        (root / "manifests").mkdir()
        (root / "wiki" / "sources").mkdir(parents=True)
        (root / "wiki" / "sources" / "SRC-T-1.md").write_text("摘要", encoding="utf-8")

        self._patches = [
            mock.patch.object(common, "ROOT", root),
            mock.patch.object(common, "PARSED", root / "parsed"),
            mock.patch.object(common, "CARDS", root / "cards"),
            mock.patch.object(common, "CARD_MANIFEST", self.card_manifest),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
            # 派生会 append_log 到 wiki/log.md：不重指就会把测试痕迹写进真日志
            mock.patch.object(common, "WIKI_LOG_MD", root / "wiki" / "log.md"),
        ]
        for p in self._patches:
            p.start()
        # CARD_DIR 在类定义时求值，需按临时目录重指
        self._dir_patch = mock.patch.object(wcg.CardGenPipeline, "CARD_DIR", {
            "concept": root / "cards" / "concepts",
            "topic": root / "cards" / "topics",
            "question": root / "cards" / "questions",
            "comparison": root / "cards" / "comparisons",
            "synthesis": root / "cards" / "synthesis",
        })
        self._dir_patch.start()

        self.text = (
            "## 第一章 存货\n" + "存货确认与初始计量。" * 40 + "\n\n"
            "## 第二章 固定资产\n" + "固定资产折旧与后续支出。" * 40 + "\n\n"
            "## 第三章 无形资产\n" + "研发支出资本化与摊销。" * 40 + "\n"
        )
        (self.parsed / "SRC-T-1.txt").write_text(self.text, encoding="utf-8")
        common.save_json(self.source_manifest, {"sources": [{
            "source_id": "SRC-T-1", "original_name": "教材-OCR.txt", "category": "textbooks",
            "raw_path": "raw/textbooks/教材-OCR.txt", "source_page": "wiki/sources/SRC-T-1.md",
            "parsed_path": "parsed/textbooks/SRC-T-1.txt",
            "status": "active", "parse_status": "text",
        }]})
        common.save_json(self.card_manifest, {"cards": []})
        self.gen = _EchoGen()

    def tearDown(self):
        self._dir_patch.stop()
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _pipeline(self, **kw):
        params = dict(only_source="SRC-T-1", force_type=True, by_chunk=True,
                      min_chunk_chars=100, target_chars=400)
        params.update(kw)
        pipe = wcg.CardGenPipeline(**params)
        pipe.gen = self.gen
        return pipe

    def test_每窗一张卡且喂进去的是窗口文本(self):
        pipe = self._pipeline()
        cards = pipe.run_by_chunk()
        self.assertGreaterEqual(len(cards), 3)
        # 第二张卡收到的材料应以第二章开头，而不是文件首段
        self.assertTrue(any(t.lstrip("# ").startswith("第二章") for t in self.gen.seen),
                        [t[:20] for t in self.gen.seen])
        for card in cards:
            self.assertTrue(card["path"].startswith("cards/"))

    def test_新卡一律draft且挂原来源(self):
        pipe = self._pipeline()
        pipe.run_by_chunk()
        manifest = common.load_json(self.card_manifest)
        self.assertTrue(manifest["cards"])
        for card in manifest["cards"]:
            self.assertEqual(card["status"], "draft")
            self.assertEqual(card["source_ids"], ["SRC-T-1"])

    def test_重跑不重复造卡(self):
        self._pipeline().run_by_chunk()
        first = len(common.load_json(self.card_manifest)["cards"])
        pipe2 = self._pipeline()
        again = pipe2.run_by_chunk()
        self.assertEqual(again, [])
        self.assertEqual(len(common.load_json(self.card_manifest)["cards"]), first)
        self.assertTrue(any("同名卡片已存在" in s for s in pipe2.skipped))

    def test_过小窗口不成卡(self):
        pipe = self._pipeline(min_chunk_chars=10_000)
        cards = pipe.run_by_chunk()
        self.assertEqual(cards, [])
        self.assertTrue(pipe.skipped)
        self.assertIn("过小", pipe.skipped[0])

    def test_limit截断(self):
        pipe = self._pipeline(limit=1)
        cards = pipe.run_by_chunk()
        self.assertEqual(len(cards), 1)

    def test_噪声小标题退回来源加序号(self):
        src = {"source_id": "SRC-T-1", "original_name": "教材-OCR.txt"}
        pipe = self._pipeline()
        self.assertEqual(pipe._chunk_title(src, {"index": 7, "title": "0 ' ' 、并且海礻市场"}), "教材 第 7 节")
        self.assertEqual(pipe._chunk_title(src, {"index": 3, "title": "长段切片 3"}), "教材 第 3 节")
        self.assertEqual(pipe._chunk_title(src, {"index": 9, "title": "第一章（第22-44页，28649字）"}), "第一章")

    def test_window只派生指定窗(self):
        all_cards = self._pipeline().run_by_chunk()
        self.assertGreaterEqual(len(all_cards), 3)
        target = all_cards[1]["window"]
        # 清空清单后只派生第 N 窗
        common.save_json(self.card_manifest, {"cards": []})
        pipe = self._pipeline(window=target)
        cards = pipe.run_by_chunk()
        self.assertEqual([c["window"] for c in cards], [target])

    def test_卡片带依据范围溯源(self):
        cards = self._pipeline().run_by_chunk()
        body = (common.ROOT / cards[0]["path"]).read_text(encoding="utf-8")
        self.assertIn("## 溯源", body)
        self.assertIn("- 依据范围：证据窗口", body)
        self.assertIn("SRC-T-1", body)

    def test_跨章窗口裁到本章再派生(self):
        """按页切块的窗口可能从上一章尾巴开始：裁开后两章各成一张卡，谁都不混章。"""
        mixed = (
            "上一章收尾：合营安排的其他事实和情况说明。" * 6 + "\n\n"
            "## 第四章 借款费用\n" + "借款费用资本化条件与停止资本化。" * 12 + "\n"
        )
        (self.parsed / "SRC-T-1.txt").write_text(mixed, encoding="utf-8")
        cards = self._pipeline().run_by_chunk()
        self.assertTrue(cards)
        fed = self.gen.seen
        # 上一章残段单独成卡，且不与本章内容混在同一份材料里
        self.assertTrue(any(t.lstrip("# ").startswith("上一章收尾") for t in fed), [t[:20] for t in fed])
        self.assertTrue(any(t.lstrip("# ").startswith("第四章") for t in fed), [t[:20] for t in fed])
        for t in fed:
            self.assertFalse("合营安排" in t and "借款费用" in t, t[:40])
        bodies = [(common.ROOT / c["path"]).read_text(encoding="utf-8") for c in cards]
        self.assertTrue(any("已按章边界裁去头部上一章残段" in b for b in bodies))
        self.assertTrue(any("头部" in b and "原属上一章残段" in b for b in bodies))

    def test_无解析文本被跳过(self):
        (self.parsed / "SRC-T-1.txt").unlink()
        pipe = self._pipeline()
        self.assertEqual(pipe.run_by_chunk(), [])
        self.assertTrue(any("无解析文本" in s for s in pipe.skipped))

    def test_window_区间只派生该段(self):
        all_cards = self._pipeline().run_by_chunk()
        idxs = sorted(c["window"] for c in all_cards)
        self.assertGreaterEqual(len(idxs), 3)
        common.save_json(self.card_manifest, {"cards": []})
        lo, hi = idxs[0], idxs[1]
        pipe = self._pipeline(window_range=(lo, hi))
        cards = pipe.run_by_chunk()
        self.assertEqual(sorted(c["window"] for c in cards), [lo, hi])

    def test_页眉标题改用正文小节名(self):
        """OCR 教材按页切块时窗口标题是「第 312 页」，不能当卡名，取正文小节标题。"""
        src = {"source_id": "SRC-T-1", "original_name": "会计教材-OCR.txt"}
        pipe = self._pipeline()
        win = {"index": 312, "title": "第 312 页",
               "text": "## 第 312 页\n2026 年注册会计师全国统一考试辅导教材\n"
                       "第二节 承租人会计处理\n承租人应当确认使用权资产和租赁负债。"}
        self.assertEqual(pipe._chunk_title(src, win), "第二节 承租人会计处理")

    def test_页眉标题且正文无小节时退回来源名(self):
        src = {"source_id": "SRC-T-1", "original_name": "教材-OCR.txt"}
        pipe = self._pipeline()
        win = {"index": 5, "title": "第 5 页", "text": "## 第 5 页\n\n初级、中级、注会课程加VX\n"}
        self.assertEqual(pipe._chunk_title(src, win), "教材 第 5 节")

    def test_默认模式仍是一来源一卡(self):
        pipe = self._pipeline(by_chunk=False)
        cards = pipe.run()
        self.assertEqual(len(cards), 1)  # 默认路径不逐窗，仍是一来源一卡


class TestTrimToChapter(unittest.TestCase):
    def test_窗口头部的上一章残段被裁掉(self):
        text = ("上一章尾：合营安排的其他事实和情况说明，包括共同控制的判断。" * 2
                + "\n\n第八章 负债\n\n应付账款按实际发生额入账。")
        body, trimmed = wcg._trim_to_chapter(text, 5)
        self.assertTrue(trimmed)
        self.assertTrue(body.startswith("第八章"))
        self.assertNotIn("上一章尾", body)

    def test_章标题在开头时不裁(self):
        text = "第八章 负债\n\n" + "应付账款按实际发生额入账。" * 10
        body, trimmed = wcg._trim_to_chapter(text, 5)
        self.assertFalse(trimmed)
        self.assertEqual(body, text)

    def test_尾部下一章太短就不裁(self):
        # 尾部只是下一章的开头几行，裁掉反而只剩碎片
        text = "第七章 资产减值\n\n" + "减值测试以资产组为基础。" * 20 + "\n\n第九章 职工薪酬\n短"
        body, trimmed = wcg._trim_to_chapter(text, 100)
        self.assertFalse(trimmed)
        self.assertEqual(body, text)

    def test_页眉重复本章标题不算章边界(self):
        """OCR 每页页眉都印本章名：不认已出现过的章序号，否则会把本章从中间劈开。"""
        text = (
            "## 第 199 页\n\n第九章职工薪酬\n" + "设定受益计划的步骤三与步骤四。" * 30
            + "\n\n## 第 200 页\n\n第九章职工薪酬\n" + "第四节 辞退福利的确认与计量。" * 30
        )
        seen = {"九"}
        body, trimmed = wcg._split_chapter_head(text, 100, seen)[1:]
        self.assertFalse(trimmed)
        self.assertIn("步骤三", body)

    def test_正文里的章名引用不算章边界(self):
        """正文常写「第二十八章 每股收益的规定计算…」，行首也是「第X章」，不能当边界。"""
        text = (
            "## 第 208 页\n\n第十章股份支付\n" + "股份支付的会计处理。" * 30
            + "\n\n根据第二十八章 每股收益的规定计算每股收益。\n"
            + "六 长期股权投资规定适用范围外，其余按金融工具处理。\n"
            + "继续讲股份支付。" * 30
        )
        head, body, trimmed = wcg._split_chapter_head(text, 100, {"十"})
        self.assertFalse(trimmed)
        self.assertIn("第二十八章", body)

    def test_章标题行判定(self):
        self.assertTrue(wcg._looks_like_chapter_line("第十一章借款费用~~ 21s I"))
        self.assertFalse(wcg._looks_like_chapter_line("第二十八章 每股收益的规定计算每股收益。"))
        self.assertFalse(wcg._looks_like_chapter_line("六 长期股权投资规定适用范围外，"))
        # 超过 30 字的长行（正文句子）一律不算
        self.assertFalse(wcg._looks_like_chapter_line("第十三章" + "金融工具与保险合同" * 4))

    def test_OCR乱码小标题不当卡名(self):
        """「（四）因｛昔款百发生的辅助费用」这类 OCR 乱码要洗掉或放弃，不能进文件名。"""
        # 怪括号被清掉后仍可作标题
        self.assertEqual(wcg._sanitize_title("（四）因｛昔款百发生的辅助费用"),
                         "（四）因昔款百发生的辅助费用")
        # 单侧引号 = 被截断，整行放弃
        self.assertEqual(wcg._sanitize_title("（三）“为使资产达到预定可使用或者可销售状态所必"), "")
        # 汉字太少也放弃
        self.assertEqual(wcg._sanitize_title("| | 2os I"), "")

    def test_单窗重跑也认得前面出现过的章(self):
        """seen_chapters 由全来源按序扫描维护，单窗重跑时旧章页眉同样不该被当成新边界。"""
        same_chapter = "## 第 202 页\n\n第九章职工薪酬\n" + "其他长期职工福利。" * 40
        self.assertFalse(wcg._split_chapter_head(same_chapter, 100, {"九"})[2])
        # 集合里没有「九」时才当成新章开头（残段够长就切）
        next_chapter = ("## 第 202 页\n\n第九章职工薪酬\n上一节残留的正文若干字用来凑够残段长度。"
                        "\n\n第十章股份支付\n" + "股份支付的环节与工具类型。" * 40)
        head, body, trimmed = wcg._split_chapter_head(next_chapter, 100, {"九"})
        self.assertTrue(trimmed)
        self.assertIn("第十章", body)
        self.assertIn("第九章", head)


class TestSlug(unittest.TestCase):
    def test_标题里的序号点号不吃掉正文(self):
        # 曾用 Path.stem，把「. 取得现金股利…」当后缀，文件名只剩「3」
        self.assertEqual(wcg.CardGenPipeline._slug("3. 取得现金股利或利润的处理"),
                         "3-取得现金股利或利润的处理")

    def test_来源文件名仍去扩展名(self):
        self.assertEqual(wcg.CardGenPipeline._slug("2026注会会计教材-OCR.pdf"), "2026注会会计教材-ocr")


class TestCliGuard(unittest.TestCase):
    def test_by_chunk缺source直接报错(self):
        with mock.patch("sys.argv", ["wiki_card_gen", "--by-chunk"]):
            with self.assertRaises(SystemExit):
                wcg.main()

    def test_window参数解析(self):
        import argparse
        p = argparse.ArgumentParser()
        self.assertEqual(wcg._parse_window("", p), (0, None))
        self.assertEqual(wcg._parse_window("37", p), (37, None))
        self.assertEqual(wcg._parse_window("37-45", p), (0, (37, 45)))
        self.assertEqual(wcg._parse_window(" 8 - 8 ", p), (8, None))
        with self.assertRaises(SystemExit):
            wcg._parse_window("45-37", p)
        with self.assertRaises(SystemExit):
            wcg._parse_window("abc", p)

    # -- LLM 不可用时必须中止，不得落占位卡 ---------------------------------


class TestAbortOnLLMFailure(TestByChunk):
    """LLM 402/429/未配置时必须中止派生，不能写「（待补）」空壳卡。"""

    def test_LLM返回None时中止且不写占位卡(self):
        class _DeadGen:
            last_error = "LLM 调用失败：HTTP 402 Insufficient Balance"

            def fill_card(self, text, name):
                return None

        pipe = self._pipeline()
        pipe.gen = _DeadGen()
        with self.assertRaises(wcg.CardGenAbort) as ctx:
            pipe.run_by_chunk()
        self.assertIn("402", str(ctx.exception))
        # 关键断言：盘上不能出现任何「（待补）」空壳卡，清单也不能登记
        self.assertEqual(list((wcg.CardGenPipeline.CARD_DIR["concept"]).glob("CARD-*.md")), [])
        self.assertEqual(common.load_json(self.card_manifest)["cards"], [])

    def test_抽取结果无要点时中止(self):
        class _TitleOnlyGen:
            last_error = None

            def fill_card(self, text, name):
                return {"title": "只有标题没有要点", "points": [], "pitfalls": []}

        pipe = self._pipeline()
        pipe.gen = _TitleOnlyGen()
        with self.assertRaises(wcg.CardGenAbort):
            pipe.run_by_chunk()
        self.assertEqual(common.load_json(self.card_manifest)["cards"], [])

    def test_中止前已写成功的卡保留并登记(self):
        """半程中止不能把已写好的卡一起丢：清单要与盘上一致。"""
        calls = {"n": 0}
        healthy = _EchoGen()

        class _FlakyGen:
            last_error = None

            def fill_card(self, text, name):
                calls["n"] += 1
                if calls["n"] >= 2:
                    self.last_error = "LLM 调用失败：HTTP 429"
                    return None
                return healthy.fill_card(text, name)

        pipe = self._pipeline()
        pipe.gen = _FlakyGen()
        with self.assertRaises(wcg.CardGenAbort):
            pipe.run_by_chunk()
        saved = common.load_json(self.card_manifest)["cards"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(len(list(wcg.CardGenPipeline.CARD_DIR["concept"].glob("CARD-*.md"))), 1)


class TestDryRunAndTitleNoise(TestByChunk):
    """--dry-run 必须零副作用；卡名不能捡到句中碎片。"""

    def test_预演列出计划但不写文件不调LLM(self):
        class _Boom:
            last_error = "不应被调用"

            def fill_card(self, text, name):
                raise AssertionError("--dry-run 不允许调用 LLM")

        pipe = self._pipeline(dry_run=True)
        pipe.gen = _Boom()
        planned = pipe.run_by_chunk()
        self.assertTrue(planned)
        self.assertTrue(all(p["dry"] and p["path"] == "" for p in planned))
        self.assertTrue(all(p["window"] for p in planned))
        self.assertEqual(list(wcg.CardGenPipeline.CARD_DIR["concept"].glob("CARD-*.md")), [])
        self.assertEqual(common.load_json(self.card_manifest)["cards"], [])

    def test_金额碎片与句中断行不当卡名(self):
        # 拆行把「621.60 万元。该金额与原账面金额之间…」截成标题毫无信息量
        self.assertEqual(wcg._sanitize_title("621. 60 万元。该金额与原账面金额之间的差"), "")
        self.assertEqual(wcg._sanitize_title("2 × 24 年 12 月 31 日"), "")
        # 正常小节标题保留
        self.assertEqual(wcg._sanitize_title("二、预计负债的计量"), "二、预计负债的计量")


class TestFromJsonPreset(TestByChunk):
    """--from-json 代抽通道：LLM 不可用时由人工 / Agent 读原文抽要点，脚本只落卡。

    约束：代抽同样要过质量门槛（必须有要点、必须有标题），卡面必须如实标明代抽，
    不能把 Agent 手写的内容伪装成 LLM 抽取结果。
    """

    def _preset_for_all_windows(self) -> dict:
        """先空跑一遍拿到「会出哪些 (窗口, 段)」，据此造出全覆盖的代抽数据。"""
        plan = self._pipeline(dry_run=True).run_by_chunk()
        preset = {}
        for item in plan:
            segment = "head" if "上一章残段" in item["title"] else "body"
            preset[(item["window"], segment)] = {
                "window": item["window"], "segment": segment,
                "title": item["title"], "points": [f"代抽要点：{item['title']}"],
                "pitfalls": [], "board_tip": "按窗口内容顺序讲",
            }
        return preset

    def test_代抽数据落卡且全程不调LLM(self):
        class _Boom:
            last_error = "不应被调用"

            def fill_card(self, text, name):
                raise AssertionError("--from-json 通道不允许调用 LLM")

        pipe = self._pipeline()
        pipe.gen = _Boom()
        pipe.preset = self._preset_for_all_windows()
        cards = pipe.run_by_chunk()
        self.assertGreaterEqual(len(cards), 3)
        for card in cards:
            self.assertTrue(card["path"].startswith("cards/"))

    def test_代抽卡面如实标明代抽(self):
        pipe = self._pipeline()
        pipe.gen = _EchoGen()
        preset = self._preset_for_all_windows()
        pipe.preset = preset
        # 只派第一窗，避免落一堆卡
        pipe.limit = 1
        cards = pipe.run_by_chunk()
        self.assertEqual(len(cards), 1)
        body = Path(common.ROOT / cards[0]["path"]).read_text(encoding="utf-8")
        self.assertIn("代抽通道", body)
        self.assertNotIn("要点由 LLM 依据原始材料抽取", body)

    def test_代抽缺要点即中止不落空壳(self):
        plan = self._pipeline(dry_run=True).run_by_chunk()
        first = plan[0]
        pipe = self._pipeline()
        pipe.gen = _EchoGen()
        pipe.preset = {(first["window"], "body"): {
            "window": first["window"], "segment": "body", "title": "只有标题", "points": []}}
        with self.assertRaises(wcg.CardGenAbort):
            pipe.run_by_chunk()
        # head 段若先落卡属正常（本窗被裁过），但绝不允许出现空壳卡
        for p in wcg.CardGenPipeline.CARD_DIR["concept"].glob("CARD-*.md"):
            self.assertNotIn("（待补）", p.read_text(encoding="utf-8"))

    def test_未覆盖的段仍走LLM(self):
        """代抽只补指定的 (窗口, 段)：漏掉的段回落到 LLM，而不是静默跳过。"""
        pipe = self._pipeline()
        pipe.gen = _EchoGen()
        pipe.preset = {}
        cards = pipe.run_by_chunk()
        self.assertTrue(cards)
        self.assertTrue(pipe.gen.seen)


class TestLoadPreset(TestByChunk):
    """_load_preset 的外部数据校验：坏数据必须 parser.error，不能带病落卡。"""

    def _write(self, obj) -> str:
        path = Path(self._tmp.name) / "preset.json"
        path.write_text(obj if isinstance(obj, str) else __import__("json").dumps(obj, ensure_ascii=False),
                        encoding="utf-8")
        return str(path)

    def _load(self, path):
        import argparse
        return wcg._load_preset(path, argparse.ArgumentParser())

    def test_正常条目解析为窗口段键(self):
        preset = self._load(self._write([
            {"window": 70, "segment": "body", "title": "借款费用", "points": ["要点一"]},
            {"window": 70, "segment": "head", "title": "股份支付", "points": ["要点二"]},
        ]))
        self.assertEqual(sorted(preset), [(70, "body"), (70, "head")])
        self.assertEqual(preset[(70, "body")]["title"], "借款费用")

    def test_坏数据一律报错(self):
        bad_cases = [
            "不是 JSON",
            {"window": 1},
            [{"window": "第一窗", "segment": "body", "title": "t", "points": ["p"]}],
            [{"window": 1, "segment": "middle", "title": "t", "points": ["p"]}],
            [{"window": 1, "segment": "body", "points": ["p"]}],
            [{"window": 1, "segment": "body", "title": "t", "points": []}],
            [{"window": 1, "segment": "body", "title": "t", "points": ["p"], "x": 1},
             {"window": 1, "segment": "body", "title": "t", "points": ["p"]}],
        ]
        for case in bad_cases:
            with self.subTest(case=str(case)[:40]):
                with self.assertRaises(SystemExit):
                    self._load(self._write(case))

    def test_文件不存在报错(self):
        with self.assertRaises(SystemExit):
            self._load(str(Path(self._tmp.name) / "缺.json"))


if __name__ == "__main__":
    unittest.main()

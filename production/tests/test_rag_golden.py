"""RAG golden 标注集（rag-golden.json）一致性校验。

每条标注必须：card_id 在卡片清单中存在；title_kw 能在该卡标题中命中（兜底匹配有效）。
避免标注悬空或关键字失配导致评测结果失真。
"""

import unittest

import common

from tests._support import requires_private_data

GOLDEN_PATH = common.MANIFESTS / "rag-golden.json"


@requires_private_data
class TestRagGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = {
            c["card_id"]: c
            for c in common.load_json(common.CARD_MANIFEST).get("cards", [])
        }
        data = common.load_json(GOLDEN_PATH) if GOLDEN_PATH.exists() else {"items": []}
        cls.items = data.get("items", [])

    def test_golden_nonempty(self):
        self.assertGreaterEqual(len(self.items), 4, "检索标注样本不应少于内置最小集")

    def test_card_ids_resolve(self):
        missing = [it["card_id"] for it in self.items if it.get("card_id") not in self.cards]
        self.assertEqual(missing, [], f"标注 card_id 悬空：{missing}")

    def test_acceptable_cards_resolve(self):
        # 跨科同主题的「可接受集」同样不能悬空，否则召回会被静默判错
        missing = [
            (it.get("query"), cid)
            for it in self.items
            for cid in (it.get("card_ids") or [])
            if cid not in self.cards
        ]
        self.assertEqual(missing, [], f"可接受集 card_id 悬空：{missing}")

    def test_可接受集命中任意一张即算召回成功(self):
        import rag_eval

        item = {"query": "公司治理结构", "card_id": "CARD-TOP-0098",
                "card_ids": ["CARD-CON-9266"], "title_kw": "公司法律"}
        self.assertTrue(rag_eval._hit(item, {"card_id": "CARD-TOP-0098"}))
        self.assertTrue(rag_eval._hit(item, {"card_id": "CARD-CON-9266"}))
        self.assertFalse(rag_eval._hit(item, {"card_id": "CARD-CON-0001"}))

    def test_题卡不能靠标题关键字冒充命中(self):
        import rag_eval

        item = {"query": "公司治理结构", "card_id": "CARD-TOP-0098", "title_kw": "公司治理"}
        self.assertFalse(rag_eval._hit(item, {"card_id": "CARD-QES-0044",
                                              "card_type": "question",
                                              "title": "公司治理 题集"}))

    def test_title_keyword_matches(self):
        bad = []
        for it in self.items:
            kw = it.get("title_kw", "")
            card = self.cards.get(it.get("card_id", ""))
            if kw and card and kw not in card["title"]:
                bad.append((it["card_id"], kw))
        self.assertEqual(bad, [], f"兜底关键字不在标题中：{bad}")

    def test_query_present(self):
        no_query = [it["card_id"] for it in self.items if not it.get("query", "").strip()]
        self.assertEqual(no_query, [], f"标注缺少 query：{no_query}")


if __name__ == "__main__":
    unittest.main()

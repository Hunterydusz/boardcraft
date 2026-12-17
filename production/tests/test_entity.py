"""entity_extract.py 参数实体抽取规则与保守边界校验。

临时目录隔离：不触碰真实 cards/raw/manifests。覆盖：
- 分档比例税率可登记；定额减半、‰ 千分比、累进区间税率不自动纳入；
- 取值未在来源原文命中 → unverified，不登记；
- 非 stable 贡献卡把实体降为 needs_review。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import common
import entity_extract as ee


class TestEntityExtract(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.cards_dir = tmp / "cards" / "topics"
        self.raw_dir = tmp / "raw" / "textbooks"
        self.wiki_ent = tmp / "wiki" / "entities"
        self.cards_dir.mkdir(parents=True)
        self.raw_dir.mkdir(parents=True)
        self.manifests = tmp / "manifests"
        self.manifests.mkdir()

        self.card_manifest = self.manifests / "card-manifest.json"
        self.source_manifest = self.manifests / "source-manifest.json"
        self.entity_manifest = self.manifests / "entity-manifest.json"

        self._patches = [
            mock.patch.object(common, "ROOT", tmp),
            mock.patch.object(common, "CARD_MANIFEST", self.card_manifest),
            mock.patch.object(common, "SOURCE_MANIFEST", self.source_manifest),
            mock.patch.object(common, "ENTITY_MANIFEST", self.entity_manifest),
            mock.patch.object(common, "ENTITIES_DIR", self.wiki_ent),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _write_card(self, cid: str, title: str, status: str, body: str, sid: str) -> dict:
        rel = f"cards/topics/{cid}.md"
        (common.ROOT / rel).write_text(
            "---\n"
            f"card_id: {cid}\n"
            f"type: topic\ntitle: {title}\nstatus: {status}\nsource_id: {sid}\n"
            "---\n\n" + body,
            encoding="utf-8",
        )
        return {"card_id": cid, "title": title, "type": "topic",
                "status": status, "path": rel, "source_id": sid}

    def _write_source(self, sid: str, text: str) -> dict:
        rel = f"raw/textbooks/{sid}.txt"
        (common.ROOT / rel).write_text(text, encoding="utf-8")
        return {"source_id": sid, "raw_path": rel, "status": "active"}

    def _build(self, cards: list[dict], sources: list[dict]):
        common.save_json(self.card_manifest, {"cards": cards})
        common.save_json(self.source_manifest, {"sources": sources})
        common.save_json(self.entity_manifest, {"entities": []})
        return ee.EntityExtractPipeline()

    def test_city_leaf_rates_registered(self):
        body = (
            "- 城建税税率：地区差别比例税率，市区7%、县城建制镇5%、其他地区1%\n"
            "- 烟叶税比例税率20%，应纳税额等于收购金额乘20%\n"
        )
        card = self._write_card("CARD-T-1", "城建税与烟叶税核心考点", "stable", body, "SRC-T-1")
        src = self._write_source("SRC-T-1", "市区 7% 县城建制镇 5% 其他地区 1% 比例税率 20%")
        pipe = self._build([card], [src])
        ents = pipe.build()
        ent = next(e for e in ents if e.slug == "city-leaf")
        values = {p.value for p in ent.params}
        self.assertEqual(values, {"7%", "5%", "1%", "20%"})
        self.assertEqual(ent.status, "stable")
        self.assertEqual(pipe.unverified, [])

    def test_purchase_tax_excludes_quota_and_permille(self):
        body = (
            "- 车辆购置税统一比例税率10%\n"
            "- 车船税挂车按货车税额50%，非机动驳船按机动船舶50%，幅度定额按年缴纳\n"
            "- 印花税借款合同按0.05‰；证券交易按1‰由出让方缴纳\n"
        )
        card = self._write_card("CARD-T-2", "车辆购置税法、车船税法和印花税法", "stable", body, "SRC-T-2")
        src = self._write_source("SRC-T-2", "比例税率 10% 税额 50% 0.05‰ 1‰")
        pipe = self._build([card], [src])
        ents = pipe.build()
        ent = next(e for e in ents if e.slug == "purchase")
        values = {p.value for p in ent.params}
        self.assertEqual(values, {"10%"})  # 定额 50% 与 ‰ 千分比均不纳入
        self.assertFalse(any("‰" in v for v in values))

    def test_progressive_tax_not_auto_registered(self):
        # 个税七级累进、土增超率累进属区间税率，规则未配，不产生实体
        body = "- 个人所得税税率：综合所得适用3%至45%七级超额累进税率\n"
        card = self._write_card("CARD-T-3", "个人所得税法", "stable", body, "SRC-T-3")
        src = self._write_source("SRC-T-3", "3% 45% 七级累进")
        pipe = self._build([card], [src])
        ents = pipe.build()
        self.assertEqual(ents, [])

    def test_unverified_value_not_registered(self):
        body = (
            "- 城建税税率：市区7%、其他地区1%\n"
            "- 烟叶税比例税率20%\n"
        )
        card = self._write_card("CARD-T-4", "城建税与烟叶税核心考点", "stable", body, "SRC-T-4")
        # 来源原文未命中 20% → 该值 unverified，不登记
        src = self._write_source("SRC-T-4", "市区 7% 其他地区 1%")
        pipe = self._build([card], [src])
        ents = pipe.build()
        ent = next(e for e in ents if e.slug == "city-leaf")
        values = {p.value for p in ent.params}
        self.assertIn("7%", values)
        self.assertNotIn("20%", values)
        self.assertTrue(any("20%" in u for u in pipe.unverified))

    def test_nonstable_card_marks_entity_needs_review(self):
        body = "- 城建税税率：市区7%\n"
        card = self._write_card("CARD-T-5", "城建税与烟叶税核心考点", "draft", body, "SRC-T-5")
        src = self._write_source("SRC-T-5", "7%")
        pipe = self._build([card], [src])
        ents = pipe.build()
        ent = next(e for e in ents if e.slug == "city-leaf")
        self.assertEqual(ent.status, "needs_review")


    def test_重跑不改created且内容未变不改updated(self):
        """幂等：重跑抽取不得把 created / updated 刷成今天（否则每次跑都脏 diff）。"""
        body = "- 城建税税率：市区7%\n"
        card = self._write_card("CARD-T-6", "城建税与烟叶税核心考点", "stable", body, "SRC-T-6")
        src = self._write_source("SRC-T-6", "7%")
        pipe = self._build([card], [src])
        pipe.write(pipe.build())

        stored = json.loads(self.entity_manifest.read_text(encoding="utf-8"))
        ent_json = next(e for e in stored["entities"] if e["topic"] == "city-leaf")
        ent_json["created"] = "2026-12-12"
        ent_json["updated"] = "2026-12-12"
        self.entity_manifest.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

        pipe2 = ee.EntityExtractPipeline()
        ents = pipe2.build()
        ent = next(e for e in ents if e.slug == "city-leaf")
        self.assertEqual("2026-12-12", ent.created)
        self.assertEqual("2026-12-12", ent.updated)  # 参数没变，updated 不推今天

    def test_参数变化才推updated(self):
        body = "- 城建税税率：市区7%\n"
        card = self._write_card("CARD-T-7", "城建税与烟叶税核心考点", "stable", body, "SRC-T-7")
        src = self._write_source("SRC-T-7", "7% 5%")
        pipe = self._build([card], [src])
        pipe.write(pipe.build())

        stored = json.loads(self.entity_manifest.read_text(encoding="utf-8"))
        ent_json = next(e for e in stored["entities"] if e["topic"] == "city-leaf")
        ent_json["created"] = "2026-12-12"
        ent_json["updated"] = "2026-12-12"
        self.entity_manifest.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

        # 来源补上 5% 口径，卡片同步新增一条 → 参数集合变化
        self._write_source("SRC-T-7", "7% 5%")
        self._write_card("CARD-T-7", "城建税与烟叶税核心考点", "stable",
                         "- 城建税税率：市区7%\n- 城建税税率：县城5%\n", "SRC-T-7")
        pipe2 = ee.EntityExtractPipeline()
        ent = next(e for e in pipe2.build() if e.slug == "city-leaf")
        self.assertEqual("2026-12-12", ent.created)
        self.assertNotEqual("2026-12-12", ent.updated)


if __name__ == "__main__":
    unittest.main()

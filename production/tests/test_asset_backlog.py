"""素材台账与待补清单（asset-backlog.json）一致性校验。"""

import unittest

import common

from tests._support import requires_private_data


@requires_private_data
class TestAssetBacklog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backlog = common.load_json(common.ROOT / "manifests" / "asset-backlog.json")
        cls.cards = {c["card_id"] for c in common.load_json(common.CARD_MANIFEST)["cards"]}
        cls.sources = {s["source_id"] for s in common.load_json(common.SOURCE_MANIFEST)["sources"]}

    def test_assets_registered_and_exist(self):
        for asset in self.backlog["assets"]:
            self.assertIn(asset["asset_id"], self.sources, f"素材 {asset['asset_id']} 未在来源清单登记")
            self.assertTrue(
                (common.ROOT / asset["path"]).exists(), f"素材文件不存在：{asset['path']}"
            )
            for cid in asset.get("bound_cards", []):
                self.assertIn(cid, self.cards, f"素材挂载卡片悬空：{cid}")

    def test_backlog_enums_and_card_refs(self):
        statuses = {"own-generation", "pending-authorized"}
        types = {"framework", "photo"}
        for item in self.backlog["backlog"]:
            self.assertIn(item["card_id"], self.cards, f"待补候选卡片悬空：{item['card_id']}")
            self.assertIn(item["source_status"], statuses)
            self.assertIn(item["image_type"], types)

    def test_pending_authorized_only_photo(self):
        # 待授权候选只允许外部实物/场景图；可自绘框架不应挂在待授权名下
        for item in self.backlog["backlog"]:
            if item["source_status"] == "pending-authorized":
                self.assertEqual(item["image_type"], "photo", item["card_id"])


if __name__ == "__main__":
    unittest.main()

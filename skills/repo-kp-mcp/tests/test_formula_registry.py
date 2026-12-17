"""公式注册表骨架自检（T802 前置，为 T804 铺路）。

校验的不是"公式算得对不对"，而是注册表与考点本体**没有脱钩**：

1. `formula_id` 合法且全局唯一（否则 KP-02c 的判断会被重复 id 掩盖）；
2. 每条至少挂一个 `kp_ids`，且这些考点在 `data/kpo/acc` 里真实存在
   （防止 T802 录完考点改名、注册表留下悬空引用）；
3. `citation` / `expr` / `status` 必填——无出处的公式按 BC-KML-001 §6.2 纪律不得入册；
4. `kp_mcp.store.load_formula_ids()` 真能读到全部 id，即文件结构和消费方一致。

数据在私有侧的数据根（`formulas/registry.json`，随 `data/` 一起不外发）；
公开集不含该数据根，缺文件时跳过（与 production/tests/_support.py 同一判据）。
"""

import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kp_mcp import paths  # noqa: E402
from kp_mcp.store import load_formula_ids  # noqa: E402

FORMULA_ID_RE = re.compile(r"^[a-z]{2,3}-[a-z0-9]+(-[a-z0-9]+)*$")
ALLOWED_STATUS = {"stub", "active"}


def _registry_path():
    try:
        return paths.formulas_registry()
    except paths.DataRootError:
        return None


class TestFormulaRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = _registry_path()
        if p is None or not p.is_file():
            raise unittest.SkipTest("数据根下 formulas/registry.json 不存在（公开集不含数据根）")
        cls.path = p
        cls.data = json.loads(p.read_text(encoding="utf-8"))
        cls.items = cls.data["formulas"]
        cls.kp_ids = cls._existing_kp_ids()

    @classmethod
    def _existing_kp_ids(cls):
        d = cls.path.parents[1] / "kpo" / "acc"
        ids = set()
        if d.is_dir():
            for f in sorted(d.glob("kp-*.json")):
                node = json.loads(f.read_text(encoding="utf-8"))
                if node.get("kp_id"):
                    ids.add(node["kp_id"])
        return ids

    def test_头部结构(self):
        self.assertEqual(self.data.get("schema_version"), "1.0.0")
        self.assertEqual(self.data.get("subject"), "acc")
        self.assertTrue(self.items, "formulas 不得为空")

    def test_id_格式与唯一性(self):
        ids = [it["formula_id"] for it in self.items]
        bad = [i for i in ids if not FORMULA_ID_RE.match(i)]
        self.assertEqual(bad, [], f"formula_id 格式非法：{bad}")
        dup = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(dup, [], f"formula_id 重复：{dup}")

    def test_每条必有出处与表达式(self):
        for it in self.items:
            with self.subTest(formula_id=it["formula_id"]):
                self.assertTrue(it.get("citation", "").strip(), "citation 不得为空")
                self.assertTrue(it.get("expr", "").strip(), "expr 不得为空")
                self.assertIn(it.get("status"), ALLOWED_STATUS)
                self.assertTrue(it.get("kp_ids"), "kp_ids 不得为空")

    def test_kp_ids_全部指向真实考点(self):
        if not self.kp_ids:
            self.skipTest("data/kpo/acc 为空，无法校验映射")
        for it in self.items:
            for kp in it["kp_ids"]:
                with self.subTest(formula_id=it["formula_id"], kp_id=kp):
                    self.assertIn(kp, self.kp_ids, "注册表引用了不存在的考点")

    def test_消费方能读到全部id(self):
        """文件结构与 load_formula_ids() 必须对得上，否则 KP-02c 会误报。"""
        expected = {it["formula_id"] for it in self.items}
        self.assertEqual(load_formula_ids(), expected)

    def test_声明calculation的考点必须有公式(self):
        """T802 录入计算型考点后，这条会立刻变成护栏。"""
        if not self.kp_ids:
            self.skipTest("data/kpo/acc 为空")
        declared = set()
        for kp in self.kp_ids:
            node = json.loads((self.path.parents[1] / "kpo" / "acc" / f"{kp}.json")
                              .read_text(encoding="utf-8"))
            if "calculation" in node.get("types", []):
                declared.add(kp)
        covered = {kp for it in self.items for kp in it["kp_ids"]}
        missing = sorted(declared - covered)
        self.assertEqual(missing, [], f"这些考点声明了 calculation 却没有公式：{missing}")


if __name__ == "__main__":
    unittest.main()

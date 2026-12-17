"""生成 gate 用的负例 fixture（每次重建，避免手工维护过期副本）。

两个 fixture：
  missing/  —— 有本体、无题集：期望 E_EVAL_MISSING
  leak/     —— 题集被训练清单引用：期望 E_DATA_LEAK

fixture 里的题集是「最小合法 8 题」，不复制真实题集：
真实题集会随校对演化，复制过来会让 gate 随内容漂移而莫名变红。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

FIX = Path(__file__).resolve().parent / "fixtures"


def _item(i: int, typ: str = "single_choice") -> dict:
    return {
        "item_id": f"gs-acc-19-02-{i:03d}",
        "type": typ,
        "stem": f"fixture 第 {i} 题：题干占位，长度满足校验下限。",
        "answer": "参考答案",
        "rubric": ["评分点一"],
        "difficulty": 2,
        "source": "自建",
        "kp_ids": ["kp-acc-19-02"],
    }


def _gs() -> dict:
    items = [
        _item(1, "calculation"), _item(2, "calculation"),
        *[_item(i) for i in range(3, 9)],
    ]
    items[0]["expects"] = {"calc": {"formula_id": "acc-deferred-tax", "value": 50000}}
    items[1]["expects"] = {"calc": {"formula_id": "acc-deferred-tax", "value": 100000}}
    return {
        "schema_version": "1.0.0",
        "gs_id": "gs-acc-19-02-v1",
        "kp_id": "kp-acc-19-02",
        "subject": "acc",
        "items": items,
    }


def main() -> int:
    # —— missing：只有 kpo，没有 goldenset
    missing = FIX / "missing"
    if missing.exists():
        shutil.rmtree(missing)
    (missing / "kpo" / "acc").mkdir(parents=True)
    (missing / "formulas").mkdir()
    (missing / "kpo" / "acc" / "kp-acc-19-02.json").write_text(
        json.dumps({"kp_id": "kp-acc-19-02", "formulas": ["acc-deferred-tax"]}), encoding="utf-8")
    (missing / "formulas" / "registry.json").write_text(
        json.dumps({"formulas": [{"formula_id": "acc-deferred-tax"}]}), encoding="utf-8")

    # —— leak：题集被训练清单同路径引用
    leak = FIX / "leak"
    if leak.exists():
        shutil.rmtree(leak)
    (leak / "goldenset").mkdir(parents=True)
    (leak / "train").mkdir()
    (leak / "goldenset" / "gs-acc-19-02-v1.json").write_text(
        json.dumps(_gs(), ensure_ascii=False, indent=2), encoding="utf-8")
    (leak / "train" / "manifest.json").write_text(
        json.dumps({"files": [{"uri": "../goldenset/gs-acc-19-02-v1.json"}]}),
        encoding="utf-8")

    print(f"[fixtures] 已生成 {missing.name}/ 与 {leak.name}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

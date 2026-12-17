"""重建 fixture 数据根（可重复生成，不手写 JSON 到磁盘后再也不管）。

三个 fixture：
- `replay/`：一条 active 公式带 1.0.0 历史版本（当前 2.0.0 改了除数），测版本重放
- `stub/`  ：一条 status=stub 的公式，测「stub 不得进入 calc_solve」
- `board-ok.json`：一份合格板书，供 calc_verify 正例走文件路径

fixtures 是「反例数据根」，与真实 data/ 完全隔离，改这里不影响真实库。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"

_ROUNDING = {"mode": "half_up", "scale": 2}


def _registry(formulas) -> dict:
    return {
        "schema_version": "1.0.0",
        "subject": "acc",
        "subject_name": "会计",
        "updated": "2026-12-17",
        "status": "active",
        "note": "fixture 数据根，仅用于测试",
        "formulas": formulas,
    }


def _dep_straight(version: str, expr: str, status: str = "active", history=None) -> dict:
    return {
        "formula_id": "acc-dep-straight-line",
        "kp_ids": ["kp-acc-03-02"],
        "title": "年限平均法折旧",
        "expr": expr,
        "inputs": {
            "cost": {"type": "number", "unit": "CNY"},
            "residual_value": {"type": "number", "unit": "CNY"},
            "useful_life": {"type": "number", "unit": "year", "range": [0.0001, 100]},
        },
        "rounding": _ROUNDING,
        "citation": "企业会计准则第 4 号——固定资产",
        "version": version,
        "history": history or [],
        "status": status,
    }


def main() -> int:
    for name in ("replay", "stub"):
        d = FIX / name
        if d.exists():
            shutil.rmtree(d)
        (d / "formulas").mkdir(parents=True)

    # replay：当前 2.0.0 故意把除数写成 4，历史 1.0.0 是正确口径 /5
    replay = _registry(
        [
            _dep_straight(
                "2.0.0",
                "(cost - residual_value) / 4",
                history=[
                    {
                        "version": "1.0.0",
                        "expr": "(cost - residual_value) / useful_life",
                        "inputs": {
                            "cost": {"type": "number", "unit": "CNY"},
                            "residual_value": {"type": "number", "unit": "CNY"},
                            "useful_life": {
                                "type": "number",
                                "unit": "year",
                                "range": [0.0001, 100],
                            },
                        },
                        "rounding": _ROUNDING,
                        "citation": "企业会计准则第 4 号——固定资产（旧口径）",
                        "status": "active",
                    }
                ],
            )
        ]
    )
    (FIX / "replay" / "formulas" / "registry.json").write_text(
        json.dumps(replay, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # stub：同样一条公式，但状态未过复核
    stub = _registry([_dep_straight("1.0.0", "(cost - residual_value) / useful_life",
                                   status="stub")])
    (FIX / "stub" / "formulas" / "registry.json").write_text(
        json.dumps(stub, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # board-ok：一份能让 calc_verify 放行的板书
    board = {
        "schema_version": "1.0.0",
        "board_id": "board-fixture-dep",
        "kp_ids": ["kp-acc-03-02"],
        "blocks": [
            {
                "id": "b-dep",
                "type": "formula",
                "latex": "年折旧额=\\frac{1000000-40000}{5}=192000",
                "value": 192000,
                "calc": {
                    "formula_id": "acc-dep-straight-line",
                    "inputs": {
                        "cost": 1000000,
                        "residual_value": 40000,
                        "useful_life": 5,
                    },
                },
            }
        ],
    }
    (FIX / "board-ok.json").write_text(
        json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"[fixtures] 已生成 replay/ stub/ board-ok.json → {FIX}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

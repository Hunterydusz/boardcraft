"""把 ``manifests/samples/`` 里的样本清单播种到 ``manifests/`` 根部。

为什么需要这一步：远端仓只带**工程 + 样本语料**，生产清单（`source-manifest.json`、
`card-manifest.json` 等）不入库。clone 下来后清单缺失，Lint 会因为
「source_id 未在来源清单登记」全部报错，评测 / 体检类工具也无从取卡。

本脚本在目标清单**缺失时**把样本清单复制过去；已经存在则一律不覆盖，
所以本地生产机（清单齐全）永远是 no-op。

用法：
    python scripts/seed_samples.py            # 缺什么补什么
    python scripts/seed_samples.py --check    # 只报告，不写盘
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent
MANIFESTS = ROOT / "manifests"
SAMPLES = MANIFESTS / "samples"

# 需要播种的清单：样本文件名与生产文件名一致
SEEDABLE: List[str] = [
    "source-manifest.json",
    "card-manifest.json",
    "entity-manifest.json",
    "asset-backlog.json",
    "rag-golden.json",
]


def ensure_manifests(quiet: bool = True) -> List[str]:
    """缺失的生产清单用样本清单补齐；返回本次补了哪些文件名。"""
    seeded: List[str] = []
    for name in SEEDABLE:
        target = MANIFESTS / name
        source = SAMPLES / name
        if target.exists() or not source.exists():
            continue
        MANIFESTS.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        seeded.append(name)
    if seeded and not quiet:
        print(f"[seed] 已用样本清单初始化：{', '.join(seeded)}")
        print("[seed] 这些文件是本地产物，不入库；生产语义请用 ingest 重建。")
    return seeded


def main() -> None:
    parser = argparse.ArgumentParser(description="播种样本清单（仅在缺失时）")
    parser.add_argument("--check", action="store_true", help="只报告缺失项，不写盘")
    args = parser.parse_args()

    missing = [n for n in SEEDABLE if not (MANIFESTS / n).exists() and (SAMPLES / n).exists()]
    if not missing:
        print("清单齐全，无需播种")
        return
    if args.check:
        print(f"缺失清单：{', '.join(missing)}（加 --check 未写盘）")
        return
    seeded = ensure_manifests(quiet=False)
    print(f"播种完成：{len(seeded)} 个文件")
    sys.exit(0)


if __name__ == "__main__":
    main()
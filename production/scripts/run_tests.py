"""测试入口：自动把 ``scripts/`` 加入路径并运行 ``tests/`` 全部用例。

用法：
    python scripts/run_tests.py            # 全套单元测试 + E2E 冒烟
    python scripts/run_tests.py -v          # 详细输出

退出码：全部通过 0；有失败 / 错误 1（可接 CI 门禁）。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

if __name__ == "__main__":
    # clone 态没有生产清单，先播种样本清单，否则读清单的用例会 KeyError。
    from seed_samples import ensure_manifests

    ensure_manifests(quiet=False)

    verbosity = 2 if "-v" in sys.argv else 1
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)

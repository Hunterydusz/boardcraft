"""测试辅助：私有数据可用性探测。

公开仓（`Hunterydusz/boardcraft`）只包含 `.publicignore` 判为 PUBLIC 的子集，
不含 `manifests/`、`raw/`、`cards/` 这些业务素材目录——这是发布边界，不是缺陷。
依赖真实素材的用例在公开仓里应**跳过**（而不是失败），否则 public-ci 会长期红着，
把真正的代码回归淹掉。

主仓 `E:\\Workshop\\BoardCraft.Agent` 含这些目录，装饰器不生效，覆盖率不受影响。
"""

import unittest
from pathlib import Path

PRODUCTION_ROOT = Path(__file__).resolve().parents[1]

#: 私有素材目录之一的存在即视为"完整仓"。manifests/ 是 board_video、asset_backlog、
#: e2e、calibrate 的共同前提；raw/ 是 visual_check 的素材根；cards/ 是板书源。
HAS_PRIVATE_DATA = (PRODUCTION_ROOT / "manifests").is_dir()

requires_private_data = unittest.skipUnless(
    HAS_PRIVATE_DATA,
    "需要私有数据（manifests/ 等），公开仓按 .publicignore 不发布该目录",
)

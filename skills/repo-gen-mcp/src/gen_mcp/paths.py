"""路径解析：只认环境变量与仓内固定位置，不猜。

为什么单独一层：`config/adapters/manifest.json` 会被 MCP 进程、CLI、测试三处读；
各自拼路径必然漂移，且门禁与运行期读到的可能不是同一份。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

# src/gen_mcp/paths.py → parents[0]=gen_mcp [1]=src [2]=repo-gen-mcp [3]=skills [4]=仓库根
PKG_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = REPO_ROOT / "config"

MANIFEST_ENV = "BOARDCRAFT_ADAPTER_MANIFEST"
DEFAULT_MANIFEST = CONFIG_DIR / "adapters" / "manifest.json"


def manifest_path() -> Path:
    """适配器清单位置。测试用环境变量指向临时副本，不碰真清单。"""
    override = os.environ.get(MANIFEST_ENV)
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_MANIFEST


def find_manifest(start: Optional[Path] = None) -> Optional[Path]:
    """从某处往上找 `config/adapters/manifest.json`。

    允许"在子目录里跑命令"这种常见情况，但**只向上找 3 层**：
    找不到就是没配，宁可报 E_ADAPTER_MISSING 也不去猜别的仓库。
    """
    if os.environ.get(MANIFEST_ENV):
        p = manifest_path()
        return p if p.is_file() else None
    cur = (start or Path.cwd()).resolve()
    for _ in range(3):
        cand = cur / "config" / "adapters" / "manifest.json"
        if cand.is_file():
            return cand
        if cur.parent == cur:
            break
        cur = cur.parent
    return DEFAULT_MANIFEST if DEFAULT_MANIFEST.is_file() else None

"""数据根解析。与 repo-kp-mcp / repo-eval-mcp 的 paths 同构（BC-DEC-KML-003）。

三级优先：
1. 环境变量 BOARDCRAFT_DATA_ROOT
2. 仓库同级默认 <仓根>/data
3. 都不成立 → E_KPO_ROOT_NOT_FOUND
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "BOARDCRAFT_DATA_ROOT"

# .../skills/repo-calc-mcp/src/calc_mcp/paths.py → parents[4] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]


class DataRootError(Exception):
    """数据根解析失败。错误码与另两个 MCP 包保持一致，调用方不用多记一个码。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.code = "E_KPO_ROOT_NOT_FOUND"
        self.message = message


def data_root() -> Path:
    raw = os.environ.get(ENV_VAR, "").strip()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_dir():
            raise DataRootError(f"{ENV_VAR} 指向的目录不存在：{p}")
        return p

    default = REPO_ROOT / "data"
    if default.is_dir():
        return default

    raise DataRootError(
        f"找不到数据根：{ENV_VAR} 未设置，且默认路径不存在（{default}）"
    )

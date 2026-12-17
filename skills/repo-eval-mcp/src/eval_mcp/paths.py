"""数据根解析（与 repo-kp-mcp.paths 同构，遵循 BC-DEC-KML-003）。

三级优先，取第一个成立的：
1. 环境变量 BOARDCRAFT_DATA_ROOT
2. 仓库同级默认：<本仓根>/data
3. 都不成立 → E_KPO_ROOT_NOT_FOUND

golden set 住在 <data_root>/goldenset，训练集住在 <data_root>/train（若存在）。
两者必须物理分目录，禁止同文件双用（BC-KML-001 §9.1）。
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "BOARDCRAFT_DATA_ROOT"

# .../skills/repo-eval-mcp/src/eval_mcp/paths.py → parents[4] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]


class DataRootError(Exception):
    """数据根解析失败。错误码对齐 kp_mcp，避免调用方多记一个码。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.code = "E_KPO_ROOT_NOT_FOUND"
        self.message = message


def data_root() -> Path:
    """解析数据根；失败抛 DataRootError。"""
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


def goldenset_dir() -> Path:
    """题集目录：<data_root>/goldenset。不存在时不报错（由调用方给出 E_EVAL_MISSING）。"""
    return data_root() / "goldenset"


def kpo_dir() -> Path:
    """考点本体目录：<data_root>/kpo。用于判断某考点是否有公式（决定 calc 题下限）。"""
    return data_root() / "kpo"


def train_dir() -> Path:
    """训练集目录：<data_root>/train。用于互斥校验，通常不存在。"""
    return data_root() / "train"

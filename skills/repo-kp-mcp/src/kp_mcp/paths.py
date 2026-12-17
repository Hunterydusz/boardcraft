"""数据根解析（BC-DEC-KML-003）。

三级优先，取第一个成立的：
1. 环境变量 BOARDCRAFT_DATA_ROOT
2. 仓库同级默认：<本仓根>/data
3. 都不成立 → E_KPO_ROOT_NOT_FOUND

禁止绝对路径硬编码、禁止仓内 vendor 副本、禁止网络代理。
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "BOARDCRAFT_DATA_ROOT"

# .../skills/repo-kp-mcp/src/kp_mcp/paths.py → parents[4] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]


class DataRootError(Exception):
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


def subject_dir(subject: str) -> Path:
    """某科目的本体目录：<data_root>/kpo/<subject>。"""
    p = data_root() / "kpo" / subject
    if not p.is_dir():
        raise DataRootError(f"科目目录不存在：{p}")
    return p


def formulas_registry() -> Path:
    """公式注册表路径（T804 之前可能不存在，调用方按"空注册表"处理）。"""
    return data_root() / "formulas" / "registry.json"

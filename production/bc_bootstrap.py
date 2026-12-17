"""``bc`` 控制台入口的引导层（``pip install -e .`` 后由 console_scripts 调用）。

职责只有两件，**不含任何业务逻辑**：

1. 找到当前工作区里的 ``scripts/`` 目录（工作区 = 同时有 ``cards/`` 与 ``scripts/boardcraft.py``
   的目录），把它插到 ``sys.path`` 最前面 —— 业务模块之间是同目录平铺 import
   （``import deps`` / ``import common``），没有包结构，必须这么做。
2. 转交给 ``bc_entry.main()``，由它切 UTF-8 控制台再调 ``boardcraft.main()``。

找不到工作区时**直接报错退出（码 2）**，不猜、不回退到 site-packages ——
``bc`` 是「在工作区里跑」的 CLI（与 git 同理），不在工作区里跑没有任何意义。
也支持用 ``BOARDCRAFT_ROOT`` 显式指定工作区（CI / 调试时用）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional


def _looks_like_workspace(path: Path) -> bool:
    """判定目录是否为一个 BoardCraft 工作区（而不是随便一个文件夹）。"""
    return (
        (path / "cards").is_dir()
        and (path / "scripts" / "boardcraft.py").is_file()
    )


def find_workspace_root() -> Optional[Path]:
    """按优先级定位工作区根：``BOARDCRAFT_ROOT`` > 当前目录向上逐级查找。"""
    env_root = os.environ.get("BOARDCRAFT_ROOT")
    if env_root:
        cand = Path(env_root).expanduser()
        if _looks_like_workspace(cand):
            return cand.resolve()
        return None
    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        if _looks_like_workspace(cand):
            return cand
    return None


def main() -> None:
    root = find_workspace_root()
    if root is None:
        sys.stderr.write(
            "bc: 当前目录不是 BoardCraft 工作区（需要同时存在 cards/ 与 scripts/boardcraft.py）。\n"
            "    请在仓库根目录下运行，或设置环境变量 BOARDCRAFT_ROOT 指向工作区。\n"
        )
        raise SystemExit(2)

    scripts_dir = str(root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    import bc_entry  # noqa: E402  —— 必须在 sys.path 就绪后导入

    bc_entry.main()


if __name__ == "__main__":
    main()
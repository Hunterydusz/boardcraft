"""``bc.exe`` 的打包入口（PyInstaller）。

为什么需要这一层，而不是直接打包 ``boardcraft.py``：

1. **控制台编码**：Windows 默认代码页 936，中文输出会变成乱码。
   这里在导入业务模块前把控制台切到 UTF-8（65001），并让 stdio 用 UTF-8 写出。
2. **参数原样透传**：``boardcraft.main()`` 自己的 ``argparse`` 会重置 ``sys.argv``，
   这里不加任何包装参数，避免和子命令解析打架。

渲染 / 配音相关重依赖（manim / edge_tts / pydub）不参与打包，
``bc deps`` 会如实报告缺失，需要出片时请用源码环境跑。
"""

from __future__ import annotations

import ctypes
import sys


def _force_utf8_console() -> None:
    """把 Windows 控制台输入输出代码页切到 UTF-8，避免中文乱码。"""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetConsoleOutputCP(65001)
        kernel32.SetConsoleCP(65001)
    except Exception:  # 无控制台（如被重定向到管道）时忽略
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def main() -> None:
    _force_utf8_console()
    import boardcraft

    boardcraft.main()


if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""ruff 静态检查：只开 E9（语法错误）与 F（未定义名 / 未用导入）。

为什么单独成段：公开仓 `public-ci` 的第一道门就是
`python -m ruff check production scripts skills --select E9,F`，而本地
`check_all.py` 的 lint 段是 wiki 索引检查、不含 ruff。两边口径不一致的结果是
2026-12-17 那次「本地全绿、公开 CI 红」——`test_formula_registry.py` 里一个
未用的 `import os` 在主仓没人管，到了公开仓立刻 F401。

约定：ruff 未安装时打印 SKIP 并返回 0。缺工具不等于代码没问题，但不该因为
某台机器没装 ruff 就把整道门禁卡死；装了就必须过。CI 环境装了 ruff，所以那边
这一道是真跑。
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGETS = ["production", "scripts", "skills"]
SELECT = "E9,F"


def main() -> int:
    probe = subprocess.run([sys.executable, "-m", "ruff", "--version"],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        print(f"[SKIP] ruff 未安装（pip install ruff）；跳过 {SELECT} 静态检查")
        return 0
    print(f"[INFO] {probe.stdout.strip()}  目标：{' '.join(TARGETS)}  规则：{SELECT}")
    proc = subprocess.run([sys.executable, "-m", "ruff", "check", *TARGETS,
                           "--select", SELECT], cwd=str(REPO_ROOT))
    if proc.returncode != 0:
        print("[FAIL] ruff 检查未通过，按提示修掉后重跑")
        return proc.returncode
    print("[OK] ruff 无告警")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

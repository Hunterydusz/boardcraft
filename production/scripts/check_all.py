"""合入前门禁总入口：一次跑完 Lint / 测试 / 技能 / Bot / 检索基线 / 许可。

对应 AGENTS.md §9.2 第 4 条。任一门禁非 0 即整体失败（exit 1），便于本地与 CI 统一调用。

用法：
    python scripts/check_all.py
    python scripts/check_all.py --skip skill,bot      # 只跑 Lint / 测试 / 检索基线 / 许可
    python scripts/check_all.py --only lint,rag       # 只跑指定门禁
    python scripts/check_all.py --only license        # 只跑许可合规（发版前加 --strict 口径）
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple

# Windows 控制台代码页默认不一定是 UTF-8（GitHub windows-latest 是 cp1252），
# 子门禁里 print 中文会抛 UnicodeEncodeError 让整条门禁误判失败。
# 这里统一把标准输出/错误改成 UTF-8，与英文/中文 Windows 都无关。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent

# (名称, 命令参数, 通过网络?)
GATES: List[Tuple[str, List[str], bool]] = [
    # 与公开仓 public-ci 的第一道同口径；ruff 缺席时 SKIP，不静默通过也不卡死
    ("ruff", ["scripts/ruff_guard.py"], False),
    ("lint", ["scripts/wiki_index_sync.py", "--lint"], False),
    ("tests", ["scripts/run_tests.py"], False),
    ("skill", ["scripts/skill_check.py", "--run-eval"], False),
    ("bot", ["scripts/bot_check.py"], False),
    ("rag", ["scripts/rag_eval.py", "--strict"], False),
    # 许可是「事实门禁」而不是「质量门禁」：黑名单依赖一旦合入就洗不掉，
    # 因此放在最后一道，前置五项不过时不必白跑。
    ("license", ["scripts/license-check.ps1"], False),
]


def _resolve_cmd(cmd: List[str]) -> List[str]:
    """把门禁参数翻译成真实 argv。

    .py 门禁用当前解释器跑；.ps1 门禁必须走 PowerShell 7+（pwsh），
    找不到就明确失败 —— 跳过不等于通过，不许静默放行。
    """
    if cmd and cmd[0].lower().endswith(".ps1"):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            raise SystemExit(
                f"未找到 pwsh / powershell，无法运行 {cmd[0]}；"
                "请安装 PowerShell 7，或用 --skip license 显式跳过（跳过不等于通过）"
            )
        return [shell, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *cmd]
    return [sys.executable, *cmd]


def _select(only: str, skip: str) -> List[Tuple[str, List[str], bool]]:
    gates = GATES
    if only:
        wanted = {x.strip() for x in only.split(",") if x.strip()}
        unknown = wanted - {g[0] for g in gates}
        if unknown:
            raise SystemExit(f"未知门禁：{sorted(unknown)}；可选 {[g[0] for g in gates]}")
        gates = [g for g in gates if g[0] in wanted]
    if skip:
        unwanted = {x.strip() for x in skip.split(",") if x.strip()}
        gates = [g for g in gates if g[0] not in unwanted]
    return gates


def main() -> None:
    parser = argparse.ArgumentParser(description="合入前门禁总入口")
    parser.add_argument("--only", default="", help="只跑指定门禁（逗号分隔）")
    parser.add_argument("--skip", default="", help="跳过指定门禁（逗号分隔）")
    parser.add_argument("--quiet", action="store_true", help="只打印结果表，不转发子进程输出")
    args = parser.parse_args()

    # clone 下来的仓库没有生产清单：先用 manifests/samples/ 播种，否则 Lint 会因
    # 「source_id 未在来源清单登记」全红。本地生产机清单齐全时是 no-op。
    from seed_samples import ensure_manifests

    seeded = ensure_manifests(quiet=False)
    if seeded:
        print(f"[seed] 样本清单已就位：{', '.join(seeded)}")

    gates = _select(args.only, args.skip)
    results: List[Tuple[str, bool, float]] = []

    for name, cmd, _ in gates:
        started = time.time()
        print(f"\n=== [{name}] {' '.join(cmd)}", flush=True)
        proc = subprocess.run(
            _resolve_cmd(cmd),
            cwd=ROOT,
            capture_output=args.quiet,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if args.quiet and proc.returncode != 0:
            tail = (proc.stdout or "") + (proc.stderr or "")
            print("\n".join(tail.strip().splitlines()[-15:]))
        results.append((name, proc.returncode == 0, time.time() - started))

    failed = [r for r in results if not r[1]]
    print("\n门禁汇总")
    for name, ok, cost in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:6} {cost:5.1f}s")
    if failed:
        print(f"未通过：{', '.join(r[0] for r in failed)}")
        raise SystemExit(1)
    print("全部通过")


if __name__ == "__main__":
    main()

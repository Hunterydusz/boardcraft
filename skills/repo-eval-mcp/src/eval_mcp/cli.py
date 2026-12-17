"""CLI：给 tasks.ps1 与 CI 用。

  run      --kp-id kp-acc-19-02 --board PATH   [--expect-blocked|--expect-ok]
  validate [--subject acc] [--expect-ok|--expect-code CODE]
  list     [--subject acc]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .tools import eval_list, eval_run, eval_validate


def _with_root(root: str, fn):
    """临时把 BOARDCRAFT_DATA_ROOT 指到 fixture，跑完还原。"""
    old = os.environ.get("BOARDCRAFT_DATA_ROOT")
    if root:
        os.environ["BOARDCRAFT_DATA_ROOT"] = str(Path(root).resolve())
    try:
        return fn()
    finally:
        if root:
            if old is None:
                os.environ.pop("BOARDCRAFT_DATA_ROOT", None)
            else:
                os.environ["BOARDCRAFT_DATA_ROOT"] = old


def cmd_run(a) -> int:
    out = _with_root(a.data_root, lambda: eval_run(a.kp_id, a.board))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out.get("error_code"):
        return 1
    if a.expect_blocked and not out.get("blocked"):
        print("[FAIL] 期望 blocked=true，实际放行", file=sys.stderr)
        return 1
    if a.expect_ok and out.get("blocked"):
        print(f"[FAIL] 期望放行，实际被拦：{out.get('blocked_reasons')}", file=sys.stderr)
        return 1
    return 0


def cmd_validate(a) -> int:
    out = _with_root(a.data_root, lambda: eval_validate(a.subject))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out.get("error_code"):
        return 1
    codes = {f["code"] for f in out.get("findings", [])}
    if a.expect_code:
        if a.expect_code not in codes:
            print(f"[FAIL] 期望命中 {a.expect_code}，实际 {sorted(codes)}", file=sys.stderr)
            return 1
        return 0
    if a.expect_ok and not out["ok"]:
        print("[FAIL] 期望 ok=true", file=sys.stderr)
        return 1
    return 0 if out["ok"] else 1


def cmd_list(a) -> int:
    out = _with_root(a.data_root, lambda: eval_list(a.subject))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="eval_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run")
    p.add_argument("--kp-id", required=True)
    p.add_argument("--board", required=True, help="board.json 路径或内联 JSON 字符串")
    p.add_argument("--data-root", default="")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--expect-blocked", action="store_true")
    g.add_argument("--expect-ok", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("validate")
    p.add_argument("--subject", default=None)
    p.add_argument("--data-root", default="")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--expect-ok", action="store_true")
    g.add_argument("--expect-code")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("list")
    p.add_argument("--subject", default=None)
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_list)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

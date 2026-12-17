"""CLI：给 tasks.ps1 与 CI 用。

  solve  --formula-id acc-dep-straight-line --inputs '{"cost":1000000,...}' [--version 1.0.0]
  verify --board PATH|JSON [--formula-id F] [--expect-ok|--expect-code CODE]
  list   [--subject acc] [--kp-id kp-acc-03-02]
  audit
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import registry
from .tools import calc_list_formulas, calc_solve, calc_verify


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


def _dump(out) -> None:
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_solve(a) -> int:
    try:
        inputs = json.loads(a.inputs) if isinstance(a.inputs, str) else a.inputs
    except json.JSONDecodeError as e:
        print(f"[FAIL] --inputs 不是合法 JSON：{e}", file=sys.stderr)
        return 1
    out = _with_root(a.data_root, lambda: calc_solve(a.formula_id, inputs, a.version))
    _dump(out)
    return 0 if out.get("ok") else 1


def cmd_verify(a) -> int:
    out = _with_root(a.data_root, lambda: calc_verify(a.board, a.formula_id))
    _dump(out)
    if a.expect_code:
        if out.get("error_code") != a.expect_code:
            print(
                f"[FAIL] 期望 {a.expect_code}，实际 {out.get('error_code')}",
                file=sys.stderr,
            )
            return 1
        return 0
    if a.expect_ok and not out.get("ok"):
        print(f"[FAIL] 期望通过，实际 {out.get('error_code')}", file=sys.stderr)
        return 1
    return 0 if out.get("ok") else 1


def cmd_list(a) -> int:
    out = _with_root(a.data_root, lambda: calc_list_formulas(a.subject, a.kp_id))
    _dump(out)
    return 0 if out.get("ok") else 1


def cmd_audit(a) -> int:
    out = _with_root(a.data_root, registry.audit)
    _dump(out)
    return 0 if out.get("ok") else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="calc_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("solve")
    p.add_argument("--formula-id", required=True)
    p.add_argument("--inputs", required=True, help="JSON 对象字符串，或 @文件路径")
    p.add_argument("--version", default=None)
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_solve)

    p = sub.add_parser("verify")
    p.add_argument("--board", required=True, help="board.json 路径或内联 JSON")
    p.add_argument("--formula-id", default=None)
    p.add_argument("--data-root", default="")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--expect-ok", action="store_true")
    g.add_argument("--expect-code")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("list")
    p.add_argument("--subject", default=None)
    p.add_argument("--kp-id", default=None)
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("audit")
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_audit)

    args = ap.parse_args(argv)
    if args.cmd == "solve" and isinstance(args.inputs, str) and args.inputs.startswith("@"):
        args.inputs = Path(args.inputs[1:]).read_text(encoding="utf-8")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

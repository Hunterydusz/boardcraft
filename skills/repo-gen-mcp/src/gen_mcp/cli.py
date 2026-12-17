"""CLI：门禁与人工试跑都用它，MCP 服务只做转发。

子命令与 MCP 工具一一对应（`outline` / `script` / `board`），另有三个只读/演练入口：
`audit`（清单自检）、`check`（产物目录只许一份板书）、`chain`（离线全链演练）。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from . import board as board_mod
from . import manifest, tools


def _p(out: Dict[str, Any]) -> int:
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


def _calcs(raw: str) -> List[Dict[str, Any]]:
    if not raw:
        return []
    data = json.loads(raw)
    if not isinstance(data, list):
        raise SystemExit("--calcs 须为 JSON 数组，如 '[{\"formula_id\":\"acc-x\",\"inputs\":{\"a\":1}}]'")
    return data


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gen_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("audit", help="适配器清单自检")
    p.add_argument("--manifest", default="", help="清单路径（缺省按环境变量/仓内位置）")

    p = sub.add_parser("outline", help="教学设计骨架")
    p.add_argument("--subject", required=True)
    p.add_argument("--kp", action="append", required=True)
    p.add_argument("--title", default="")

    p = sub.add_parser("script", help="讲稿")
    p.add_argument("--subject", required=True)
    p.add_argument("--kp", action="append", required=True)
    p.add_argument("--calcs", default="", help='JSON 数组：公式与入参')
    p.add_argument("--no-formula", action="store_true")

    p = sub.add_parser("board", help="板书（只写 board.json）")
    p.add_argument("--subject", required=True)
    p.add_argument("--kp", action="append", required=True)
    p.add_argument("--script-file", default="", help="从文件读讲稿；缺省用模板")
    p.add_argument("--out", required=True)
    p.add_argument("--no-formula", action="store_true")
    p.add_argument("--calcs", default="")

    p = sub.add_parser("check", help="产物目录只许一份板书")
    p.add_argument("--dir", required=True)

    p = sub.add_parser("chain", help="离线全链演练：outline → script → board")
    p.add_argument("--subject", default="acc")
    p.add_argument("--kp", action="append", default=None)
    p.add_argument("--out", default="")
    p.add_argument("--calcs", default="")

    a = ap.parse_args(argv)

    if a.cmd == "audit":
        if a.manifest:
            man = manifest.load(Path(a.manifest))
        else:
            man = manifest.load()
        return _p(manifest.audit(man))

    if a.cmd == "outline":
        return _p(tools.gen_outline(a.subject, a.kp, a.title))

    if a.cmd == "script":
        return _p(tools.gen_script(a.subject, a.kp, _calcs(a.calcs), bool(a.no_formula)))

    if a.cmd == "board":
        if a.script_file:
            text = Path(a.script_file).read_text(encoding="utf-8")
        else:
            text = tools._offline_script(a.subject, a.kp, _calcs(a.calcs), bool(a.no_formula))
        return _p(tools.gen_board(a.subject, a.kp, text, a.out, no_formula=bool(a.no_formula)))

    if a.cmd == "check":
        return _p(board_mod.check_single_board(Path(a.dir)))

    if a.cmd == "chain":
        kps = a.kp or ["kp-acc-01-01"]
        calcs = _calcs(a.calcs)
        out_dir = Path(a.out) if a.out else Path(tempfile.mkdtemp(prefix="bc-chain-"))
        # 没给公式就显式声明无公式：chain 是演练命令，不替人做"这个考点算不算数"的决定，
        # 但必须传一个明确值，否则 gen_script 会按契约拦下（那是正确行为）。
        no_formula = not calcs
        o = tools.gen_outline(a.subject, kps)
        s = tools.gen_script(a.subject, kps, calcs, no_formula, o.get("outline"))
        if not s.get("ok"):
            return _p({"ok": False, "step": "gen_script", "error_code": s.get("error_code"),
                       "message": s.get("message"), "degraded": s.get("degraded")})
        b = tools.gen_board(a.subject, kps, s["script"]["text"], str(out_dir),
                            no_formula=s["script"]["no_formula"])
        return _p({"ok": bool(b.get("ok")), "step": "gen_board",
                   "degraded": bool(o.get("degraded") or s.get("degraded") or b.get("degraded")),
                   "adapter": b.get("adapter"),
                   "adapter_error": b.get("adapter_error") or s.get("adapter_error"),
                   "error_code": b.get("error_code"),
                   "outline_ok": o.get("ok"), "script_ok": s.get("ok"),
                   "board_path": b.get("path"), "board_id": b.get("board_id"),
                   "needs_calc": b.get("needs_calc"),
                   "provider": s.get("provider")})

    return 2


if __name__ == "__main__":
    sys.exit(main())

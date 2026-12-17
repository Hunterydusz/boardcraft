"""命令行入口：给 tasks.ps1 与 CI 用，避免为跑门禁去写 MCP 客户端。

子命令：
  lint   --target <path> [--trace <id>] [--level all|L0|L1|L2|L3] [--expect-ok|--expect-code CODE]
  rules
  snapshot write|check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .engine import lint
from .rules import RULES_VERSION, rules_catalog

CASES_DIR = Path(__file__).resolve().parents[2] / "tests" / "cases"
SNAPSHOT = Path(__file__).resolve().parents[2] / "snapshot" / "gate.json"
TRACE = "trace-snapshot-000000-000000"


def _run_case(path: Path) -> dict:
    out = lint(str(path), TRACE)
    return {
        "ok": out["ok"],
        "codes": sorted({f["code"] for f in out.get("findings", [])}),
    }


def _collect() -> dict:
    cases = {}
    for d in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        cases[d.name] = _run_case(d)
    return cases


def _digest(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def cmd_lint(args) -> int:
    out = lint(args.target, args.trace or TRACE, args.level)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out.get("error_code"):
        return 1
    if args.expect_code:
        codes = {f["code"] for f in out["findings"]}
        if args.expect_code not in codes:
            print(f"[FAIL] 期望命中 {args.expect_code}，实际 {sorted(codes)}", file=sys.stderr)
            return 1
        # 期望命中的负例也必须是阻断级
        if out["ok"]:
            print("[FAIL] 命中阻断级规则但 ok=true", file=sys.stderr)
            return 1
        return 0
    if args.expect_ok and not out["ok"]:
        print("[FAIL] 期望 ok=true", file=sys.stderr)
        return 1
    return 0 if out["ok"] else 1


def cmd_rules(_args) -> int:
    print(json.dumps({"rules_version": RULES_VERSION, "rules": rules_catalog()},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_snapshot(args) -> int:
    cases = _collect()
    payload = {"version": RULES_VERSION, "cases": cases}
    digest = _digest(cases)
    if args.action == "write":
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(
            json.dumps({"version": RULES_VERSION, "cases": cases, "digest": digest},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"[snapshot] 已写入 {SNAPSHOT} digest={digest[:12]}")
        return 0

    if not SNAPSHOT.exists():
        print(f"[FAIL] 快照不存在：{SNAPSHOT}，先跑 tasks.ps1 snapshot", file=sys.stderr)
        return 1
    saved = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    if saved.get("digest") != digest:
        print("[FAIL] 规则行为已漂移，快照不一致：", file=sys.stderr)
        for name in sorted(set(saved.get("cases", {})) | set(cases)):
            a = saved.get("cases", {}).get(name)
            b = cases.get(name)
            if a != b:
                print(f"  {name}: 快照={a} 现在={b}", file=sys.stderr)
        return 1
    print(f"[snapshot] 一致 digest={digest[:12]}，{len(cases)} 个用例")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="lint_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("lint")
    p.add_argument("--target", required=True)
    p.add_argument("--trace")
    p.add_argument("--level", default="all", choices=["all", "L0", "L1", "L2", "L3"])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--expect-ok", action="store_true")
    g.add_argument("--expect-code")
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("rules")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("snapshot")
    p.add_argument("action", choices=["write", "check"])
    p.set_defaults(func=cmd_snapshot)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

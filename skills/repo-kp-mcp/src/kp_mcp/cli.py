"""CLI：给 tasks.ps1 与 CI 用。

  validate --subject acc [--data-root PATH] [--expect-ok|--expect-code CODE]
  tree     --subject acc
  get      --kp-id kp-acc-01-02
  coverage --kp-ids a,b[,c] [--board PATH]
  snapshot write|check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from .tools import kp_coverage, kp_get, kp_get_tree, kp_validate

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
SNAPSHOT = Path(__file__).resolve().parents[2] / "snapshot" / "gate.json"
RULES_VERSION = "1.0.0"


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


def cmd_validate(a) -> int:
    out = _with_root(a.data_root, lambda: kp_validate(a.subject))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out.get("error_code"):
        return 1
    codes = {f["code"] for f in out["findings"]}
    if a.expect_code:
        if a.expect_code not in codes:
            print(f"[FAIL] 期望命中 {a.expect_code}，实际 {sorted(codes)}", file=sys.stderr)
            return 1
        if out["ok"]:
            print(f"[FAIL] 命中 {a.expect_code} 却 ok=true（该规则应为阻断级）", file=sys.stderr)
            return 1
        return 0
    if a.expect_ok and not out["ok"]:
        print("[FAIL] 期望 ok=true", file=sys.stderr)
        return 1
    return 0 if out["ok"] else 1


def cmd_tree(a) -> int:
    out = _with_root(a.data_root, lambda: kp_get_tree(a.subject, True))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


def cmd_get(a) -> int:
    out = _with_root(a.data_root, lambda: kp_get(a.kp_id))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


def cmd_coverage(a) -> int:
    ids = [x.strip() for x in a.kp_ids.split(",") if x.strip()]
    out = _with_root(a.data_root, lambda: kp_coverage(ids, a.board or ""))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


def _case(path: Path) -> dict:
    def run():
        return kp_validate("acc")
    out = _with_root(str(path), run)
    return {
        "ok": out["ok"],
        "codes": sorted({f["code"] for f in out.get("findings", [])}),
        "errors": out.get("stats", {}).get("errors"),
    }


def cmd_snapshot(a) -> int:
    cases = {p.name: _case(p) for p in sorted(FIXTURES.iterdir()) if p.is_dir()}
    digest = hashlib.sha256(
        json.dumps(cases, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if a.action == "write":
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(json.dumps(
            {"rules_version": RULES_VERSION, "cases": cases, "digest": digest},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[snapshot] 已写入 {SNAPSHOT} digest={digest[:12]}")
        return 0
    if not SNAPSHOT.exists():
        print(f"[FAIL] 快照不存在：{SNAPSHOT}", file=sys.stderr)
        return 1
    saved = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    if saved.get("digest") != digest:
        print("[FAIL] 规则行为漂移：", file=sys.stderr)
        for name in sorted(set(saved.get("cases", {})) | set(cases)):
            x, y = saved.get("cases", {}).get(name), cases.get(name)
            if x != y:
                print(f"  {name}: 快照={x} 现在={y}", file=sys.stderr)
        return 1
    print(f"[snapshot] 一致 digest={digest[:12]}，{len(cases)} 个 fixture")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kp_mcp")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("validate")
    p.add_argument("--subject", default="acc")
    p.add_argument("--data-root", default="")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--expect-ok", action="store_true")
    g.add_argument("--expect-code")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("tree")
    p.add_argument("--subject", default="acc")
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser("get")
    p.add_argument("--kp-id", required=True)
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("coverage")
    p.add_argument("--kp-ids", required=True)
    p.add_argument("--board", default="")
    p.add_argument("--data-root", default="")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("snapshot")
    p.add_argument("action", choices=["write", "check"])
    p.set_defaults(func=cmd_snapshot)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

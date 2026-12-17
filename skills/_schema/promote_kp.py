"""T802 校对结果提升工具。

职责单一：**只认人工签字**。把 `review-ledger.json` 中 `state=verified` 的条目写回
`kp-*.json`，并把 `status` 置为 `reviewed`。任何缺项、占位残留、重量为 0 的条目一律拒绝，
不允许「带病提升」。

用法：
    python skills/_schema/promote_kp.py data/kpo/acc                 # 默认 dry-run，全部检查
    python skills/_schema/promote_kp.py data/kpo/acc --apply         # 落地全部 verified 条目
    python skills/_schema/promote_kp.py data/kpo/acc --apply --item kp-acc-02-01

退出码：0 通过（或无需处理）；1 存在被拒条目。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PLACEHOLDER = "【待校】"


def problem(msg: str) -> str:
    return msg


def check_item(item: dict, node: dict | None) -> list[str]:
    """返回问题列表；空列表表示可提升。"""
    probs: list[str] = []

    if node is None:
        return [problem(f"磁盘上不存在 {item['kp_id']}.json")]

    if node["status"] == "frozen":
        probs.append(problem("节点已 frozen，改动须升 rev 并另走冻结变更流程"))

    def_final = (item.get("def_final") or "").strip()
    if not def_final:
        probs.append(problem("def_final 为空"))
    elif def_final.startswith(PLACEHOLDER):
        probs.append(problem("def_final 仍带【待校】前缀"))
    elif def_final == node.get("def", "").strip():
        probs.append(problem("def_final 与占位定义完全相同，疑似未实际校对"))

    reviewer = (item.get("reviewer") or "").strip()
    if not reviewer:
        probs.append(problem("reviewer 为空（提升必须有签字人）"))

    reviewed_at = (item.get("reviewed_at") or "").strip()
    if not DATE_RE.match(reviewed_at):
        probs.append(problem("reviewed_at 须为 YYYY-MM-DD"))
    else:
        try:
            d = dt.date.fromisoformat(reviewed_at)
            if d > dt.date.today():
                probs.append(problem("reviewed_at 晚于今天"))
        except ValueError:
            probs.append(problem("reviewed_at 不是合法日期"))

    refs = item.get("source_refs") or []
    if not refs:
        probs.append(problem("source_refs 为空"))
    for i, ref in enumerate(refs, 1):
        for key in ("doc", "clause", "edition"):
            if not (ref.get(key) or "").strip():
                probs.append(problem(f"source_refs[{i}].{key} 为空"))
        if (ref.get("edition") or "").strip() == "待核":
            probs.append(problem(f"source_refs[{i}].edition 仍为「待核」"))
        if ref.get("verified") is not True:
            probs.append(problem(f"source_refs[{i}].verified 不为 true"))

    for ce in item.get("common_errors") or []:
        if not (ce.get("code") or "").strip():
            probs.append(problem("common_errors[].code 为空"))
        if not (ce.get("desc") or "").strip():
            probs.append(problem("common_errors[].desc 为空"))
        w = ce.get("weight", "missing")
        if w == "missing":
            probs.append(problem("common_errors[].weight 字段缺失（无统计须显式 null）"))
        elif w == 0:
            probs.append(problem("common_errors[].weight 为 0；无统计须为 null"))
        elif w is not None and not (0 < float(w) <= 1):
            probs.append(problem(f"common_errors[].weight 越界：{w}"))

    return probs


def apply_item(item: dict, node: dict, node_path: Path) -> None:
    node["def"] = item["def_final"].strip()
    node["common_errors"] = item.get("common_errors") or []
    node["source_refs"] = item["source_refs"]
    node["reviewer"] = item["reviewer"]
    node["status"] = "reviewed"
    stamp = item["reviewed_at"]
    note = (node.get("notes") or "").strip()
    node["notes"] = f"{note}｜T802 校对 {stamp} by {item['reviewer']}" if note else f"T802 校对 {stamp} by {item['reviewer']}"
    node_path.write_text(json.dumps(node, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", help="科目目录，如 data/kpo/acc")
    ap.add_argument("--apply", action="store_true", help="落地写入；缺省为 dry-run")
    ap.add_argument("--item", action="append", help="只处理指定 kp_id（可重复）")
    args = ap.parse_args()

    root = Path(args.root)
    ledger_path = root / "review-ledger.json"
    if not ledger_path.is_file():
        print(f"ERROR 缺校对台账：{ledger_path}")
        return 1

    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    wanted = set(args.item or [])
    stats = {"pending": 0, "verified_ok": 0, "verified_bad": 0, "promoted": 0}
    rejected: list[tuple[str, list[str]]] = []
    applied: list[str] = []

    for item in ledger["items"]:
        kp_id = item["kp_id"]
        if wanted and kp_id not in wanted:
            continue

        node_path = root / f"{kp_id}.json"
        node = json.loads(node_path.read_text(encoding="utf-8")) if node_path.is_file() else None

        if item["state"] == "pending":
            stats["pending"] += 1
            continue
        if item["state"] == "promoted":
            stats["promoted"] += 1
            continue
        if item["state"] != "verified":
            rejected.append((kp_id, [f"未知 state：{item['state']}"]))
            stats["verified_bad"] += 1
            continue

        probs = check_item(item, node)
        if probs:
            stats["verified_bad"] += 1
            rejected.append((kp_id, probs))
            continue

        stats["verified_ok"] += 1
        if args.apply:
            apply_item(item, node, node_path)
            item["state"] = "promoted"
            item["promoted_at"] = dt.date.today().isoformat()
            applied.append(kp_id)

    if args.apply and applied:
        ledger["updated"] = dt.date.today().isoformat()
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"[{root}] pending={stats['pending']} verified_ok={stats['verified_ok']} "
          f"verified_bad={stats['verified_bad']} already_promoted={stats['promoted']}")
    for kp_id, probs in rejected:
        print(f"\nREFUSED {kp_id}")
        for p in probs:
            print(f"  - {p}")
    if applied:
        print("\nAPPLIED " + ", ".join(applied))
        print("下一步：python skills/_schema/verify_kpo.py " + str(root))
    elif stats["verified_ok"] and not args.apply:
        print("\n以上为 dry-run；加 --apply 才会写入。")

    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())

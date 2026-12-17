"""成片审批：把「跑出来了」和「审过了」分开记录。

出片脚本（``board_video`` / ``board_pptx``）每次重出都会重写 ``exports/<stem>.mp4.json``
与 ``.pptx.json``，因此重出即自动清空审批——本脚本只做「核对产物哈希 → 盖章」，
不改产物、不改 ``manifests/``，也不代表内容质量已复核，只表示**有人看过这一份哈希的产物**。

用法：
    python scripts/export_approve.py --list
    python scripts/export_approve.py "07 注会战略第七章 风险管理的流程体系与方法" --reviewer 杜璞
    python scripts/export_approve.py --all --reviewer 杜璞      # 仅对哈希已核对的产物批量盖章
    python scripts/export_approve.py "板名" --revoke            # 撤销审批

退出码：0 成功；2 有产物哈希不符 / 缺哈希 / 找不到登记（拒绝在坏产物上盖章）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import common

EXPORTS_DIR = common.ROOT / "exports"

# 登记后缀 → (产物后缀, 哈希字段)
_KINDS = {
    ".mp4.json": (".mp4", "mp4_sha256"),
    ".pptx.json": (".pptx", "pptx_sha256"),
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _kind_of(reg_path: Path) -> Optional[str]:
    for suffix in _KINDS:
        if reg_path.name.endswith(suffix):
            return suffix
    return None


def _registries(export_dir: Path) -> List[Path]:
    return sorted(p for p in export_dir.glob("*.json") if _kind_of(p))


def _match(export_dir: Path, name: str) -> List[Path]:
    """按板名 / 文件名 / 登记文件名匹配一份或多份登记。"""
    hits: List[Path] = []
    for reg in _registries(export_dir):
        stem = reg.name
        for suffix in _KINDS:
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        if name in (stem, reg.name):
            hits.append(reg)
    return hits


def _verify(reg_path: Path) -> Dict[str, Any]:
    """核对登记与产物：返回 {ok, artifact, hash, reason}，不做任何写入。"""
    suffix = _kind_of(reg_path) or ""
    artifact_suffix, hash_field = _KINDS[suffix]
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return {"ok": False, "reason": f"登记不可读：{exc}"}
    artifact = reg_path.with_name(reg_path.name[: -len(".json")])
    if not artifact.exists():
        return {"ok": False, "reason": f"产物缺失：{artifact.name}"}
    actual = _sha256(artifact)
    recorded = str(reg.get(hash_field) or "")
    if not recorded:
        return {"ok": False, "reason": f"登记缺 {hash_field}，先重出产物"}
    if recorded != actual:
        return {"ok": False, "reason": "产物哈希与登记不符（被改动或替换）"}
    # 板书也必须是登记时那一版，否则产物已过期
    board_sha = str(reg.get("board_sha256") or "")
    board = common.ROOT / str(reg.get("board") or "")
    if board_sha and board.exists() and _sha256(board) != board_sha:
        return {"ok": False, "reason": "板书已改，产物过期"}
    return {"ok": True, "artifact": artifact, "hash": actual, "reg": reg}


def approve_one(reg_path: Path, reviewer: str) -> int:
    check = _verify(reg_path)
    if not check["ok"]:
        print(f"[拒绝] {reg_path.name}：{check['reason']}")
        return 2
    reg = check["reg"]
    reg["approved"] = True
    reg["approved_by"] = reviewer
    reg["approved_at"] = datetime.now().isoformat(timespec="seconds")
    reg["approved_sha256"] = check["hash"]
    reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[已批准] {check['artifact'].name} · 审核人 {reviewer} · {reg['approved_at']}")
    return 0


def revoke_one(reg_path: Path) -> int:
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[失败] {reg_path.name}：登记不可读（{exc}）")
        return 2
    if not reg.pop("approved", None):
        print(f"[跳过] {reg_path.name}：本就没有审批记录")
        return 0
    for key in ("approved_by", "approved_at", "approved_sha256"):
        reg.pop(key, None)
    reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[已撤销] {reg_path.name}")
    return 0


def list_status(export_dir: Path) -> int:
    regs = _registries(export_dir)
    if not regs:
        print(f"{common.rel_posix(export_dir)} 下没有导出登记")
        return 0
    approved = stale = 0
    for reg_path in regs:
        check = _verify(reg_path)
        reg = check.get("reg") or {}
        if check["ok"]:
            state = "产物一致"
        else:
            state = check["reason"]
            stale += 1
        if reg.get("approved"):
            mark = f"已批准 {reg.get('approved_by')} {reg.get('approved_at')}"
            approved += 1
        else:
            mark = "未批准"
        print(f"  {mark:32s} {state:24s} {reg_path.name}")
    print(f"\n合计 {len(regs)} 份：已批准 {approved} / 未批准 {len(regs) - approved}"
          f" / 产物异常 {stale}")
    return 0 if not stale else 2


def main() -> None:
    parser = argparse.ArgumentParser(description="成片审批：核对产物哈希后盖章 / 撤销 / 列出状态")
    parser.add_argument("name", nargs="?", help="板名或登记文件名（不含 .mp4.json / .pptx.json）")
    parser.add_argument("--reviewer", default="", help="审核人（写入 approved_by）")
    parser.add_argument("--all", action="store_true", help="对 exports 下全部产物盖章（仍逐个核哈希）")
    parser.add_argument("--revoke", action="store_true", help="撤销审批")
    parser.add_argument("--list", action="store_true", help="列出审批与产物一致性状态")
    parser.add_argument("--out", help="导出目录，默认 exports/")
    args = parser.parse_args()

    export_dir = Path(args.out) if args.out else EXPORTS_DIR
    if not export_dir.is_absolute():
        export_dir = common.ROOT / export_dir

    if args.list:
        sys.exit(list_status(export_dir))

    if not args.name and not args.all:
        parser.error("需要给出板名，或 --all / --list")

    if args.revoke:
        targets = _registries(export_dir) if args.all else _match(export_dir, args.name or "")
        if not targets:
            print(f"未找到匹配的导出登记：{args.name or '(全部)'}")
            sys.exit(2)
        code = 0
        for reg_path in targets:
            code = max(code, revoke_one(reg_path))
        sys.exit(code)

    if not args.reviewer.strip():
        parser.error("审批需要 --reviewer <审核人>，审批必须留痕")

    if args.all:
        targets = _registries(export_dir)
    else:
        targets = _match(export_dir, args.name or "")
        if not targets:
            print(f"未找到匹配的导出登记：{args.name}")
            sys.exit(2)

    code = 0
    for reg_path in targets:
        code = max(code, approve_one(reg_path, args.reviewer.strip()))
    sys.exit(code)


if __name__ == "__main__":
    main()

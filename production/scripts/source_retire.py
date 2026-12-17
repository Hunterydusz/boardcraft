"""把一份 raw 来源标记为「已退役」：状态置 archived、原文移入 ``_archive/``、记 superseded_by。

用途：来源本身还在清单里，但已不该再被派生 / 检索使用——例如文本层乱码的 PDF 已被
同版教材的本地 OCR 文本取代、盗版引流页没有任何知识内容。

与 ``wiki_ingest._archive_old`` 保持同一套字段与落点约定（``_archive/raw/<category>/``、
``status / superseded_by / archived_at``），只是入口从「同名新版本替换」换成「人工显式退役」。

用法::

    python scripts/source_retire.py --source SRC-TXT-0056 --superseded-by SRC-TXT-9002 \
        --reason "文本层缺 ToUnicode，抽出来是乱码；已由同版教材 OCR 文本取代" --dry-run
    python scripts/source_retire.py --source SRC-TXT-0056 --superseded-by SRC-TXT-9002 --reason "..."

边界：只改该来源在清单里的状态与路径、移动 raw 原文；不动已派生卡片，也不删 parsed 缓存
（卡片是否随之重派生由 ``wiki_card_gen.py`` 的后续批次决定）。
"""
from __future__ import annotations

import argparse
import shutil
from typing import Any, Dict, Optional

import common


def _manifest() -> Dict[str, Any]:
    data = common.load_json(common.MANIFESTS / "source-manifest.json") or {}
    if isinstance(data, list):
        data = {"sources": data}
    data.setdefault("sources", [])
    return data


def retire(source_id: str, reason: str, superseded_by: Optional[str],
           move_raw: bool, dry_run: bool, force: bool = False) -> Dict[str, Any]:
    data = _manifest()
    record = next((s for s in data["sources"] if s.get("source_id") == source_id), None)
    if record is None:
        raise SystemExit(f"来源不存在：{source_id}")
    if record.get("status") == "archived":
        if not force:
            raise SystemExit(f"{source_id} 已是 archived，无需重复退役（补登取代者用 --force）")
        # 补登模式：文件已在归档位，只补 superseded_by / notes，不搬文件
        if not dry_run:
            if superseded_by:
                record["superseded_by"] = superseded_by
            note = f"退役：{reason}"
            record["notes"] = (f"{record['notes']}；{note}" if record.get("notes") else note)
            common.save_json(common.MANIFESTS / "source-manifest.json", data)
            common.append_log("retire-patch", record.get("original_name", source_id), reason,
                              "source_retire.py", f"{source_id} ← {superseded_by or '-'}")
        return {"source_id": source_id, "archived_to": record.get("raw_path", ""),
                "superseded_by": superseded_by or record.get("superseded_by"),
                "dry_run": dry_run}

    raw_rel = record.get("raw_path") or ""
    raw_path = common.ROOT / raw_rel if raw_rel else None
    category = record.get("category") or "textbooks"
    # 与 _archive/raw-textbooks/ 现有五个兄弟来源保持同一落点与命名（原文件名，不加日期后缀）
    archive_dir = common.ARCHIVE / f"raw-{category}"
    archived_rel = ""
    if move_raw and raw_path and raw_path.is_file():
        archived = archive_dir / raw_path.name
        if archived.exists():
            archived = archive_dir / f"{raw_path.stem}-{common.today()}{raw_path.suffix}"
        archived_rel = common.rel_posix(archived)
        if not dry_run:
            archive_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(raw_path), str(archived))

    if not dry_run:
        record["status"] = "archived"
        record["archived_at"] = common.now_iso()
        if superseded_by:
            record["superseded_by"] = superseded_by
        if archived_rel:
            record["raw_path"] = archived_rel
        note = f"退役：{reason}"
        record["notes"] = (f"{record['notes']}；{note}" if record.get("notes") else note)
        common.save_json(common.MANIFESTS / "source-manifest.json", data)
        common.append_log(
            "retire", record.get("original_name", source_id), reason, "source_retire.py",
            f"{source_id}" + (f" ← {superseded_by}" if superseded_by else "")
            + (f" → {archived_rel}" if archived_rel else ""),
        )

    return {"source_id": source_id, "archived_to": archived_rel or raw_rel,
            "superseded_by": superseded_by, "dry_run": dry_run}


def main() -> None:
    ap = argparse.ArgumentParser(description="退役一份 raw 来源（归档原文 + 置 archived）")
    ap.add_argument("--source", required=True, help="来源 ID，如 SRC-TXT-0056")
    ap.add_argument("--reason", required=True, help="退役原因（写进 notes 与 wiki/log.md）")
    ap.add_argument("--superseded-by", default="", help="取代它的来源 ID（可空）")
    ap.add_argument("--keep-raw", action="store_true", help="只改状态，不移动 raw 原文")
    ap.add_argument("--dry-run", action="store_true", help="只演练不写盘")
    ap.add_argument("--force", action="store_true", help="已 archived 的来源：只补 superseded_by / notes")
    args = ap.parse_args()

    stats = retire(args.source, args.reason, args.superseded_by or None,
                   move_raw=not args.keep_raw, dry_run=args.dry_run, force=args.force)
    tag = "[dry-run] " if args.dry_run else ""
    print(f"{tag}{stats['source_id']} 已退役 → {stats['archived_to']}"
          f"（取代者：{stats['superseded_by'] or '无'}）")


if __name__ == "__main__":
    main()
"""raw 既有物料补登记 / 回灌脚本。

背景：早期物料可能已直接放入 ``raw/`` 而未走 ``wiki_ingest.py``，导致 manifest 缺登记、
无法溯源、RAG/RAQ 拿不到 source_id。本脚本把 ``raw/`` 既有物料**补登记**进清单并补溯源页，
严格遵守 AGENTS 铁律：**只读 raw，不复制、不改写、不删除原始文件**。

处理规则：
- 分类按所在 raw 子目录（textbooks / question-bank / slides / assets），扩展名兜底；
- 去重：按 ``raw_path`` + SHA-256 判断；已登记且哈希一致跳过，哈希不同记为变更；
- ``parse_status``：``text``（md/txt/json 可解析）、``binary``（pdf/pptx/图片待解析器）、
  ``backup``（文件名含 备份/母题/全量，仅登记不逐题派生）；
- 来源页落 ``wiki/sources/``；二进制与备份先占位，文本页留待 LLM 抽取补全。

用法：
    python scripts/raw_reindex.py --dry-run          # 预览将登记/跳过的物料
    python scripts/raw_reindex.py                    # 写回 manifest 与溯源页
    python scripts/raw_reindex.py --category textbooks
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import common

KNOWN_CATEGORIES = {"textbooks", "question-bank", "slides", "assets"}
TEXT_EXTS = {".md", ".txt", ".json", ".csv"}
BINARY_EXTS = {".pdf", ".pptx", ".ppt", ".png", ".jpg", ".jpeg", ".svg"}
BACKUP_KEYWORDS = ("备份", "母题", "全量")


@dataclass
class ReindexResult:
    """单个物料的回灌结果。"""

    source_id: str
    raw_path: str
    category: str
    action: str  # registered | skipped-duplicate | changed | unknown-category
    parse_status: str


class RawReindex:
    """扫描 raw 既有物料 → 去重 → 补登记 manifest + 溯源页。"""

    def __init__(self, category_filter: Optional[str] = None, dry_run: bool = False) -> None:
        self.category_filter = category_filter
        self.dry_run = dry_run
        self.manifest: Dict[str, Any] = common.load_json(common.SOURCE_MANIFEST)
        self.manifest.setdefault("sources", [])
        self._by_path = {s.get("raw_path"): s for s in self.manifest["sources"]}
        # 本批已分配编号（含内存中未落盘的新登记），避免同批次重复序号
        self._allocated: List[str] = [s["source_id"] for s in self.manifest["sources"]]

    # -- 主流程 -------------------------------------------------------------

    def run(self) -> List[ReindexResult]:
        results: List[ReindexResult] = []
        for file in sorted(self._scan_files()):
            category = self._classify(file)
            if category is None:
                results.append(self._unknown(file))
                continue
            if self.category_filter and category != self.category_filter:
                continue
            results.append(self._register_one(file, category))
        if not self.dry_run:
            common.save_json(common.SOURCE_MANIFEST, self.manifest)
        return results

    def _scan_files(self) -> List[Path]:
        files: List[Path] = []
        for path in common.RAW.rglob("*"):
            if path.is_file() and not path.name.startswith("."):
                files.append(path)
        return files

    # -- 分类 ---------------------------------------------------------------

    def _classify(self, file: Path) -> Optional[str]:
        rel = file.relative_to(common.RAW)
        top = rel.parts[0] if rel.parts else ""
        if top in KNOWN_CATEGORIES:
            return top
        # 目录缺失时按扩展名兜底
        return common.CATEGORY_BY_EXT.get(file.suffix.lower())

    def _parse_status(self, file: Path, category: str) -> str:
        if any(k in file.name for k in BACKUP_KEYWORDS):
            return "backup"
        if file.suffix.lower() in BINARY_EXTS:
            return "binary"
        if file.suffix.lower() in TEXT_EXTS:
            return "text"
        return "unknown"

    # -- 登记 ---------------------------------------------------------------

    def _register_one(self, file: Path, category: str) -> ReindexResult:
        rel_path = common.rel_posix(file)
        digest = common.sha256_of(file)
        existing = self._by_path.get(rel_path)
        parse_status = self._parse_status(file, category)

        # 已登记且哈希一致：去重跳过；顺带补齐旧记录缺失的 parse_status 等字段
        if existing and existing.get("sha256") == digest:
            if not existing.get("parse_status"):
                existing["parse_status"] = parse_status
            return ReindexResult(existing["source_id"], rel_path, category, "skipped-duplicate", parse_status)

        if existing:
            # 同路径内容变更：更新哈希与时间，保留原 source_id
            existing["sha256"] = digest
            existing["imported_at"] = common.now_iso()
            existing["parse_status"] = parse_status
            existing["size_bytes"] = file.stat().st_size
            common.append_log("reindex-changed", rel_path, "raw 物料内容变更，刷新登记", "raw_reindex", existing["source_id"])
            return ReindexResult(existing["source_id"], rel_path, category, "changed", parse_status)

        prefix = common.CATEGORY_PREFIX[category]
        raw_id = common.next_id(prefix, self._allocated)
        source_id = f"SRC-{raw_id}"
        self._allocated.append(source_id)
        source_page = self._write_source_page(source_id, file, category, digest, parse_status)

        if not self.dry_run:
            self.manifest["sources"].append(
                {
                    "source_id": source_id,
                    "original_name": file.name,
                    "category": category,
                    "raw_path": rel_path,
                    "sha256": digest,
                    "size_bytes": file.stat().st_size,
                    "imported_at": common.now_iso(),
                    "ingest_version": "raw_reindex.py v0.1",
                    "source_page": common.rel_posix(source_page),
                    "parse_status": parse_status,
                    "status": "active",
                    "notes": self._notes(parse_status),
                }
            )
            common.append_log("reindex", rel_path, "raw 既有物料补登记", "raw_reindex", source_id)

        return ReindexResult(source_id, rel_path, category, "registered", parse_status)

    def _write_source_page(
        self, source_id: str, file: Path, category: str, digest: str, parse_status: str
    ) -> Path:
        """生成溯源占位页；不改动 raw，摘要留待 LLM 抽取。"""
        page = common.WIKI / "sources" / f"{source_id}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        rel_raw = common.rel_posix(file)

        status_hint = {
            "text": "文本物料：可由 wiki_generator 抽取摘要与要点。",
            "binary": "二进制物料：待接入 PDF / PPTX 解析器后再抽取。",
            "backup": "题库备份：仅作溯源留存，不逐题派生卡片。",
            "unknown": "未知格式：人工确认分类后处理。",
        }[parse_status]

        content = (
            "---\n"
            f"source_id: {source_id}\n"
            f"original_name: {file.name}\n"
            f"category: {category}\n"
            f"parse_status: {parse_status}\n"
            f"imported_at: {common.now_iso()}\n"
            "status: active\n"
            "---\n\n"
            f"# 来源摘要：{file.name}\n\n"
            f"- 原始文件：`{rel_raw}`\n"
            f"- 分类：{category}\n"
            f"- 解析状态：{parse_status}\n"
            f"- 哈希：`{digest}`\n\n"
            f"> {status_hint}\n\n"
            "## 内容摘要\n（待 LLM 补全）\n\n"
            "## 提取要点\n- （待补）\n"
        )
        page.write_text(content, encoding="utf-8")
        return page

    @staticmethod
    def _notes(parse_status: str) -> str:
        return {
            "binary": "二进制，待解析器",
            "backup": "备份留存，不派生",
            "text": "",
            "unknown": "格式待确认",
        }.get(parse_status, "")

    def _unknown(self, file: Path) -> ReindexResult:
        common.append_log("reindex-skip", file.name, "无法判定分类", "raw_reindex", "unknown")
        return ReindexResult("", common.rel_posix(file), "", "unknown-category", "unknown")


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft raw 既有物料补登记")
    parser.add_argument("--dry-run", action="store_true", help="只预览不写盘")
    parser.add_argument("--category", help="只处理指定分类：textbooks/question-bank/slides/assets")
    args = parser.parse_args()

    pipeline = RawReindex(category_filter=args.category, dry_run=args.dry_run)
    results = pipeline.run()

    counts: Dict[str, int] = {}
    for r in results:
        counts[r.action] = counts.get(r.action, 0) + 1
        print(f"[{r.action:18s}] {r.source_id or '-':14s} {r.parse_status:8s} {r.raw_path}")

    print(f"\n合计 {len(results)} 个物料：{counts}（dry_run={args.dry_run}）")


if __name__ == "__main__":
    main()

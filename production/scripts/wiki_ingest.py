"""阶段①：inbox → raw 固化 + 来源登记。

职责（遵守 AGENTS.md 第 3 节 Ingest 规则）：
- 扫描 ``inbox/`` 中的原始物料；
- 按扩展名归类到 ``raw/<分类>/``，入库后原文冻结、只读；
- SHA-256 去重：哈希一致跳过，不同则视为新版本；
- 登记 ``manifests/source-manifest.json``，生成 ``wiki/sources/`` 摘要占位页；
- 全过程追加 ``wiki/log.md``。

用法：
    python scripts/wiki_ingest.py                # 处理 inbox 全部未入库文件
    python scripts/wiki_ingest.py --dry-run      # 只打印将落库的文件，不写盘
"""

from __future__ import annotations

import argparse
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from wiki_generator import build_generator


@dataclass
class IngestResult:
    """单个物料的落库结果。"""

    source_id: str
    original_name: str
    category: str
    raw_path: Path
    sha256: str
    action: str  # added | skipped-duplicate | archived-version


class IngestPipeline:
    """收件箱落库流水线：分类 → 去重 → 固化 → 登记 → 溯源页。"""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.manifest: Dict[str, Any] = common.load_json(common.SOURCE_MANIFEST)
        self.manifest.setdefault("sources", [])
        # LLM 生成器：未配置时自动降级为占位，不阻断落库
        self.gen = build_generator()
        # 本批已分配的 source_id（dry-run 不写盘，但仍占号，避免同批重号）
        self._allocated: List[str] = []

    # -- 主流程 -------------------------------------------------------------

    def run(self) -> List[IngestResult]:
        results: List[IngestResult] = []
        for file in self._iter_inbox():
            category = self._category_of(file)
            if category is None:
                common.append_log("skip", file.name, "未识别扩展名", "wiki_ingest", "不入库")
                continue
            result = self._ingest_one(file, category)
            if result is not None:
                results.append(result)
        if not self.dry_run:
            common.save_json(common.SOURCE_MANIFEST, self.manifest)
        return results

    @staticmethod
    def _iter_inbox():
        """递归扫描 inbox：物料按主题分目录存放，只扫顶层会漏掉整批子目录。"""
        for path in sorted(common.INBOX.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            yield path

    # -- 单文件处理 ---------------------------------------------------------

    def _category_of(self, file: Path) -> Optional[str]:
        return common.CATEGORY_BY_EXT.get(file.suffix.lower())

    def _ingest_one(self, file: Path, category: str) -> Optional[IngestResult]:
        digest = common.sha256_of(file)
        existing = self._find_by_hash(digest)

        # 哈希一致：去重跳过
        if existing is not None:
            common.append_log(
                "skip-duplicate", file.name, "哈希与既有来源一致", "wiki_ingest", existing["source_id"]
            )
            return IngestResult(
                source_id=existing["source_id"],
                original_name=file.name,
                category=category,
                raw_path=common.ROOT / existing["raw_path"],
                sha256=digest,
                action="skipped-duplicate",
            )

        prefix = common.CATEGORY_PREFIX[category]
        existing_ids = [s["source_id"] for s in self.manifest["sources"]] + self._allocated
        raw_id = common.next_id(prefix, existing_ids)
        source_id = f"SRC-{raw_id}"
        self._allocated.append(source_id)
        target = self._target_path(file, category)

        # 同名旧条目（active）或同名文件哈希不同 → 视为新版本，旧版需归档。
        # 判定按 raw 相对路径，而非裸文件名：不同子目录下的同名文件是两份不同物料。
        rel_target = common.rel_posix(target)
        old = self._find_by_raw_path(rel_target)
        will_archive = old is not None or (
            target.exists() and common.sha256_of(target) != digest
        )

        if not self.dry_run:
            if will_archive:
                self._archive_old(target, old, source_id, category)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            raw_text = common.source_text({"raw_path": rel_target})
            source_page = self._write_source_page(source_id, file, category, digest, raw_text, target)
            self._extract_and_write_entities(source_id, raw_text)
            self._register(source_id, file.name, category, target, digest, source_page)
            common.append_log("ingest", file.name, "收件箱落库固化", "wiki_ingest", source_id)
        else:
            source_page = Path()

        return IngestResult(
            source_id=source_id,
            original_name=file.name,
            category=category,
            raw_path=target,
            sha256=digest,
            action="archived-version" if will_archive else "added",
        )

    def _target_path(self, file: Path, category: str) -> Path:
        """raw 落点：保留 inbox 子目录层级，天然隔离不同目录下的同名物料。"""
        rel = file.relative_to(common.INBOX)
        return common.RAW / category / rel

    # -- 内部工具 -----------------------------------------------------------

    def _find_by_hash(self, digest: str) -> Optional[Dict[str, Any]]:
        for item in self.manifest["sources"]:
            if item.get("sha256") == digest:
                return item
        return None

    def _find_by_raw_path(self, rel_path: str) -> Optional[Dict[str, Any]]:
        """按 raw 相对路径找仍 active 的旧条目（已归档的不再参与替代判定）。"""
        for item in self.manifest["sources"]:
            if item.get("raw_path") == rel_path and item.get("status") != "archived":
                return item
        return None

    def _archive_old(
        self, target: Path, old: Optional[Dict[str, Any]], new_id: str, category: str
    ) -> None:
        """把旧版本 raw 文件移入 ``_archive/``，并把旧清单条目标记为 archived。

        仅在非 dry-run 写盘分支调用；raw 旧文件冻结留存，不删除。
        """
        archive_dir = common.ARCHIVE / "raw" / category
        archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = common.today()
        archived = archive_dir / f"{target.stem}-{stamp}{target.suffix}"
        if target.exists():
            shutil.move(str(target), str(archived))
        if old is not None:
            old["status"] = "archived"
            old["superseded_by"] = new_id
            old["archived_at"] = common.now_iso()
        old_id = old["source_id"] if old else "孤儿文件"
        common.append_log(
            "archive", target.name, "同名新版本替代，旧版归档",
            "wiki_ingest", f"{new_id} ← {old_id} → {common.rel_posix(archived)}",
        )

    def _write_source_page(
        self, source_id: str, file: Path, category: str, digest: str, raw_text: str,
        target: Optional[Path] = None,
    ) -> Path:
        """生成 wiki/sources/ 溯源页；有 LLM 结果则回填摘要，否则保留占位。"""
        page = common.WIKI / "sources" / f"{source_id}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        rel_raw = common.rel_posix(target) if target is not None else f"raw/{category}/{file.name}"

        if category == "assets":
            # 图片/图示素材无文本可摘要：固定说明，不写「待补」占位，避免进入 RAG 噪声与 Lint WARN。
            summary = "图示/图片素材，无文本摘要；由业务卡片「素材引用」段挂载到板书 asset 元素。"
            points = ["素材被相关业务卡片引用，不单独派生知识卡片"]
        elif raw_text:
            result = self.gen.summarize_source(
                raw_text, {"original_name": file.name, "category": category}
            )
            summary, points = "（待 LLM 补全）", ["（待补）"]
            if isinstance(result, dict):
                summary = result.get("summary") or summary
                pts = result.get("points") or []
                if isinstance(pts, list) and pts:
                    points = [str(p) for p in pts]
        else:
            summary, points = "（待 LLM 补全）", ["（待补）"]

        points_md = "\n".join(f"- {p}" for p in points)
        content = (
            "---\n"
            f"source_id: {source_id}\n"
            f"original_name: {file.name}\n"
            f"category: {category}\n"
            f"imported_at: {common.now_iso()}\n"
            "status: active\n"
            "---\n\n"
            f"# 来源摘要：{file.name}\n\n"
            f"- 原始文件：`{rel_raw}`\n"
            f"- 分类：{category}\n"
            f"- 哈希：`{digest}`\n\n"
            f"## 内容摘要\n{summary}\n\n"
            f"## 提取要点\n{points_md}\n"
        )
        page.write_text(content, encoding="utf-8")
        return page

    def backfill_summaries(self, limit: Optional[int] = None) -> List[Dict[str, str]]:
        """为「有可读文本但仍是占位」的来源页补 LLM 摘要。

        占位页不进 RAG（见 ``rag_retriever._is_placeholder_page``），补全后才能参与检索。
        raw 物料只读，这里仅重写 ``wiki/sources/`` 页面。
        """
        done: List[Dict[str, str]] = []
        for item in self.manifest["sources"]:
            if limit is not None and len(done) >= limit:
                break
            if item.get("status") != "active":
                continue
            page = common.ROOT / item.get("source_page", "")
            if not page.is_file():
                continue
            existing = page.read_text(encoding="utf-8")
            if "（待 LLM 补全）" not in existing:
                continue
            raw_text = common.source_text(item)
            if not raw_text.strip():
                continue
            if self.dry_run:
                done.append({"source_id": item["source_id"], "action": "would-summarize"})
                continue
            result = self.gen.summarize_source(
                raw_text,
                {"original_name": item["original_name"], "category": item.get("category", "")},
            )
            if not isinstance(result, dict):
                done.append({"source_id": item["source_id"], "action": "llm-unavailable"})
                continue
            page.write_text(
                self._render_source_page(
                    item["source_id"], item["original_name"], item.get("category", ""),
                    item.get("sha256", ""), item.get("raw_path", ""), result,
                ),
                encoding="utf-8",
            )
            common.append_log(
                "summarize", item["original_name"], "占位来源页回填 LLM 摘要",
                "wiki_ingest --summarize", item["source_id"],
            )
            done.append({"source_id": item["source_id"], "action": "summarized"})
        return done

    def prune_empty_source_pages(self, limit: Optional[int] = None) -> List[Dict[str, str]]:
        """删除「无任何可读文本、只能停在占位」的来源页。

        解析为空（图片型 PDF、扫描件）的物料永远补不出摘要，页面只是占位噪声。
        溯源不丢：manifest 保留 ``raw_path`` 与 ``sha256``，仅清空 ``source_page`` 并备注原因。
        """
        done: List[Dict[str, str]] = []
        for item in self.manifest["sources"]:
            if limit is not None and len(done) >= limit:
                break
            if item.get("status") != "active" or not item.get("source_page"):
                continue
            page = common.ROOT / item["source_page"]
            if not page.is_file():
                continue
            if "（待 LLM 补全）" not in page.read_text(encoding="utf-8"):
                continue
            if common.source_text(item).strip():
                continue
            if not self.dry_run:
                page.unlink()
                item["source_page"] = ""
                item["notes"] = "无文本内容（解析为空/图片型物料），不生成溯源页；凭 raw_path 与 sha256 溯源"
                common.append_log(
                    "prune-page", item["original_name"], "无文本占位页删除",
                    "wiki_ingest --prune-empty-pages", item["source_id"],
                )
            done.append({"source_id": item["source_id"], "action": "pruned" if not self.dry_run else "would-prune"})
        if done and not self.dry_run:
            common.save_json(common.SOURCE_MANIFEST, self.manifest)
        return done

    @staticmethod
    def _render_source_page(
        source_id: str, name: str, category: str, digest: str, rel_raw: str,
        result: Dict[str, Any],
    ) -> str:
        """按来源页模板渲染正文（摘要 + 提取要点）。"""
        summary = result.get("summary") or "（待 LLM 补全）"
        pts = result.get("points") or []
        points = [str(p) for p in pts] if isinstance(pts, list) and pts else ["（待补）"]
        points_md = "\n".join(f"- {p}" for p in points)
        return (
            "---\n"
            f"source_id: {source_id}\n"
            f"original_name: {name}\n"
            f"category: {category}\n"
            f"imported_at: {common.now_iso()}\n"
            "status: active\n"
            "---\n\n"
            f"# 来源摘要：{name}\n\n"
            f"- 原始文件：`{rel_raw}`\n"
            f"- 分类：{category}\n"
            f"- 哈希：`{digest}`\n\n"
            f"## 内容摘要\n{summary}\n\n"
            f"## 提取要点\n{points_md}\n"
        )

    def _extract_and_write_entities(self, source_id: str, raw_text: str) -> None:
        """抽取实体口径并写入 wiki/entities/；无文本或无 LLM 时跳过。"""
        if not raw_text:
            return
        entities = self.gen.extract_entities(raw_text)
        if not isinstance(entities, list):
            return
        ent_dir = common.WIKI / "entities"
        ent_dir.mkdir(parents=True, exist_ok=True)
        for idx, ent in enumerate(entities, start=1):
            if not isinstance(ent, dict) or not ent.get("name"):
                continue
            slug = "".join(ch if ch.isalnum() else "-" for ch in str(ent["name"]).lower()).strip("-")[:40]
            ent_path = ent_dir / f"{source_id}-{idx:02d}-{slug}.md"
            params = ent.get("params") or []
            params_md = "\n".join(
                f"| {p.get('item', '')} | {p.get('value', '')} | {p.get('note', '')} |"
                for p in params
                if isinstance(p, dict)
            ) or "| （无硬参数） | | |"
            ent_path.write_text(
                "---\n"
                f"entity_name: {ent['name']}\n"
                f"source_id: {source_id}\n"
                f"created: {common.today()}\n"
                "status: stable\n"
                "---\n\n"
                f"# {ent['name']}\n\n"
                f"## 定义\n{ent.get('definition', '（待补）')}\n\n"
                "## 关键参数 / 口径\n"
                "| 项目 | 取值 | 依据/版本 |\n| --- | --- | --- |\n"
                f"{params_md}\n",
                encoding="utf-8",
            )

    def _register(
        self,
        source_id: str,
        original_name: str,
        category: str,
        raw_path: Path,
        digest: str,
        source_page: Path,
    ) -> None:
        self.manifest["sources"].append(
            {
                "source_id": source_id,
                "original_name": original_name,
                "category": category,
                "raw_path": common.rel_posix(raw_path),
                "sha256": digest,
                "imported_at": common.now_iso(),
                "ingest_version": "wiki_ingest.py v0.1",
                "source_page": common.rel_posix(source_page),
                "status": "active",
                "notes": "",
            }
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 阶段①：inbox 落库固化")
    parser.add_argument("--dry-run", action="store_true", help="只演练不写盘")
    parser.add_argument(
        "--summarize", action="store_true",
        help="只做摘要回填：给有可读文本但仍是占位的来源页补 LLM 摘要，不扫 inbox",
    )
    parser.add_argument("--limit", type=int, default=None, help="摘要回填的最大条数（控 LLM 开销）")
    parser.add_argument(
        "--prune-empty-pages", action="store_true",
        help="删除无任何可读文本（解析为空）的来源占位页，manifest 保留 raw_path 与哈希",
    )
    args = parser.parse_args()

    pipeline = IngestPipeline(dry_run=args.dry_run)
    if args.prune_empty_pages:
        rows = pipeline.prune_empty_source_pages(limit=args.limit)
        for row in rows:
            print(f"[{row['action']:12s}] {row['source_id']}")
        print(f"共清理 {len(rows)} 个占位页（dry_run={args.dry_run}）")
        return
    if args.summarize:
        rows = pipeline.backfill_summaries(limit=args.limit)
        for row in rows:
            print(f"[{row['action']:18s}] {row['source_id']}")
        print(f"共处理 {len(rows)} 个来源页（dry_run={args.dry_run}）")
        return

    results = pipeline.run()
    for r in results:
        print(f"[{r.action:18s}] {r.source_id}  {r.original_name}  →  {r.raw_path}")
    print(f"共处理 {len(results)} 个物料（dry_run={args.dry_run}）")


if __name__ == "__main__":
    main()

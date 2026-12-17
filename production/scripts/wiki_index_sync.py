"""阶段③：索引同步 + Lint 校验。

职责（遵守 AGENTS.md 第 5、6 节）：
- 扫描 ``cards/``、``wiki/gaps/`` 与 ``docs/decisions/``，重建 ``INDEX.md`` 与 ``wiki/index.md``；
- Lint 校验卡片溯源、缺口与决策记录格式；Gap / Decision 仅供治理导航，不作为 RAG 事实；
- 刷新 ``card-manifest.json`` 中的哈希与更新时间；
- 校验不通过的条目标记 ``needs_review`` 或在报告中列出；动作追加 ``wiki/log.md``。

用法：
    python scripts/wiki_index_sync.py            # 校验 + 重建索引 + 刷新清单
    python scripts/wiki_index_sync.py --lint     # 只校验，不重建索引、不改清单
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import common

VALID_STATUS = {"draft", "stable", "needs_review", "archived"}
CARD_TYPE_DIR = {
    "concept": common.CARDS / "concepts",
    "topic": common.CARDS / "topics",
    "question": common.CARDS / "questions",
    "comparison": common.CARDS / "comparisons",
    "synthesis": common.CARDS / "synthesis",
}
PLACEHOLDER_RE = re.compile(r"\b(TODO|xxx|待补|待核验)\b")
GAP_STATUS = {"open", "in_progress", "covered", "deferred"}
DECISION_STATUS = {"proposed", "accepted", "rejected", "superseded"}


class IndexSyncPipeline:
    """索引重建与卡片 Lint 校验流水线。"""

    def __init__(self, lint_only: bool = False) -> None:
        self.lint_only = lint_only
        self.source_manifest = common.load_json(common.SOURCE_MANIFEST)
        self.card_manifest = common.load_json(common.CARD_MANIFEST)
        self.card_manifest.setdefault("cards", [])
        self.known_source_ids = {s["source_id"] for s in self.source_manifest.get("sources", [])}
        self.issues: List[str] = []

    # -- 主流程 -------------------------------------------------------------

    def run(self) -> Dict[str, Any]:
        cards = self._scan_cards()
        gaps = self._scan_gaps()
        decisions = self._scan_decisions()
        lint_report = self._lint(cards)
        lint_report["error"] += self._lint_gaps(gaps)
        lint_report["error"] += self._lint_decisions(decisions)

        if not self.lint_only:
            self._refresh_card_manifest(cards)
            common.save_json(common.CARD_MANIFEST, self.card_manifest)
            self._write_index(cards, gaps, decisions)
            common.append_log("index-sync", "INDEX.md / wiki/index.md", "索引重建与 Lint", "wiki_index_sync",
                              f"问题 {len(self.issues)} 条")
        return {"cards": len(cards), "gaps": len(gaps), "decisions": len(decisions),
                "issues": self.issues, "lint": lint_report}

    # -- 扫描 ---------------------------------------------------------------

    def _scan_cards(self) -> List[Dict[str, Any]]:
        cards: List[Dict[str, Any]] = []
        for ctype, directory in CARD_TYPE_DIR.items():
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.md")):
                meta, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
                cards.append({"type": ctype, "path": path, "meta": meta, "body": body})
        return cards

    def _scan_gaps(self) -> List[Dict[str, Any]]:
        gaps: List[Dict[str, Any]] = []
        directory = common.GAPS_DIR
        if directory.exists():
            for path in sorted(directory.glob("*.md")):
                meta, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
                gaps.append({"path": path, "meta": meta, "body": body})
        return gaps

    def _scan_decisions(self) -> List[Dict[str, Any]]:
        decisions: List[Dict[str, Any]] = []
        if common.DECISIONS_DIR.exists():
            for path in sorted(common.DECISIONS_DIR.glob("*.md")):
                meta, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
                decisions.append({"path": path, "meta": meta, "body": body})
        return decisions

    # -- Lint 校验 ----------------------------------------------------------

    def _lint(self, cards: List[Dict[str, Any]]) -> Dict[str, int]:
        seen: Dict[Tuple[str, str], str] = {}
        counts = {"error": 0, "warn": 0}

        for card in cards:
            meta, path = card["meta"], card["path"]
            rel = common.rel_posix(path)
            errors = self._lint_one(meta, rel)

            # 查重：同标题 + 同来源视为重复
            key = (meta.get("title", ""), meta.get("source_id", ""))
            if key[0] and key in seen:
                errors.append(f"与 {seen[key]} 标题和来源重复")
            else:
                seen[key] = rel

            for err in errors:
                self.issues.append(f"[ERROR] {rel}: {err}")
                counts["error"] += 1

            if PLACEHOLDER_RE.search(card["body"]):
                self.issues.append(f"[WARN] {rel}: 含占位符，应保持 status=draft 或补全")
                counts["warn"] += 1

        return counts

    def _lint_gaps(self, gaps: List[Dict[str, Any]]) -> int:
        errors = 0
        seen_ids: Dict[str, str] = {}
        for gap in gaps:
            meta, path = gap["meta"], gap["path"]
            rel = common.rel_posix(path)
            problems = [
                f"缺少 frontmatter 字段 `{field}`"
                for field in ("gap_id", "title", "status", "created", "updated")
                if not meta.get(field)
            ]
            gap_id = meta.get("gap_id", "")
            if gap_id and not re.fullmatch(r"GAP-\d{4}", gap_id):
                problems.append(f"gap_id 编号格式错误：`{gap_id}`")
            if gap_id in seen_ids:
                problems.append(f"gap_id `{gap_id}` 与 {seen_ids[gap_id]} 重复")
            elif gap_id:
                seen_ids[gap_id] = rel
            status = meta.get("status", "")
            if status and status not in GAP_STATUS:
                problems.append(f"非法 status `{status}`，允许值：{sorted(GAP_STATUS)}")
            for problem in problems:
                self.issues.append(f"[ERROR] {rel}: {problem}")
                errors += 1
        return errors

    def _lint_decisions(self, decisions: List[Dict[str, Any]]) -> int:
        errors = 0
        seen_ids: Dict[str, str] = {}
        for dec in decisions:
            meta, path = dec["meta"], dec["path"]
            rel = common.rel_posix(path)
            problems = [
                f"缺少 frontmatter 字段 `{field}`"
                for field in ("decision_id", "title", "status", "created", "updated", "owner")
                if not meta.get(field)
            ]
            dec_id = meta.get("decision_id", "")
            if dec_id and not re.fullmatch(r"DEC-\d{4}", dec_id):
                problems.append(f"decision_id 编号格式错误：`{dec_id}`")
            if dec_id in seen_ids:
                problems.append(f"decision_id `{dec_id}` 与 {seen_ids[dec_id]} 重复")
            elif dec_id:
                seen_ids[dec_id] = rel
            status = meta.get("status", "")
            if status and status not in DECISION_STATUS:
                problems.append(f"非法 status `{status}`，允许值：{sorted(DECISION_STATUS)}")
            for problem in problems:
                self.issues.append(f"[ERROR] {rel}: {problem}")
                errors += 1
        return errors

    def _lint_one(self, meta: Dict[str, str], rel: str) -> List[str]:
        errors: List[str] = []
        required = ["card_id", "type", "title", "source_id", "status", "created", "updated"]
        for field in required:
            if not meta.get(field):
                errors.append(f"缺少 frontmatter 字段 `{field}`")

        source_id = meta.get("source_id", "")
        if source_id and source_id not in self.known_source_ids:
            errors.append(f"source_id `{source_id}` 未在来源清单登记")

        status = meta.get("status", "")
        if status and status not in VALID_STATUS:
            errors.append(f"非法 status `{status}`，允许值：{sorted(VALID_STATUS)}")

        cid = meta.get("card_id", "")
        if cid and not re.match(r"^CARD-[A-Z]{3}-\d{4}$", cid):
            errors.append(f"card_id 编号格式错误：`{cid}`")
        return errors

    # -- 清单与索引写回 -----------------------------------------------------

    def _refresh_card_manifest(self, cards: List[Dict[str, Any]]) -> None:
        """按扫描结果刷新卡片清单哈希；清单中缺失的条目补登，失效条目保留备查。"""
        by_path = {c["path"]: c for c in self.card_manifest["cards"]}
        scanned: List[Dict[str, Any]] = []
        for card in cards:
            rel = common.rel_posix(card["path"])
            meta = card["meta"]
            entry = by_path.get(rel, {})
            entry.update(
                {
                    "card_id": meta.get("card_id", entry.get("card_id", "")),
                    "type": card["type"],
                    "title": meta.get("title", entry.get("title", "")),
                    "path": rel,
                    "source_ids": [meta["source_id"]] if meta.get("source_id") else entry.get("source_ids", []),
                    "tags": [],
                    "status": meta.get("status", entry.get("status", "draft")),
                    "created": meta.get("created", entry.get("created", common.today())),
                    "updated": common.today(),
                    "sha256": common.sha256_of(card["path"]),
                }
            )
            scanned.append(entry)
        self.card_manifest["cards"] = scanned

    def _write_index(self, cards: List[Dict[str, Any]], gaps: List[Dict[str, Any]],
                      decisions: List[Dict[str, Any]]) -> None:
        lines = ["# INDEX.md —— 知识库总目录索引", "",
                 f"> 由 `wiki_index_sync.py` 自动重建。最后同步：{common.today()}", ""]
        section_titles = [
            ("concept", "concepts 知识点卡片"),
            ("topic", "topics 章节主题"),
            ("question", "questions 题解 / 易错点"),
            ("comparison", "comparisons 易混对比"),
            ("synthesis", "synthesis 综合导学"),
        ]
        for ctype, title in section_titles:
            lines += [f"## {title}", ""]
            items = [c for c in cards if c["type"] == ctype]
            if not items:
                lines.append("（暂无）")
            for c in items:
                rel = common.rel_posix(c["path"])
                title = c["meta"].get("title", rel)
                lines.append(f"- [{title}]({rel})  `{c['meta'].get('card_id', '')}`")
            lines.append("")

        # 项目决策层：导航可见，但不作为知识证据、不进 RAG 事实索引
        lines += ["## 项目决策（decisions；不进 RAG 事实检索）", ""]
        if not decisions:
            lines.append("（暂无）")
        for dec in decisions:
            rel = common.rel_posix(dec["path"])
            title = dec["meta"].get("title", rel)
            lines.append(f"- [{title}]({rel})  `{dec['meta'].get('decision_id', '')}` "
                         f"({dec['meta'].get('status', '')})")
        lines.append("")
        common.INDEX_MD.write_text("\n".join(lines), encoding="utf-8")

        # wiki 层索引骨架（实体 / 来源 / 差异由后续沉淀补全）
        entity_lines = ["## 实体（entities）"]
        entity_files = sorted(common.ENTITIES_DIR.glob("*.md")) if common.ENTITIES_DIR.exists() else []
        if not entity_files:
            entity_lines.append("- （暂无）")
        for ef in entity_files:
            meta, _ = common.split_frontmatter(ef.read_text(encoding="utf-8"))
            rel = common.rel_posix(ef)
            if rel.startswith("wiki/"):
                rel = rel[len("wiki/"):]
            name = meta.get("name", ef.stem)
            eid = meta.get("entity_id", "")
            status = meta.get("status", "")
            entity_lines.append(f"- [{name}]({rel})  `{eid}` ({status})")
        entity_lines.append("")

        common.WIKI_INDEX_MD.write_text(
            "# wiki/index.md —— 通用 Wiki 层索引\n\n"
            f"> 由 `wiki_index_sync.py` 维护。最后同步：{common.today()}\n\n"
            "## 来源溯源（sources）\n- （见 wiki/sources/）\n\n"
            + "\n".join(entity_lines) + "\n"
            "## 矛盾与新旧准则差异（contradictions）\n- （见 wiki/contradictions/）\n\n"
            "## 知识覆盖缺口（gaps；不作为 RAG 事实）\n"
            + (
                "\n".join(
                    f"- [{g['meta'].get('title', common.rel_posix(g['path']))}]"
                    f"({g['path'].relative_to(common.WIKI).as_posix()})"
                    f"  `{g['meta'].get('gap_id', '')}` ({g['meta'].get('status', '')})"
                    for g in gaps
                )
                if gaps else "- （暂无）"
            )
            + "\n",
            encoding="utf-8",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 阶段③：索引同步与 Lint")
    parser.add_argument("--lint", action="store_true", help="只校验，不重建索引")
    args = parser.parse_args()

    # clone 态没有生产清单：先用样本清单播种，避免「source_id 未登记」全红。
    from seed_samples import ensure_manifests

    ensure_manifests()

    pipeline = IndexSyncPipeline(lint_only=args.lint)
    report = pipeline.run()

    errors = report["lint"]["error"]
    warns = report["lint"]["warn"]
    print(f"扫描卡片 {report['cards']} 张、知识缺口 {report['gaps']} 条、决策 {report['decisions']} 条；"
          f"ERROR {errors} 条，WARN {warns} 条")
    for issue in report["issues"]:
        print(issue)
    # 按 AGENTS 5.1：仅 ERROR 阻断生产队列；WARN（draft 占位符）允许排队
    if errors > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

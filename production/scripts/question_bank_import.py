"""题库 JSON → 题解卡片派生器。

只处理 ``source-manifest.json`` 中已登记、``parse_status=text`` 的分科目题库 JSON；
``backup`` 备份文件与二进制 PDF 不参与派生。严格遵守 AGENTS：卡片回指 ``source_id``，
不改写 raw 题库原文。

两种聚合模式：
- ``chapter``（默认）：按「科目 × 章节」聚合一张题集卡，列出题号 / 题型 / 题干摘要 / 答案，
  避免上万题逐个成卡导致卡片爆炸；完整解析仍留存 raw JSON。
- ``question``：单题一卡，受 ``--limit`` 限量，便于抽检与精修。

用法：
    python scripts/question_bank_import.py --dry-run
    python scripts/question_bank_import.py --mode chapter
    python scripts/question_bank_import.py --mode question --limit 50
    python scripts/question_bank_import.py --subject 税法
"""

from __future__ import annotations

import argparse
import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import common


class QuestionBankImport:
    """题库结构化导入：JSON 题目 → cards/questions/ 题解卡片。"""

    def __init__(
        self,
        mode: str = "chapter",
        limit: Optional[int] = None,
        subject: Optional[str] = None,
        dry_run: bool = False,
    ) -> None:
        self.mode = mode
        self.limit = limit
        self.subject = subject
        self.dry_run = dry_run
        self.source_manifest = common.load_json(common.SOURCE_MANIFEST)
        self.card_manifest = common.load_json(common.CARD_MANIFEST)
        self.card_manifest.setdefault("cards", [])
        self._allocated: List[str] = [c["card_id"] for c in self.card_manifest["cards"]]
        self._existing_qids = {
            qid for c in self.card_manifest["cards"] for qid in c.get("question_ids", [])
        }

    # -- 主流程 -------------------------------------------------------------

    def run(self) -> Dict[str, int]:
        stats = {"sources": 0, "questions": 0, "cards": 0, "skipped": 0}
        for source in self._question_sources():
            stats["sources"] += 1
            questions = list(self._iter_questions(source))
            stats["questions"] += len(questions)
            if self.mode == "question":
                stats["cards"] += self._import_questions(source, questions)
            else:
                stats["cards"] += self._import_chapters(source, questions)
        if not self.dry_run:
            common.save_json(common.CARD_MANIFEST, self.card_manifest)
        return stats

    def _question_sources(self) -> List[Dict[str, Any]]:
        """筛选可派生的分科目题库 JSON：text 状态、非 backup、扩展名 .json。"""
        out: List[Dict[str, Any]] = []
        for s in self.source_manifest.get("sources", []):
            if s.get("parse_status") == "backup":
                continue
            if not s["raw_path"].endswith(".json"):
                continue
            if self.subject and self.subject not in s["original_name"]:
                continue
            out.append(s)
        return out

    @staticmethod
    def _iter_questions(source: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        path = common.ROOT / source["raw_path"]
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data.get("questions", []):
            q = item.get("data") or {}
            if q.get("status", "有效") != "有效":
                continue
            # 无答案题不派生：客观题若选项带 correct 可恢复答案，予以保留；
            # 主观题（计算分析/综合等）答案为空或“见解析”且无正确项，无依据不可臆造，剔除。
            ans = (q.get("answer") or "").strip()
            choice = q.get("type", "") in ("单选题", "多选题")
            has_correct = any(o.get("correct") for o in (q.get("options") or []) if isinstance(o, dict))
            if ans in ("", "见解析", "待解析") and not (choice and has_correct):
                continue
            yield q

    # -- 章节聚合模式 -------------------------------------------------------

    def _import_chapters(self, source: Dict[str, Any], questions: List[Dict[str, Any]]) -> int:
        groups: "OrderedDict[tuple[str, str], List[Dict[str, Any]]]" = OrderedDict()
        for q in questions:
            key = (q.get("subject", ""), q.get("chapter", "未章节"))
            groups.setdefault(key, []).append(q)

        cards = 0
        for (subject, chapter), items in groups.items():
            question_ids = [q["id"] for q in items if q.get("id")]
            if self._already_has(question_ids):
                continue
            card_id = self._next_card_id()
            title = f"{subject}·{chapter} 题集"
            slug = self._slug(f"{subject} {chapter}")
            body = self._render_chapter_card(source, card_id, title, subject, chapter, items)
            path = self._write_card(card_id, slug, body, source, question_ids, tags=[subject, chapter])
            cards += 1
            self._register(card_id, title, path, source["source_id"], question_ids, [subject, chapter])
        return cards

    # -- 单题模式 -----------------------------------------------------------

    def _import_questions(self, source: Dict[str, Any], questions: List[Dict[str, Any]]) -> int:
        cards = 0
        taken = 0
        for q in questions:
            if self.limit is not None and taken >= self.limit:
                break
            qid = q.get("id")
            if qid and qid in self._existing_qids:
                continue
            card_id = self._next_card_id()
            title = self._question_title(q)
            slug = qid[:8] if qid else self._slug(title)
            body = self._render_question_card(source, card_id, q)
            path = self._write_card(card_id, slug, body, source, [qid], tags=[q.get("subject", ""), q.get("type", "")])
            cards += 1
            taken += 1
            self._register(card_id, title, path, source["source_id"], [qid], [q.get("subject", ""), q.get("type", "")])
        return cards

    # -- 渲染 ---------------------------------------------------------------

    def _render_chapter_card(
        self,
        source: Dict[str, Any],
        card_id: str,
        title: str,
        subject: str,
        chapter: str,
        items: List[Dict[str, Any]],
    ) -> str:
        rows = []
        for idx, q in enumerate(items, start=1):
            stem = (q.get("stem") or "").replace("\n", " ").strip()
            stem = stem[:60] + ("…" if len(stem) > 60 else "")
            rows.append(f"| {idx} | {q.get('type', '')} | {stem} | {q.get('answer', '')} |")
        table = "\n".join(rows) or "| - | - | （无题目） | - |"
        return (
            "---\n"
            f"card_id: {card_id}\n"
            "type: question\n"
            f"title: {title}\n"
            f"source_id: {source['source_id']}\n"
            f"tags: [{subject}, {chapter}]\n"
            "status: draft\n"
            f"created: {common.today()}\n"
            f"updated: {common.today()}\n"
            "---\n\n"
            f"# {title}（{len(items)} 题）\n\n"
            "> 题集聚合卡：题干为摘要，完整选项与解析见 raw 题库 JSON；人工复核前保持 draft。\n\n"
            "| 序号 | 题型 | 题干摘要 | 答案 |\n| --- | --- | --- | --- |\n"
            f"{table}\n\n"
            "## 溯源\n"
            f"- 来源：[{source['source_id']}](../../{source['raw_path']})\n"
        )

    def _render_question_card(self, source: Dict[str, Any], card_id: str, q: Dict[str, Any]) -> str:
        options = q.get("options") or []
        opt_lines = "\n".join(
            f"- {o.get('key', '')}. {o.get('text', '')}" + ("  ✅" if o.get("correct") else "")
            for o in options
            if isinstance(o, dict)
        ) or "- （无选项）"
        analysis = q.get("analysis") or "（解析待补）"
        return (
            "---\n"
            f"card_id: {card_id}\n"
            "type: question\n"
            f"title: {self._question_title(q)}\n"
            f"source_id: {source['source_id']}\n"
            f"tags: [{q.get('subject', '')}, {q.get('type', '')}]\n"
            "status: draft\n"
            f"created: {common.today()}\n"
            f"updated: {common.today()}\n"
            "---\n\n"
            f"# {self._question_title(q)}\n\n"
            f"- 科目：{q.get('subject', '')}　章节：{q.get('chapter', '')}　题型：{q.get('type', '')}　难度：{q.get('difficulty', '')}\n\n"
            "## 题干\n"
            f"{q.get('stem', '')}\n\n"
            "## 选项\n"
            f"{opt_lines}\n\n"
            "## 答案\n"
            f"{q.get('answer', '')}\n\n"
            "## 解析\n"
            f"{analysis}\n\n"
            "## 溯源\n"
            f"- 来源：[{source['source_id']}](../../{source['raw_path']})\n"
            f"- 题库题目 ID：`{q.get('id', '')}`\n"
        )

    # -- 工具 ---------------------------------------------------------------

    @staticmethod
    def _question_title(q: Dict[str, Any]) -> str:
        stem = (q.get("stem") or "").replace("\n", " ").strip()
        head = stem[:24] + ("…" if len(stem) > 24 else "")
        return f"{q.get('type', '题目')}·{head}" or "未命名题目"

    def _already_has(self, question_ids: List[str]) -> bool:
        return any(qid in self._existing_qids for qid in question_ids if qid)

    def _next_card_id(self) -> str:
        raw_id = common.next_id("QES", self._allocated)
        card_id = f"CARD-{raw_id}"
        self._allocated.append(card_id)
        return card_id

    def _write_card(
        self, card_id: str, slug: str, body: str, source: Dict[str, Any], question_ids: List[str], tags: List[str]
    ) -> Path:
        out_dir = common.CARDS / "questions"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{card_id}-{slug}.md"
        if not self.dry_run:
            path.write_text(body, encoding="utf-8")
        return path

    @staticmethod
    def _slug(text: str) -> str:
        """保留中文与字母数字，替换文件系统非法字符与空白为连字符。"""
        cleaned = re.sub(r'[\\/:*?"<>|\s]+', "-", text.strip().lower())
        cleaned = cleaned.strip("-")[:40]
        return cleaned or "question"

    def _register(
        self, card_id: str, title: str, path: Path, source_id: str, question_ids: List[str], tags: List[str]
    ) -> None:
        rel = common.rel_posix(path) if not self.dry_run else common.rel_posix(path)
        entry = {
            "card_id": card_id,
            "type": "question",
            "title": title,
            "path": rel,
            "source_ids": [source_id],
            "question_ids": question_ids,
            "tags": [t for t in tags if t],
            "status": "draft",
            "created": common.today(),
            "updated": common.today(),
        }
        if not self.dry_run:
            entry["sha256"] = common.sha256_of(path)
            self.card_manifest["cards"].append(entry)
            self._existing_qids.update(question_ids)
            common.append_log("question-import", rel, f"题库派生题卡 {len(question_ids)} 题", "question_bank_import", card_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 题库 JSON 题卡派生")
    parser.add_argument("--mode", choices=["chapter", "question"], default="chapter")
    parser.add_argument("--limit", type=int, help="单题模式限量")
    parser.add_argument("--subject", help="按科目名过滤（如 税法）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    importer = QuestionBankImport(
        mode=args.mode, limit=args.limit, subject=args.subject, dry_run=args.dry_run
    )
    stats = importer.run()
    print(f"来源 {stats['sources']} 个，题目 {stats['questions']} 道，生成题卡 {stats['cards']} 张"
          f"（dry_run={args.dry_run}）")


if __name__ == "__main__":
    main()

"""二进制物料解析流水线：raw 二进制 → parsed/ 纯文本缓存。

遍历 ``source-manifest.json`` 中已登记物料，调用 ``parsers.py`` 抽取文本，
落到派生层 ``parsed/<分类>/<source_id>.txt``，并回写清单的解析状态。

- raw 二进制只读不改；解析文本是派生缓存，可删除重建；
- PDF 缺解析库时标记 ``needs-lib`` 并提示安装，不中断其他物料；
- 已解析且缓存存在的物料跳过（哈希变更后可加 ``--force`` 重抽）。

用法：
    python scripts/parse_raw.py --dry-run
    python scripts/parse_raw.py --ext pptx
    python scripts/parse_raw.py --force
    python scripts/parse_raw.py --engine markitdown --force   # 全量切到 markitdown 重抽
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from parsers import get_parser


def _clean_text(text: str) -> str:
    """剔除孤立代理字符（PDF/OCR 常见残留），否则写 utf-8 会整批崩掉。"""
    return text.encode("utf-8", "replace").decode("utf-8")


class ParsePipeline:
    """批量解析已登记二进制物料，维护 parsed 文本缓存与清单状态。"""

    def __init__(
        self,
        ext_filter: Optional[str] = None,
        source_filter: Optional[str] = None,
        force: bool = False,
        dry_run: bool = False,
        engine: str = "auto",
    ) -> None:
        self.ext_filter = ("." + ext_filter.lower().lstrip(".")) if ext_filter else None
        self.source_filter = source_filter
        self.force = force
        self.dry_run = dry_run
        self.engine = (engine or "auto").lower()
        self.manifest = common.load_json(common.SOURCE_MANIFEST)
        self.manifest.setdefault("sources", [])

    def run(self) -> Dict[str, int]:
        stats = {"parsed": 0, "skipped": 0, "empty": 0, "needs-lib": 0, "failed": 0}
        for source in self.manifest["sources"]:
            result = self._parse_one(source)
            if result:
                stats[result] = stats.get(result, 0) + 1
        if not self.dry_run:
            common.save_json(common.SOURCE_MANIFEST, self.manifest)
        return stats

    def _parse_one(self, source: Dict[str, Any]) -> Optional[str]:
        raw_path = common.ROOT / source["raw_path"]
        if not raw_path.exists():
            return None
        if self.source_filter and source["source_id"] != self.source_filter:
            return None
        if self.ext_filter and raw_path.suffix.lower() != self.ext_filter:
            return None

        parser = get_parser(raw_path, engine=self.engine)
        if parser is None:
            return None

        parsed_path = self._parsed_path(source, raw_path)
        if not self.force and parsed_path.exists() and source.get("parse_status") == "parsed":
            return "skipped"

        if not parser.supported():
            source["parse_status"] = "needs-lib"
            source["parse_note"] = "缺少解析后端"
            common.append_log("parse-skip", source["raw_path"], "解析库缺失", "parse_raw", source["source_id"])
            return "needs-lib"

        try:
            parsed = parser.parse(raw_path)
        except Exception as exc:  # 单个文件失败不中断批量
            source["parse_status"] = "failed"
            source["parse_note"] = str(exc)[:200]
            common.append_log("parse-failed", source["raw_path"], str(exc)[:120], "parse_raw", source["source_id"])
            return "failed"
        if parsed.status == "parsed":
            if not self.dry_run:
                parsed_path.parent.mkdir(parents=True, exist_ok=True)
                parsed_path.write_text(_clean_text(parsed.text), encoding="utf-8")
                if parsed.doc:
                    import json as _json
                    doc_path = parsed_path.with_suffix(".doc.json")
                    doc_path.write_text(
                        _clean_text(_json.dumps(parsed.doc, ensure_ascii=False, indent=2)),
                        encoding="utf-8")
                    source["doc_path"] = common.rel_posix(doc_path)
            source["parse_status"] = "parsed"
            source["parsed_path"] = common.rel_posix(parsed_path)
            source["parse_engine"] = parsed.engine
            source.pop("parse_note", None)
            common.append_log("parse", source["raw_path"], "二进制解析为文本", "parse_raw", source["source_id"])
            return "parsed"

        source["parse_status"] = parsed.status
        source["parse_note"] = parsed.note
        if parsed.status == "needs-lib":
            return "needs-lib"
        if parsed.status == "empty":
            return "empty"
        return "failed"

    @staticmethod
    def _parsed_path(source: Dict[str, Any], raw_path: Path) -> Path:
        category = source.get("category", "unknown")
        return common.PARSED / category / f"{source['source_id']}.txt"


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 二进制物料解析")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--ext", help="只解析指定扩展名：pdf / pptx / docx / xlsx / md / txt / mmd")
    parser.add_argument("--source", help="只解析指定 source_id")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新解析")
    parser.add_argument("--engine", choices=("auto", "builtin", "markitdown"), default="auto",
                        help="解析引擎：auto（内建优先、缺库时 markitdown 兜底）/ builtin / markitdown")
    args = parser.parse_args()

    pipeline = ParsePipeline(
        ext_filter=args.ext, source_filter=args.source, force=args.force,
        dry_run=args.dry_run, engine=args.engine,
    )
    stats = pipeline.run()
    print(f"解析完成：{stats}（engine={args.engine}, dry_run={args.dry_run}）")


if __name__ == "__main__":
    main()


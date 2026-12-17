"""BoardCraft 流水线公共工具模块。

集中管理：项目路径、哈希计算、清单读写、日志追加、Markdown frontmatter 解析。
三个阶段脚本（ingest / card_gen / index_sync）统一从这里取路径与工具，
避免路径硬编码散落各处。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---- 项目路径常量 ---------------------------------------------------------

# 项目根统一由 config.ROOT 决定：源码态为 <root>/，PyInstaller 冻结态为 exe 所在目录，
# 也可用 BOARDCRAFT_ROOT 覆盖。此处不再自行用 __file__ 推导，避免与 config 口径漂移。
from config import ROOT as _ROOT

ROOT = _ROOT

INBOX = ROOT / "inbox"
RAW = ROOT / "raw"
CARDS = ROOT / "cards"
WIKI = ROOT / "wiki"
MANIFESTS = ROOT / "manifests"
TEMPLATES = ROOT / "templates"
ARCHIVE = ROOT / "_archive"
# 二进制解析出的纯文本缓存（派生层，raw 保持冻结，不回写 raw）
PARSED = ROOT / "parsed"

SOURCE_MANIFEST = MANIFESTS / "source-manifest.json"
CARD_MANIFEST = MANIFESTS / "card-manifest.json"
ENTITY_MANIFEST = MANIFESTS / "entity-manifest.json"
CARD_AUDIT = MANIFESTS / "card-audit.json"
ENTITIES_DIR = WIKI / "entities"
GAPS_DIR = WIKI / "gaps"
DECISIONS_DIR = ROOT / "docs" / "decisions"
INDEX_MD = ROOT / "INDEX.md"
WIKI_INDEX_MD = WIKI / "index.md"
WIKI_LOG_MD = WIKI / "log.md"

# inbox 扩展名 → raw 分类子目录
CATEGORY_BY_EXT: Dict[str, str] = {
    ".pdf": "textbooks",
    ".pptx": "slides",
    ".ppt": "slides",
    ".docx": "textbooks",
    ".doc": "textbooks",
    ".md": "textbooks",
    ".txt": "textbooks",
    ".xlsx": "question-bank",
    ".xls": "question-bank",
    ".csv": "question-bank",
    ".json": "question-bank",
    ".png": "assets",
    ".jpg": "assets",
    ".jpeg": "assets",
    ".svg": "assets",
}

CATEGORY_PREFIX = {
    "textbooks": "TXT",
    "question-bank": "QES",
    "slides": "SLD",
    "assets": "AST",
}

CARD_TYPE_PREFIX = {
    "concept": "CON",
    "topic": "TOP",
    "question": "QES",
    "comparison": "CMP",
    "synthesis": "SYN",
}


# ---- 哈希与清单 -----------------------------------------------------------


def sha256_of(path: Path) -> str:
    """计算文件 SHA-256，用于去重与变更检测。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Dict[str, Any]:
    """读取 JSON 清单；文件不存在时返回空结构。"""
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Dict[str, Any]) -> None:
    """以 UTF-8、缩进 2 写回 JSON 清单。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def rel_posix(path: Path) -> str:
    """返回相对项目根的正斜杠路径，保证 Markdown 链接跨平台可用。"""
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


READABLE_EXTS = {".md", ".txt", ".csv", ".json"}


def source_text(source: Dict[str, Any]) -> str:
    """读取来源可用文本：优先 parsed/ 解析缓存，其次 raw 可读文本；二进制返回空串。"""
    parsed = source.get("parsed_path")
    if parsed and (ROOT / parsed).exists():
        try:
            return (ROOT / parsed).read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    raw_path = source.get("raw_path")
    if not raw_path:
        return ""
    candidate = ROOT / raw_path
    if candidate.exists() and candidate.suffix.lower() in READABLE_EXTS:
        try:
            return candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    return ""


# ---- 日志 -----------------------------------------------------------------


def append_log(action: str, target: str, reason: str, actor: str, note: str = "") -> None:
    """向 wiki/log.md 追加一条操作日志（追加式，不改写历史）。"""
    WIKI_LOG_MD.parent.mkdir(parents=True, exist_ok=True)
    if not WIKI_LOG_MD.exists():
        WIKI_LOG_MD.write_text(
            "# wiki/log.md —— 追加式操作日志\n\n"
            "| 时间 | 动作 | 对象 | 触发原因 | 操作人/脚本 | 备注 |\n"
            "| --- | --- | --- | --- | --- | --- |\n",
            encoding="utf-8",
        )
    line = f"| {now_iso()} | {action} | {target} | {reason} | {actor} | {note} |\n"
    with WIKI_LOG_MD.open("a", encoding="utf-8") as f:
        f.write(line)


# ---- frontmatter 极简解析 -------------------------------------------------

_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


def parse_frontmatter(text: str) -> Dict[str, str]:
    """解析 Markdown 顶部 YAML frontmatter 为扁平字典（骨架级，仅支持 key: value）。"""
    m = _FM_RE.match(text)
    if not m:
        return {}
    meta: Dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta


def split_frontmatter(text: str) -> tuple[Dict[str, str], str]:
    m = _FM_RE.match(text)
    if not m:
        return {}, text
    return parse_frontmatter(text), m.group(2)


def next_id(prefix: str, existing: List[str]) -> str:
    """根据同前缀已有编号生成下一个四位序号，如 SRC-TXT-0001。

    只统计同前缀编号，避免 CON-0001 顶掉 QES-0001 这类跨子类串号。
    """
    max_n = 0
    for item in existing:
        m = re.search(rf"-{re.escape(prefix)}-(\d{{4}})$", item)
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"{prefix}-{max_n + 1:04d}"


# ---- 类型守卫（骨架级校验） ----------------------------------------------


def require_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"字段 {field} 必须是非空字符串")
    return value


def require_list(value: Any, field: str) -> List[Any]:
    if not isinstance(value, list):
        raise TypeError(f"字段 {field} 必须是数组")
    return value

"""RAG 检索器：只检索 ``cards/`` + ``wiki/``，不读 ``raw/``。

接入方式：
- **索引构建**：扫描卡片与 Wiki 页面 → 解析 frontmatter 溯源元数据 → 按标题切块 → 落盘
  ``manifests/rag-index.json``；
- **Embedding 可插拔**：
  - 默认 ``HashEmbedder``：纯 Python 本地词袋哈希向量，零依赖可跑（离线降级）；
  - 配置 ``LLM_EMBED_MODEL`` 后启用 ``OpenAIEmbedder``，走兼容 ``/embeddings`` 端点；
- **检索返回**：命中块 + 相似度 + 完整溯源（card_id / source_id / 路径），供板书生成引用；
- 检索不到达到阈值的证据时返回空列表，上层按 AGENTS 4.3 返回“未覆盖”，不用常识补全。

用法：
    python scripts/rag_retriever.py --index              # 重建索引
    python scripts/rag_retriever.py --search "收入确认"  # 检索
"""

from __future__ import annotations

import argparse
import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
from config import Config

# 索引结构版本：块字段或落盘布局变更时递增，旧索引自动视为陈旧重建。
# 指纹只覆盖源文件，覆盖不到本脚本的字段结构，故需单独版本号。
INDEX_SCHEMA = "rag-index/3"


# -- 分词 -----------------------------------------------------------------


def tokenize(text: str) -> List[str]:
    """中英混合分词：英文/数字按词，中文按单字，统一小写。"""
    text = text.lower()
    tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fa5]", text)
    return [t for t in tokens if t.strip()]


def _features(text: str) -> List[str]:
    """离散特征：单字 / 英文词 + 中文相邻 bigram（保留短语与词序信息）。"""
    tokens = tokenize(text)
    feats = list(tokens)
    zh = [t for t in tokens if len(t) == 1 and "\u4e00" <= t <= "\u9fa5"]
    feats += [zh[i] + zh[i + 1] for i in range(len(zh) - 1)]
    return feats


# -- Embedding 可插拔 -----------------------------------------------------


class HashEmbedder:
    """零依赖本地哈希词袋向量：特征散列到固定维度桶，适合离线降级。

    特征含单字 / 英文词与中文 bigram；相比纯单字词袋，短语与词序匹配更稳。
    无语义泛化能力，语义召回需接入 ``OpenAIEmbedder`` 稠密模型。
    """

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _bucket(self, token: str) -> int:
        digest = hashlib.md5(token.encode("utf-8")).hexdigest()
        return int(digest[:8], 16) % self.dim

    def embed(self, texts: List[str]) -> List[List[float]]:
        vectors: List[List[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for feat in _features(text):
                vec[self._bucket(feat)] += 1.0
            vectors.append(_normalize(vec))
        return vectors


class OpenAIEmbedder:
    """OpenAI 兼容 /embeddings 客户端；需在 .env 配置 LLM_EMBED_MODEL。"""

    def __init__(self) -> None:
        import urllib.request  # 延迟导入，标准库即可

        self._url = f"{Config.LLM_BASE_URL.rstrip('/')}/embeddings"
        self._model = Config.LLM_EMBED_MODEL
        self._urllib = urllib.request

    def embed(self, texts: List[str]) -> List[List[float]]:
        body = {
            "model": self._model,
            "input": texts,
        }
        data = common_json_dumps(body).encode("utf-8")
        request = self._urllib.Request(
            self._url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {Config.LLM_API_KEY}",
            },
            method="POST",
        )
        with self._urllib.urlopen(request, timeout=Config.LLM_TIMEOUT) as resp:
            import json as _json

            payload = _json.loads(resp.read().decode("utf-8"))
        return [item["embedding"] for item in payload["data"]]


def common_json_dumps(body: Dict[str, Any]) -> str:
    import json

    return json.dumps(body, ensure_ascii=False)


def _normalize(vec: List[float]) -> List[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return vec
    return [x / norm for x in vec]


def cosine(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


# -- 文档切块 -------------------------------------------------------------


@dataclass
class Chunk:
    """检索块，携带溯源元数据。"""

    chunk_id: str
    path: str
    layer: str  # card | wiki
    title: str
    text: str
    section: str = ""  # 段落级切块所属小节标题（## / ###）
    card_id: str = ""
    source_id: str = ""
    card_type: str = ""  # concept | topic | question | comparison | synthesis；wiki 块为空
    status: str = ""      # draft | stable | needs_review | archived；wiki 块为空
    vector: List[float] = field(default_factory=list)
    # 标题单独向量化：标题命中率是"讲这一章"的直接证据，与正文相似度分开计权
    title_vector: List[float] = field(default_factory=list)


class RagRetriever:
    """索引构建 + 相似度检索。"""

    # 字段权重：正文相似度为主，标题命中为辅（标题命中≈"这章就是讲它"的强证据）
    _BODY_FIELD = 0.75
    _TITLE_FIELD = 0.25

    # 排序层级加权：讲解知识卡优先，刷题题卡与 wiki 补充页适度降权。
    _QUESTION_WEIGHT = 0.85
    _WIKI_WEIGHT = 0.92
    # 参数实体页（wiki/entities/）是给 Lint 用的机读登记表，只有键值没有讲解，
    # 词面极短且术语密集，容易压过同名知识卡；按 AGENTS §4「cards 优先」再降一档。
    _ENTITY_WEIGHT = 0.80
    _KNOWLEDGE_WEIGHT = 1.0
    # 未核验卡（draft / needs_review）降权：机器派生会成批进库，不降权时逐窗派生出的
    # 数百张草稿卡会与人工核验过的 stable 卡同分抢 top-k。只降不排除——draft 卡仍可被
    # 搜到（dry 链路要跑），但同分时排在 stable 卡之后。
    _DRAFT_WEIGHT = 0.90
    _UNVERIFIED_STATUS = ("draft", "needs_review")

    def __init__(self) -> None:
        self.embedder = self._build_embedder()
        self.chunks: List[Chunk] = []

    @classmethod
    def _weight(cls, chunk: Chunk) -> float:
        if chunk.layer != "card":
            if "/entities/" in f"/{chunk.path}":
                return cls._ENTITY_WEIGHT
            return cls._WIKI_WEIGHT
        if chunk.card_type == "question":
            return cls._QUESTION_WEIGHT
        if chunk.status in cls._UNVERIFIED_STATUS:
            return cls._DRAFT_WEIGHT
        return cls._KNOWLEDGE_WEIGHT

    @staticmethod
    def _build_embedder():
        if Config.LLM_EMBED_MODEL and Config.LLM_API_KEY:
            try:
                return OpenAIEmbedder()
            except Exception:
                pass
        return HashEmbedder()

    # -- 索引构建 -----------------------------------------------------------

    def index(self) -> int:
        """扫描 cards/wiki 按章节段落切块、向量化并落盘索引。返回块数。"""
        self.chunks = []
        files = self._collect_files()
        raw_blocks: List[tuple[Path, Dict[str, str], str, str]] = []
        for path in files:
            text = path.read_text(encoding="utf-8")
            if self._is_placeholder_page(text):
                continue
            meta, body = common.split_frontmatter(text)
            for section, seg in self._split_sections(body):
                raw_blocks.append((path, meta, section, seg))
        piece_counter: Dict[tuple, int] = {}

        texts = [self._index_text(meta.get("title", ""), section, seg)
                 for _, meta, section, seg in raw_blocks]
        vectors = self.embedder.embed(texts)
        title_vectors = self.embedder.embed([meta.get("title", "") for _, meta, _, _ in raw_blocks])

        for (path, meta, section, seg), text, vector, tvec in zip(
                raw_blocks, texts, vectors, title_vectors):
            layer = "card" if common.CARDS in path.parents else "wiki"
            piece = piece_counter.get((path, section), 0)
            piece_counter[(path, section)] = piece + 1
            self.chunks.append(
                Chunk(
                    chunk_id=self._chunk_id(path, section, piece),
                    path=common.rel_posix(path),
                    layer=layer,
                    title=meta.get("title") or path.stem,
                    section=section,
                    text=self._chunk_text(seg),
                    card_id=meta.get("card_id", ""),
                    source_id=meta.get("source_id", ""),
                    card_type=meta.get("type", ""),
                    status=meta.get("status", ""),
                    vector=vector,
                    title_vector=tvec,
                )
            )
        self._persist()
        return len(self.chunks)

    @staticmethod
    def _is_placeholder_page(text: str) -> bool:
        """判断页面是否为「只有占位符、无事实内容」的来源页。

        尚未回溯摘要的 ``wiki/sources/*.md`` 只有标题、来源元信息与「（待 LLM 补全）」占位，
        进索引只会稀释排序；补全摘要后该页会自动重新参与检索。
        """
        _, body = common.split_frontmatter(text)
        cleaned = body
        for token in ("（待 LLM 补全）", "（待补）", "（待核验）"):
            cleaned = cleaned.replace(token, "")
        # 去掉标题行、来源元信息行（原始文件 / 分类 / 哈希）与空白后若一无所有，即判定为占位页。
        cleaned = re.sub(r"^#{1,6}.*$", "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r"^-\s*(原始文件|分类|哈希)[:：].*$", "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r"\b[0-9a-f]{32,}\b", "", cleaned)
        cleaned = re.sub(r"[\s\-:|`•]+", "", cleaned)
        return cleaned == ""

    def _collect_files(self) -> List[Path]:
        files: List[Path] = []
        if Config.RAG_SEARCH_CARDS:
            files += list(common.CARDS.rglob("*.md"))
        if Config.RAG_SEARCH_WIKI:
            # gaps 是开放缺口记录；decisions 是项目决策层，均不作为事实证据进检索。
            # 目录基于当前 WIKI 现算，便于测试重定向路径。
            gap_dir = common.WIKI / "gaps"
            files += [
                p for p in common.WIKI.rglob("*.md")
                if p.name not in {"index.md", "log.md"} and gap_dir not in p.parents
            ]
        return sorted(files)

    @staticmethod
    def _split_sections(body: str) -> List[tuple[str, str]]:
        """按 ``##`` / ``###`` 二级、三级标题切成段落级块；无标题整页一块。

        单段超长时按句号 / 分号二次切分，控制单块长度，避免长讲义压成单块。
        """
        sections: List[tuple[str, List[str]]] = []
        current = ""
        buf: List[str] = []
        for line in body.splitlines():
            heading = re.match(r"^#{2,3}\s+(.*)$", line.strip())
            if heading:
                sections.append((current, buf))
                current = heading.group(1).strip()
                buf = []
            else:
                buf.append(line)
        sections.append((current, buf))

        out: List[tuple[str, str]] = []
        for title, lines in sections:
            seg = re.sub(r"\s+", " ", "\n".join(lines)).strip()
            if not seg:
                continue
            for piece in RagRetriever._split_long_segment(seg):
                out.append((title, piece))
        if not out:
            out = [("", re.sub(r"\s+", " ", body).strip())]
        return out

    @staticmethod
    def _split_long_segment(seg: str, limit: int = 2000) -> List[str]:
        """超长段落按句号 / 分号拆成不超过 limit 的片段；短段原样返回。"""
        if len(seg) <= limit:
            return [seg]
        parts = re.split(r"(?<=[。；;])", seg)
        pieces: List[str] = []
        cur = ""
        for part in parts:
            if len(cur) + len(part) > limit and cur:
                pieces.append(cur.strip())
                cur = part
            else:
                cur += part
        if cur.strip():
            pieces.append(cur.strip())
        return pieces or [seg[:limit]]

    @staticmethod
    def _chunk_text(body: str) -> str:
        """段落归一化：压缩空白并截断到上限。"""
        return re.sub(r"\s+", " ", body).strip()[:2000]

    @staticmethod
    def _index_text(title: str, section: str, body: str) -> str:
        """标题重复两次加权，小节标题补一次，使标题 / 小节命中的块排序更靠前。"""
        base = RagRetriever._chunk_text(body)
        return f"{title} {title} {section} {base}"

    @staticmethod
    def _chunk_id(path: Path, section: str = "", piece: int = 0) -> str:
        """块 ID：路径 + 小节 + 片号。片号不可省 —— 长小节会被切成多块，
        若只用路径+小节，同卡多块会共享一个 ID，检索结果里看起来像重复命中。"""
        raw = f"{path}::{section}::{piece}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]

    def _fingerprint(self) -> Dict[str, List[Any]]:
        """源文件指纹：相对路径 + 修改时间 + 大小，用于判断索引缓存是否陈旧。"""
        fp: Dict[str, List[Any]] = {}
        for path in self._collect_files():
            try:
                stat = path.stat()
                fp[common.rel_posix(path)] = [stat.st_mtime_ns, stat.st_size]
            except OSError:
                continue
        return fp

    def _persist(self) -> None:
        payload = {
            "schema": INDEX_SCHEMA,
            "embedder": type(self.embedder).__name__,
            "built_at": common.now_iso(),
            "source_count": len(self._fingerprint()),
            "fingerprint": self._fingerprint(),
            "chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "path": c.path,
                    "layer": c.layer,
                    "title": c.title,
                    "section": c.section,
                    "text": c.text,
                    "card_id": c.card_id,
                    "source_id": c.source_id,
                    "card_type": c.card_type,
                    "status": c.status,
                }
                for c in self.chunks
            ],
        }
        common.save_json(Config.RAG_INDEX_PATH, payload)

    # -- 检索 ---------------------------------------------------------------

    def search(self, query: str, top_k: Optional[int] = None,
               dedupe: bool = True) -> List[Dict[str, Any]]:
        """返回命中块列表，按相似度降序；低于阈值的丢弃。

        ``dedupe=True``（默认）按卡片去重，每张卡只保留得分最高的一块：同一张卡的长小节
        会被切成多块（正文 / 溯源 / 素材引用），不去重时前三名可能全是同一张卡的碎片，
        真正该命中的知识卡被挤出榜外。需要逐块明细时传 ``dedupe=False``。
        """
        if not self.chunks:
            self._load_or_index()
        top_k = top_k or Config.RAG_TOP_K
        q_vec = self.embedder.embed([query])[0]

        scored: List[tuple[float, float, Chunk]] = []
        for chunk in self.chunks:
            body_sim = cosine(q_vec, chunk.vector)
            title_sim = cosine(q_vec, chunk.title_vector) if chunk.title_vector else 0.0
            score = self._BODY_FIELD * body_sim + self._TITLE_FIELD * title_sim
            if score >= Config.RAG_SCORE_THRESHOLD:
                scored.append((score * self._weight(chunk), score, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)

        if dedupe:
            best: Dict[str, tuple[float, float, Chunk]] = {}
            order: List[str] = []
            for item in scored:
                _weighted, _score, chunk = item
                key = chunk.card_id or chunk.path
                if key not in best:
                    best[key] = item
                    order.append(key)
                elif item[0] > best[key][0]:
                    best[key] = item
            scored = [best[k] for k in order]

        return [
            {
                "score": round(score, 4),
                "rank_score": round(weighted, 4),
                "title": c.title,
                "section": c.section,
                "path": c.path,
                "layer": c.layer,
                "card_id": c.card_id,
                "source_id": c.source_id,
                "card_type": c.card_type,
                "status": c.status,
                "text": c.text,
            }
            for weighted, score, c in scored[:top_k]
        ]

    def _load_or_index(self) -> None:
        """内存无块时读盘缓存；索引缺失、schema 变更、embedder 变更或源文件指纹陈旧则现建。"""
        current_fp = self._fingerprint()
        fresh = False
        if Config.RAG_INDEX_PATH.exists():
            data = common.load_json(Config.RAG_INDEX_PATH)
            fresh = (
                data.get("schema") == INDEX_SCHEMA
                and data.get("embedder") == type(self.embedder).__name__
                and data.get("fingerprint") == current_fp
            )
            if fresh:
                raw = data.get("chunks", [])
                vectors = self.embedder.embed([c["text"] for c in raw])
                title_vectors = self.embedder.embed([c["title"] for c in raw])
                self.chunks = []
                for c, vec, tvec in zip(raw, vectors, title_vectors):
                    self.chunks.append(
                        Chunk(
                            chunk_id=c["chunk_id"],
                            path=c["path"],
                            layer=c["layer"],
                            title=c["title"],
                            section=c.get("section", ""),
                            text=c["text"],
                            card_id=c.get("card_id", ""),
                            source_id=c.get("source_id", ""),
                            card_type=c.get("card_type", ""),
                            status=c.get("status", ""),
                            vector=vec,
                            title_vector=tvec,
                        )
                    )
        if not fresh:
            self.index()


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft RAG 检索器")
    parser.add_argument("--index", action="store_true", help="重建索引")
    parser.add_argument("--search", help="检索关键词")
    parser.add_argument("--top-k", type=int, default=None)
    args = parser.parse_args()

    retriever = RagRetriever()
    if args.index:
        n = retriever.index()
        print(f"索引已构建：{n} 个块 → {Config.RAG_INDEX_PATH}")
    if args.search:
        hits = retriever.search(args.search, top_k=args.top_k)
        if not hits:
            print("未覆盖：没有达到阈值的命中依据")
        for hit in hits:
            print(f"[{hit['score']:.3f}] {hit['title']}  ({hit['card_id'] or hit['source_id']})  → {hit['path']}")


if __name__ == "__main__":
    main()

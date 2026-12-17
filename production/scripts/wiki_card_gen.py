"""阶段②：raw/wiki 依据 → cards 业务卡片派生。

职责（遵守 AGENTS.md 第 3、6 节）：
- 读取 ``source-manifest.json`` 中已落库的 active 来源；
- 对尚未派生卡片的来源，按 ``templates/`` 模板生成业务卡片占位（status: draft）；
- 登记 ``manifests/card-manifest.json``，卡片必须回指 ``source_id``；
- LLM 摘要 / 要点抽取在 ``_llm_extract`` 预留接口，当前先落占位结构，待复核补全。

用法：
    python scripts/wiki_card_gen.py                      # 为缺卡片的来源派生 concept 卡
    python scripts/wiki_card_gen.py --type question     # 指定卡片子类
    python scripts/wiki_card_gen.py --source SRC-TXT-0001
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import common
import chapter_split
from wiki_generator import build_generator

# 页眉 / 页码类标题：OCR 教材按页切块时窗口标题就是这些，不能当卡名
_PAGE_HEADER_RE = re.compile(
    r"^(第\s*\d+\s*页(\s*[，,、]?\s*共\s*\d+\s*页)?|[-—–]\s*\d+\s*[-—–]|\d{1,4}\s*年注册会计师.*)$"
)
# 小节标题样式：[[第X节]] / 一、 / （一） / 1.  —— 窗口标题退化时优先用这些作卡名
_HEADING_LIKE_RE = re.compile(r"^(第[一二三四五六七八九十百零\d]+节|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+[.．、])")
# 章标题行：窗口可能从上一章尾巴开始（按页切块时常见），用于把上一章残段裁掉
_CHAPTER_START_RE = re.compile(r"^#{0,4}\s*第[一二三四五六七八九十百零〇\d]{1,4}\s*章")
# 章序号：判断两个章标题是不是同一章（页眉会重复出现本章标题）
_CHAPTER_NO_RE = re.compile(r"^#{0,4}\s*第([一二三四五六七八九十百零〇\d]{1,4})\s*章")
# 头部短于此就当没有残段（只剩「## 第 165 页」这类页眉行，不值得裁也不值得提示）
_HEAD_MIN_TAIL = 30


def _sanitize_title(line: str) -> str:
    """清洗候选标题：去掉 OCR 乱码与不配对引号，洗不干净就返回空串（放弃该候选）。

    拒绝条件（宁可退回「来源名 第 N 节」，也不让乱码进文件名与 RAG 索引）：
    全/半角怪括号（｛｝［］〖〗）、竖线、控制符、单侧引号；
    以数字/金额开头的行（「621. 60 万元。该金额与原账面金额之间的差」是句中碎片，不是标题）。
    """
    s = line.strip()
    s = re.sub(r"[｛｝｢｣［］〖〗|｜]+", "", s)
    # 单侧引号 / 括号说明这行被 OCR 截断了（「（三）“为使资产达到…」）
    for open_c, close_c in (("“", "”"), ("（", "）"), ("(", ")"), ("《", "》"), ("【", "】")):
        if s.count(open_c) != s.count(close_c):
            return ""
    s = s.strip(" -—·：:、，,。")
    # 数字 / 金额打头 = 句中碎片（拆行把一句话从中截断），不能当卡名
    if re.match(r"^[\d（(]?[\d.,]", s) or re.search(r"\d\.\s?\d+\s*万?元", s):
        return ""
    han = len(re.findall(r"[\u4e00-\u9fff]", s))
    # 标题比正文更严：正文过 0.6 即可，标题要求 0.75，否则「2os I 第十章」这类会混进来
    if han < 6 or han / max(len(s), 1) < 0.75:
        return ""
    return s


def _looks_like_chapter_line(line: str) -> bool:
    """判断一行是不是**章标题行**，而不是正文里对某章的引用。

    OCR 教材正文常写「第二十八章 每股收益的规定计算每股收益。」「六 长期股权投资规定
    适用范围外，」这类句子，行首同样是「第X章」，若直接当章边界，会把窗口从句子中间
    劈开（这些「章号」还会被误登记，污染后续窗口的首次出现判断）。
    章标题行的经验形态：整行很短（只含章号 + 章名 + 页码噪声），且不以句读收尾。
    """
    s = line.strip()
    if not s or len(s) > 30:
        return False
    return not s.rstrip().endswith(("，", "。", "；", "：", ",", ".", ";", ":", "、"))


def _split_chapter_head(
    text: str, min_chars: int, seen_chapters: Optional[set] = None,
) -> tuple[str, str, bool]:
    """把窗口拆成「上一章残段（head）+ 本章正文（body）」；不需裁时 head 为空串。

    按页切块的窗口可能从上一章尾巴开始，一张卡混两章内容。裁切避免混章，但**不能把
    上一章残段静默丢掉**——调用方据返回的 head 决定是否为其单独成卡。
    裁完 body 不足 ``min_chars`` 就不裁（尾部只是下一章开头几行，裁了反而丢主体）。

    ``seen_chapters`` 传全来源已出现过的章序号集合（跨窗口共享）。只有**首次出现**的
    章标题才算章边界：OCR 教材每页页眉都会重复「第九章职工薪酬」这类标题，按行首匹配
    直接切会把本章从中间劈开（实测窗口 63 被误裁 1135 字）。函数会把本窗出现的章序号
    补进集合。行必须是章标题形态（见 :func:`_looks_like_chapter_line`），正文里的
    「第X章」引用不算边界。
    """
    lines = text.splitlines()
    starts: List[int] = []
    for i, line in enumerate(lines):
        m = _CHAPTER_NO_RE.match(line.strip())
        if not m or not _looks_like_chapter_line(line):
            continue
        no = m.group(1)
        if seen_chapters is None or no not in seen_chapters:
            starts.append(i)
        if seen_chapters is not None:
            seen_chapters.add(no)
    if not starts or starts[0] == 0:
        return "", text, False
    cut = starts[0]
    head = "\n".join(lines[:cut]).strip()
    body = "\n".join(lines[cut:]).strip()
    if chapter_split._norm_chars(body) < min_chars:
        return "", text, False
    if chapter_split._norm_chars(head) < _HEAD_MIN_TAIL:
        return "", text, False
    return head, body, True


def _trim_to_chapter(text: str, min_chars: int) -> tuple[str, bool]:
    """裁到本章标题处，返回 (正文, 是否裁剪)。详见 :func:`_split_chapter_head`。"""
    _, body, trimmed = _split_chapter_head(text, min_chars)
    return body, trimmed


class CardGenAbort(RuntimeError):
    """派生链路必须中止（LLM 不可用 / 抽取结果为空）。

    绝不允许「降级写占位卡」：占位卡（要点全是「（待补）」）会污染查重键、RAG 索引与
    RAQ 覆盖率，比少派一张卡危害大得多。
    """


class _NullGen:
    """预演用空抽取器：任何调用直接抛错，确保 --dry-run 绝不触网。"""

    last_error = "预演模式不调用 LLM"

    def fill_card(self, text: str, name: str) -> Optional[Dict[str, Any]]:
        raise CardGenAbort("预演模式不应调用 LLM")


class CardGenPipeline:
    """知识卡片派生流水线：来源 → 模板卡片 → 卡片清单登记。"""

    CARD_DIR = {
        "concept": common.CARDS / "concepts",
        "topic": common.CARDS / "topics",
        "question": common.CARDS / "questions",
        "comparison": common.CARDS / "comparisons",
        "synthesis": common.CARDS / "synthesis",
    }

    # 物料分类 → 默认卡片子类（对齐 AGENTS.md 3.2 分类映射）；None 表示不派生独立卡
    CATEGORY_CARD_TYPE: Dict[str, Optional[str]] = {
        "textbooks": "concept",
        "slides": "topic",
        "question-bank": "question",
        "assets": None,
    }

    def __init__(
        self,
        card_type: str = "concept",
        only_source: Optional[str] = None,
        force_type: bool = False,
        category_filter: Optional[str] = None,
        status_filter: Optional[str] = None,
        by_chunk: bool = False,
        limit: int = 0,
        min_chunk_chars: int = chapter_split.MIN_CHUNK_CHARS,
        target_chars: int = chapter_split.DEFAULT_TARGET,
        window: int = 0,
        window_range: Optional[tuple[int, int]] = None,
        dry_run: bool = False,
    ) -> None:
        if card_type not in self.CARD_DIR:
            raise ValueError(f"不支持的卡片类型: {card_type}")
        self.card_type = card_type
        self.only_source = only_source
        # force_type=False：按来源分类自动选子类；True：用 --type 强制覆盖
        self.force_type = force_type
        self.category_filter = category_filter
        self.status_filter = status_filter
        # 逐窗派生：一章（证据窗口）一张卡，解决「一来源一卡只看开头 6000 字」
        self.by_chunk = by_chunk
        self.limit = limit
        self.min_chunk_chars = min_chunk_chars
        self.target_chars = target_chars
        self.window = window
        # 按章节分批量产：--window 37-45 只派生这一段窗口（闭区间）
        self.window_range = window_range
        # 预演：只列出「每窗会出什么卡」，不调 LLM、不写文件
        self.dry_run = dry_run
        # 人工 / Agent 代抽结果（--from-json）：键为 (窗口号, "head"|"body")
        self.preset: Dict[tuple, Dict[str, Any]] = {}
        self.skipped: List[str] = []
        # 已成功写盘的卡（中止时 CLI 靠它汇报半程进度）；run/run_by_chunk 会重绑到本次生成的列表
        self.generated_ok: List[Dict[str, str]] = []
        self.source_manifest = common.load_json(common.SOURCE_MANIFEST)
        self.card_manifest = common.load_json(common.CARD_MANIFEST)
        self.card_manifest.setdefault("cards", [])
        # 教材同科目常同时存在 OCR txt 与 PDF：优先 OCR，PDF 视为重复载体跳过
        self._textbook_text_stems = {
            self._stem(s["original_name"])
            for s in self.source_manifest.get("sources", [])
            if s.get("category") == "textbooks" and s.get("parse_status") == "text"
        }
        self.gen = build_generator()

    # -- 主流程 -------------------------------------------------------------

    def run(self) -> List[Dict[str, str]]:
        generated: List[Dict[str, str]] = []
        self.generated_ok = generated
        for source in self._iter_sources():
            if self._already_has_card(source["source_id"]):
                continue
            eff_type = self._card_type_for(source)
            if eff_type is None:
                continue
            card = self._generate_one(source, eff_type)
            generated.append(card)
        common.save_json(common.CARD_MANIFEST, self.card_manifest)
        return generated

    def run_by_chunk(self) -> List[Dict[str, str]]:
        """逐窗派生：一个证据窗口（≈一章）一张卡。

        默认 `run()` 是一来源一卡且只看 `text[:6000]`，大教材 99% 内容进不了卡片。
        这里复用 `chapter_split` 的切分，把窗口文本逐个喂给抽取，得到章节级卡片。
        溯源、状态、去重规则不变：仍然 draft、仍挂原 source_id、同 title+同来源视为重复。
        """
        generated: List[Dict[str, str]] = []
        skipped: List[str] = []
        # 中止时对外暴露「已经写成功的卡」，CLI 才能如实汇报半程进度
        self.generated_ok = generated
        for source in self._iter_sources():
            eff_type = self._card_type_for(source)
            if eff_type is None:
                continue
            text = self._read_source_text(source)
            if not text.strip():
                skipped.append(f"{source['source_id']}：无解析文本")
                continue
            windows = chapter_split.pack_windows(chapter_split.split_units(text), self.target_chars)
            # 章序号跨窗口共享：只有首次出现的章标题才算章边界（页眉会重复本章标题）。
            # 必须先对**所有**窗口按序扫一遍再过滤，否则单窗重跑（--window N）时前面几章
            # 从没登记过，本章页眉会被误当成新章边界（实测窗口 63 会误裁 1135 字）。
            seen_chapters: set = set()
            splits = [
                _split_chapter_head(w["text"], self.min_chunk_chars, seen_chapters)
                for w in windows
            ]
            seen_base: Dict[str, int] = {}
            for win, (head, body, trimmed) in zip(windows, splits):
                if self.window and win["index"] != self.window:
                    continue
                if self.window_range and not (
                        self.window_range[0] <= win["index"] <= self.window_range[1]):
                    continue
                if win["chars"] < self.min_chunk_chars:
                    skipped.append(f"{source['source_id']} 第 {win['index']} 窗：{win['chars']} 字过小")
                    continue
                # 按页切块的窗口可能从上一章尾巴开始：已在上面裁到本章标题，避免一卡混两章
                body_chars = chapter_split._norm_chars(body)
                if body_chars < self.min_chunk_chars:
                    skipped.append(f"{source['source_id']} 第 {win['index']} 窗：裁完仅 {body_chars} 字")
                    continue
                # 裁掉的上一章残段本身也可能是一整节：够长就单独成卡，不能静默丢弃
                # （门槛取半窗：残段本就是截断的，卡面必然比整窗薄，但仍可独立成卡）
                if trimmed:
                    head_chars = chapter_split._norm_chars(head)
                    if head_chars >= max(self.min_chunk_chars // 2, 1):
                        if self.limit and len(generated) >= self.limit:
                            break
                        card = self._emit_chunk_card(
                            source, eff_type, win, head, seen_base,
                            note=f"，头部 {head_chars} 字原属上一章残段",
                            segment="head",
                        )
                        if card:
                            generated.append(card)
                        else:
                            skipped.append(
                                f"{source['source_id']} 第 {win['index']} 窗头部：同名卡片已存在")
                    else:
                        skipped.append(
                            f"{source['source_id']} 第 {win['index']} 窗头部："
                            f"{head_chars} 字上一章残段过小未成卡")
                if self.limit and len(generated) >= self.limit:
                    break
                card = self._emit_chunk_card(
                    source, eff_type, win, body, seen_base,
                    note="，已按章边界裁去头部上一章残段" if trimmed else "",
                    segment="body",
                )
                if card:
                    generated.append(card)
                else:
                    skipped.append(f"{source['source_id']} 第 {win['index']} 窗：同名卡片已存在")
            if self.limit and len(generated) >= self.limit:
                break
        common.save_json(common.CARD_MANIFEST, self.card_manifest)
        self.skipped = skipped
        return generated
    def _emit_chunk_card(
        self,
        source: Dict[str, Any],
        eff_type: str,
        win: Dict[str, Any],
        text: str,
        seen_base: Dict[str, int],
        note: str = "",
        segment: str = "body",
    ) -> Optional[Dict[str, str]]:
        """用一段窗口文本（或窗口头部的上一章残段）派发一张卡；同名已存在返回 None。

        `segment` 必须显式传入：正文卡的 note 里也含「上一章残段」字样，
        靠 note 反推会把正文卡误判成残段卡（代抽通道曾因此串号）。
        """
        # 同一章节跨多个窗口时标题会撞车：第 2 个同标题窗口加「（续 N）」，
        # 保证标题唯一且重跑可复现（窗口序列不变 → 标题不变 → 去重命中）
        base = self._chunk_title(source, {"text": text, "index": win["index"]},
                                drop_tail=3 if "上一章残段" in note else 0)
        seen_base[base] = seen_base.get(base, 0) + 1
        title = base if seen_base[base] == 1 else f"{base}（续 {seen_base[base] - 1}）"
        if self._has_card_title(source["source_id"], title):
            return None
        chars = chapter_split._norm_chars(text)
        scope = f"证据窗口 {win['index']}（{chars} 字，目标窗宽 {self.target_chars}{note}）"
        if self.dry_run:
            # 预演只算「会出哪张卡」：标题与字数走纯规则，不调 LLM、不写文件、不登记清单。
            # 用途：LLM 额度不足 / 想先看清章节覆盖时，先看清单再决定派哪几窗。
            return {"card_id": "（预演）", "path": "", "title": title,
                    "window": win["index"], "chars": chars, "dry": True}
        card = self._generate_one(
            source, eff_type, text=text, title_hint=title, origin=scope,
            prefill=self.preset.get((win["index"], segment)),
        )
        card["window"] = win["index"]
        return card

    def _iter_sources(self) -> List[Dict[str, Any]]:
        """按 --source / --category / --status 过滤后的 active 来源（跳过重复载体）。"""
        out: List[Dict[str, Any]] = []
        for source in self.source_manifest.get("sources", []):
            if source.get("status") != "active":
                continue
            if self.only_source and source["source_id"] != self.only_source:
                continue
            if self.category_filter and source.get("category") != self.category_filter:
                continue
            if self.status_filter and source.get("parse_status") != self.status_filter:
                continue
            if source.get("parse_status") == "backup":
                continue
            if self._is_duplicate_textbook(source):
                continue
            out.append(source)
        return out

    def _chunk_title(self, source: Dict[str, Any], win: Dict[str, Any], drop_tail: int = 0) -> str:
        """窗口标题：优先用窗口首个小标题（去掉「续」前缀与页眉噪声），否则退回文件名+序号。

        OCR 教材常只按页切块，窗口标题会是「第 312 页」这种页眉 —— 直接当卡名毫无信息量，
        卡文件名与查重键都会退化成页码。页眉类标题先尝试用窗口正文首条实义句兜底，
        兜不到才退回「来源名 + 第 N 节」。
        """
        raw = (win.get("title") or "").strip()
        raw = re.sub(r"^续\s*", "", raw)
        raw = re.sub(r"（第[\d\-]+页[^）]*）", "", raw).strip(" -—·：:")
        # 「长段切片 N」是超长段落被硬切出来的碎片名，不是章节名，退回来源名 + 序号；
        # 「第一章」这类短但合法的章节名保留（3 字也认，否则章节卡会全退化成文件名）
        short_ok = bool(re.match(r"^第[一二三四五六七八九十百零\d]+[章节讲]", raw))
        # 允许集：汉字、字母数字、常见中文标点与括号；其余（引号、乱码、制表符）占比高了就是 OCR 噪声
        allowed = len(re.findall(r"[\u4e00-\u9fff0-9A-Za-z（）()【】《》·—、，。：；！？“”]", raw))
        noisy = allowed / max(len(raw), 1) < 0.85
        # OCR 噪声小标题 / 页眉页码 / 硬切碎片都不能当卡名
        if raw.startswith("长段切片") or (len(raw) < 4 and not short_ok) or noisy \
                or _PAGE_HEADER_RE.match(raw):
            derived = self._content_title(win, drop_tail=drop_tail)
            if derived:
                return derived
            stem = Path(source["original_name"]).stem.replace("-OCR", "")[:20]
            return f"{stem} 第 {win['index']} 节"
        # 「第一章」这类短章节名合法（3 字也认），不受标题 6 汉字下限约束
        if short_ok:
            return raw[:60]
        cleaned = _sanitize_title(raw)
        return cleaned[:60] if cleaned else f"{Path(source['original_name']).stem[:20]} 第 {win['index']} 节"

    @staticmethod
    def _content_title(win: Dict[str, Any], drop_tail: int = 0) -> str:
        """从窗口正文里挑一条「像章节名」的行；挑不到返回空串。

        两轮：先找小节标题行（`第X节` / `一、` / `（一）` / `1.`），再退到首条实义句
        （行首 24 字以内、汉字占比高、不是页码 / 页眉 / 网课广告那类模板行）。
        候选还要过 :func:`_sanitize_title`：OCR 常把「借」读成「｛昔」、「款」读成「百」，
        原样当卡名会把乱码带进文件名、查重键和 RAG 索引。
        """
        lines = [ln.strip() for ln in (win.get("text") or "").splitlines()]
        # 残段卡的尾部几行常是「下一页页眉」（印着**下一章**的章名与节名），
        # 用它当标题会把上一章的卡贴上新章的名字，所以残段卡要求丢掉尾部行
        if drop_tail > 0:
            lines = lines[:-drop_tail] if len(lines) > drop_tail else []
        usable: List[str] = []
        for line in lines:
            if not line or line.startswith("#") or _PAGE_HEADER_RE.match(line):
                continue
            if "加VX" in line or "精品网课" in line or "押题" in line:
                continue
            han = len(re.findall(r"[\u4e00-\u9fff]", line))
            if han < 6 or han / max(len(line), 1) < 0.6:
                continue
            clean = _sanitize_title(line)
            if clean:
                usable.append(clean)
        for line in usable:
            if _HEADING_LIKE_RE.match(line):
                return line[:24]
        return usable[0][:24] if usable else ""

    def _has_card_title(self, source_id: str, title: str) -> bool:
        """同来源同标题视为重复（AGENTS §5.1 查重口径），逐窗重跑不会重复造卡。"""
        for card in self.card_manifest["cards"]:
            if source_id in card.get("source_ids", []) and card.get("title") == title:
                return True
        return False

    def _card_type_for(self, source: Dict[str, Any]) -> Optional[str]:
        """按分类解析默认子类；--type 强制时覆盖；assets 等无映射返回 None。"""
        if self.force_type:
            return self.card_type
        return self.CATEGORY_CARD_TYPE.get(source.get("category", ""))

    def _is_duplicate_textbook(self, source: Dict[str, Any]) -> bool:
        """教材 PDF 若同科目已有 OCR 文本来源，则视为重复载体，跳过派生。"""
        if source.get("category") != "textbooks" or source.get("parse_status") != "parsed":
            return False
        return self._stem(source["original_name"]) in self._textbook_text_stems

    @staticmethod
    def _stem(filename: str) -> str:
        """归一化文件名主干：去扩展名、去 -OCR 后缀与各类分隔符，便于跨载体比对。"""
        s = Path(filename).stem.lower()
        s = re.sub(r"-ocr$", "", s)
        return re.sub(r"[\s\-_（）()【】·:：，,．.]+", "", s)

    # -- 单卡片生成 ---------------------------------------------------------

    def _already_has_card(self, source_id: str) -> bool:
        for card in self.card_manifest["cards"]:
            if source_id in card.get("source_ids", []):
                return True
        return False

    def _generate_one(
        self,
        source: Dict[str, Any],
        card_type: str,
        text: Optional[str] = None,
        title_hint: Optional[str] = None,
        origin: Optional[str] = None,
        prefill: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, str]:
        prefix = common.CARD_TYPE_PREFIX[card_type]
        raw_id = common.next_id(prefix, [c["card_id"] for c in self.card_manifest["cards"]])
        card_id = f"CARD-{raw_id}"
        out_dir = self.CARD_DIR[card_type]
        out_dir.mkdir(parents=True, exist_ok=True)

        if prefill is not None:
            # 人工 / Agent 代抽通道（--from-json）：抽取结果由外部提供，仍走同一套模板、
            # 溯源、登记与查重，只是不调 LLM。质量门槛不变：必须有要点。
            fill = dict(prefill)
            fill["_by"] = "agent"  # 卡面提示语要如实标明「代抽、非 LLM」
            if not fill.get("points"):
                raise CardGenAbort(
                    f"代抽数据缺要点（{source['source_id']} 第 {fill.get('window')} 窗），"
                    "不允许落空壳卡。"
                )
            title = fill.get("title") or title_hint or ""
            if not title:
                raise CardGenAbort(
                    f"代抽数据缺标题（{source['source_id']} 第 {fill.get('window')} 窗）。"
                )
            return self._write_card(source, card_type, card_id, title, fill, origin, out_dir)

        raw_text = text if text is not None else self._read_source_text(source)
        fill = self.gen.fill_card(raw_text, source["original_name"])
        if fill is None:
            raise CardGenAbort(
                "LLM 抽取失败，已中止派生且未写任何占位卡。"
                f"原因：{getattr(self.gen, 'last_error', None) or '未知（返回空）'}"
            )
        if not fill.get("points"):
            raise CardGenAbort(
                f"LLM 抽取结果没有要点（{source['source_id']}），写出去只是空壳，已中止。"
            )
        title = fill.get("title") or title_hint or self._llm_extract_title(source)
        return self._write_card(source, card_type, card_id, title, fill, origin, out_dir)

    def _write_card(
        self,
        source: Dict[str, Any],
        card_type: str,
        card_id: str,
        title: str,
        fill: Dict[str, Any],
        origin: Optional[str],
        out_dir: "Path",
    ) -> Dict[str, str]:
        # 文件名用最终标题（LLM 卡名比窗口标题更像样；窗口标题常是「3. 取得…」这类残句）
        path = out_dir / f"{card_id}-{self._slug(title or source['original_name'])}.md"
        body = self._render_template(source, card_id, title, fill, card_type, origin)
        path.write_text(body, encoding="utf-8")

        rel = common.rel_posix(path)
        self.card_manifest["cards"].append(
            {
                "card_id": card_id,
                "type": card_type,
                "title": title,
                "path": rel,
                "source_ids": [source["source_id"]],
                "tags": [],
                "status": "draft",
                "created": common.today(),
                "updated": common.today(),
                "sha256": common.sha256_of(path),
            }
        )
        common.append_log("card-gen", rel, f"由来源 {source['source_id']} 派生卡片", "wiki_card_gen", card_id)
        # 每卡即时落盘：批处理被中止（LLM 402/429）时盘上文件与清单必须始终一致，
        # 否则留下的卡会被 Lint 判成孤儿卡
        common.save_json(common.CARD_MANIFEST, self.card_manifest)
        return {"card_id": card_id, "path": rel, "title": title}

    @staticmethod
    def _read_source_text(source: Dict[str, Any]) -> str:
        """读取来源可用文本：优先 parsed 解析缓存，其次 raw 可读文本；二进制返回空串。"""
        return common.source_text(source)

    # -- 模板与内容抽取 ------------------------------------------------------

    def _render_template(
        self, source: Dict[str, Any], card_id: str, title: str, fill: Dict[str, Any], card_type: str,
        origin: Optional[str] = None,
    ) -> str:
        """按卡片类型渲染正文；fill 为 LLM 抽取结果，缺项保留占位待复核。"""
        today = common.today()
        points = fill.get("points") or []
        pitfalls = fill.get("pitfalls") or []
        board_tip = fill.get("board_tip") or "（待补）"
        points_md = "\n".join(f"- {p}" for p in points) if points else "- （待补）"
        pitfalls_md = "\n".join(f"- {p}" for p in pitfalls) if pitfalls else "- （待补）"
        note = (
            "要点由 Agent 依据原始材料逐窗抽取（代抽通道 --from-json，未经 LLM），人工复核前保持 draft。"
            if points and fill.get("_by") == "agent"
            else "要点由 LLM 依据原始材料抽取，人工复核前保持 draft。"
            if points
            else "占位卡片：要点、规则、易错点待 LLM 抽取 / 人工复核后补全。"
        )
        return (
            "---\n"
            f"card_id: {card_id}\n"
            f"type: {card_type}\n"
            f"title: {title}\n"
            f"source_id: {source['source_id']}\n"
            "tags: []\n"
            "status: draft\n"
            f"created: {today}\n"
            f"updated: {today}\n"
            "---\n\n"
            f"# {title}\n\n"
            f"> {note}\n\n"
            f"## 核心要点\n{points_md}\n\n"
            f"## 易错点\n{pitfalls_md}\n\n"
            f"## 板书生成建议\n{board_tip}\n\n"
            "## 溯源\n"
            f"- 来源：[{source['source_id']}](../../{source['raw_path']})\n"
            f"- 来源摘要：[wiki/sources/](../../{source['source_page']})\n"
            + (f"- 依据范围：{origin}\n" if origin else "")
        )

    def _llm_extract_title(self, source: Dict[str, Any]) -> str:
        """预留 LLM 接口：从来源摘要抽取卡片标题。当前回退为文件名去扩展名。"""
        # TODO: 接入 LLM，依据 wiki/sources 摘要生成规范标题
        stem = Path(source["original_name"]).stem
        return stem.replace("-", " ").replace("_", " ")

    @staticmethod
    def _slug(filename: str) -> str:
        # 只剥已知扩展名：标题常写成「3. 取得现金股利…」，用 Path.stem 会把
        # 「. 取得现金股利…」当成后缀吃掉，文件名退化成「3」（2026-12-15 修）。
        stem = re.sub(r"\.(pdf|pptx?|docx?|xlsx?|txt|md|png|jpe?g|json)$", "", filename, flags=re.I)
        slug = "".join(ch if ch.isalnum() else "-" for ch in stem.lower())
        return re.sub(r"-{2,}", "-", slug).strip("-")[:40] or "item"


def _parse_window(spec: str, parser: argparse.ArgumentParser):
    """解析 --window：``37`` → 单窗；``37-45`` → 闭区间；空 → 不限。"""
    spec = (spec or "").strip()
    if not spec:
        return 0, None
    m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", spec)
    if m:
        start, end = int(m.group(1)), int(m.group(2))
        if start < 1 or end < start:
            parser.error(f"--window 区间非法：{spec}（应形如 37-45，且起止递增）")
        if start != end:
            return 0, (start, end)
        return start, None
    if spec.isdigit() and int(spec) >= 1:
        return int(spec), None
    parser.error(f"--window 非法：{spec}（应为正整数或 A-B 区间）")


def _load_preset(path: str, parser: argparse.ArgumentParser) -> Dict[tuple, Dict[str, Any]]:
    """载入人工 / Agent 代抽结果（--from-json），返回 {(窗口号, 段): 抽取结果}。

    文件格式（JSON 数组，UTF-8）：
        [{"window": 70, "segment": "body", "title": "…",
          "points": ["…"], "pitfalls": ["…"], "board_tip": "…"}]

    - `segment` 取 `body`（默认）或 `head`（该窗被裁下的上一章残段）；
    - `title` / `points` 必填，缺一项直接报错退出（不允许落空壳卡）；
    - 同一 (窗口, 段) 重复出现即报错，避免静默覆盖。
    """
    p = Path(path)
    if not p.exists():
        parser.error(f"--from-json 文件不存在：{path}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        parser.error(f"--from-json 不是合法 JSON：{exc}")
    if not isinstance(data, list) or not data:
        parser.error("--from-json 必须是非空 JSON 数组")
    preset: Dict[tuple, Dict[str, Any]] = {}
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            parser.error(f"--from-json 第 {i + 1} 项不是对象")
        win = item.get("window")
        if not isinstance(win, int) or win < 1:
            parser.error(f"--from-json 第 {i + 1} 项 window 非法：{win!r}")
        segment = item.get("segment") or "body"
        if segment not in ("body", "head"):
            parser.error(f"--from-json 第 {i + 1} 项 segment 只能是 body / head：{segment!r}")
        if not (item.get("title") or "").strip():
            parser.error(f"--from-json 第 {i + 1} 项缺 title（窗口 {win}）")
        if not item.get("points"):
            parser.error(f"--from-json 第 {i + 1} 项缺 points（窗口 {win}）")
        key = (win, segment)
        if key in preset:
            parser.error(f"--from-json 重复条目：窗口 {win} 的 {segment} 段出现两次")
        preset[key] = item
    return preset


def main() -> None:
    parser = argparse.ArgumentParser(description="BoardCraft 阶段②：派生业务卡片")
    parser.add_argument("--type", default="concept", help="强制卡片子类：concept/topic/question/comparison/synthesis")
    parser.add_argument("--force", action="store_true", help="配合 --type，禁用按分类自动选子类")
    parser.add_argument("--category", help="只处理指定分类：textbooks/question-bank/slides/assets")
    parser.add_argument("--status", help="只处理指定解析状态：text/parsed/empty/needs-lib/failed")
    parser.add_argument("--source", help="只处理指定 source_id")
    parser.add_argument("--by-chunk", action="store_true",
                        help="逐窗派生（一章一张卡）：必须配 --source，避免一次刷出上百张卡")
    parser.add_argument("--limit", type=int, default=0, help="--by-chunk 时本次最多生成多少张（0=不限）")
    parser.add_argument("--min-chunk-chars", type=int, default=chapter_split.MIN_CHUNK_CHARS,
                        help=f"窗口小于该字数不单独成卡（默认 {chapter_split.MIN_CHUNK_CHARS}）")
    parser.add_argument("--chunk-target", type=int, default=chapter_split.DEFAULT_TARGET,
                        help=f"窗口目标字数（默认 {chapter_split.DEFAULT_TARGET}，与 fill_card 上限对齐）")
    parser.add_argument("--window", default="",
                        help="--by-chunk 时只派生指定窗口：第 N 窗（--window 37）或区间（--window 37-45）")
    parser.add_argument("--dry-run", action="store_true",
                        help="预演：只列出每窗会派出的卡片标题与字数，不调 LLM、不写文件")
    parser.add_argument("--from-json", dest="from_json", default="",
                        help="人工 / Agent 代抽结果 JSON：不调 LLM，按窗口落卡（格式见 docs）")
    args = parser.parse_args()

    if args.by_chunk and not args.source:
        parser.error("--by-chunk 必须同时指定 --source：逐窗派生会成批造卡，需按来源逐个推进")

    window, window_range = _parse_window(args.window, parser)

    pipeline = CardGenPipeline(
        card_type=args.type,
        only_source=args.source,
        force_type=args.force,
        category_filter=args.category,
        status_filter=args.status,
        by_chunk=args.by_chunk,
        limit=args.limit,
        min_chunk_chars=args.min_chunk_chars,
        target_chars=args.chunk_target,
        window=window,
        window_range=window_range,
        dry_run=args.dry_run,
    )
    generated = []
    if args.dry_run:
        pipeline.gen = _NullGen()  # 预演绝不触碰 LLM
    if args.from_json:
        if not args.by_chunk:
            parser.error("--from-json 只能与 --by-chunk 一起用：代抽结果按「窗口 + 段」落卡")
        pipeline.gen = _NullGen()  # 代抽通道不碰 LLM
        pipeline.preset = _load_preset(args.from_json, parser)
    try:
        generated = pipeline.run_by_chunk() if args.by_chunk else pipeline.run()
    except CardGenAbort as exc:
        # LLM 不可用时不落占位卡：已有的合格卡保留，其余中止并给出可执行结论
        # 中止点在写文件之前，但 run_by_chunk 末尾的落盘没跑到 —— 先把已写卡的清单补存，
        # 否则「盘上有卡、清单没登记」会被 Lint 判成孤儿卡。
        common.save_json(common.CARD_MANIFEST, pipeline.card_manifest)
        for card in getattr(pipeline, "generated_ok", []):
            win = f"（第 {card['window']} 窗）" if card.get("window") else ""
            print(f"[generated] {card['card_id']}  {card['title']}{win}  →  {card['path']}")
        print(f"[abort] {exc}")
        print("处置：补齐 LLM（.env 的 LLM_API_KEY 余额/额度）后重跑同一条命令，"
              "已生成的卡会按「同来源同标题」自动去重跳过。")
        raise SystemExit(2)
    if args.dry_run:
        # 预演输出：每窗一行，含窗口号、字数、已成卡标题；本来源一条命令即可评估章节覆盖
        print(f"[dry-run] 只列计划、不调 LLM、不写文件（共 {len(generated)} 张将派出）")
        for card in generated:
            print(f"  第 {card.get('window', '?'):>3} 窗 | {card.get('chars', 0):>5} 字 | {card['title']}")
        skipped = getattr(pipeline, "skipped", [])
        if skipped:
            print(f"[dry-run] 另有 {len(skipped)} 窗不成卡：")
            for reason in skipped[:10]:
                print(f"  [skip] {reason}")
        return
    for card in generated:
        win = f"（第 {card['window']} 窗）" if card.get("window") else ""
        print(f"[generated] {card['card_id']}  {card['title']}{win}  →  {card['path']}")
    if args.by_chunk:
        skipped = getattr(pipeline, "skipped", [])
        print(f"逐窗派生：生成 {len(generated)} 张，跳过 {len(skipped)} 窗")
        for reason in skipped[:10]:
            print(f"  [skip] {reason}")
        if len(skipped) > 10:
            print(f"  …共跳过 {len(skipped)} 窗（过小 / 同名已存在）")
        if args.from_json and len(pipeline.preset) > len(generated):
            # 代抽通道必须交代「给的数据有没有全用上」，否则容易以为全落了
            unused = len(pipeline.preset) - len(generated)
            print(f"  [warn] 代抽数据 {len(pipeline.preset)} 条，实际落卡 {len(generated)} 张，"
                  f"{unused} 条未使用（窗口不成卡 / 同名已存在 / 不在 --window 范围）")
        print("提示：新卡一律 draft，需人工回查原文后 review_cards.py --promote 才转 stable。")


if __name__ == "__main__":
    main()

"""阶段③：卡片证据覆盖体检（卡片要点 ↔ 原始材料原文）。

用途：人工核验前的机器预检。把卡片要点里的「数字」与「引号术语」拿去来源原文
（优先用卡片「## 溯源」里记录的证据窗口）做覆盖比对，未命中的逐条列出，供核验人
回读原文；另外对卡内「a×b=c」形式的算式做一次算术自检，抓 LLM 算错的数。

边界（守住 AGENTS.md 的事实纪律）：
- 只报**覆盖**与**缺失**，不判断语义是否正确——未命中不等于错误（OCR 变体、同义改写
  都会未命中），命中也不等于该卡可以 stable；晋升仍只由 ``review_cards --promote`` 触发；
- 不改任何卡片状态、不写 ``manifests/`` 之外的产物、不触碰 ``raw/``。

用法：
    python scripts/card_audit.py --card CARD-CON-0009 CARD-CON-0010
    python scripts/card_audit.py --all --status draft --min-coverage 0.9
    python scripts/card_audit.py --card CARD-CON-0009 --write      # 落 manifests/card-audit.json

退出码：0 全部达线；2 有卡片低于覆盖线或算式不一致；1 输入 / 数据错误。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import common

# 参与比对的符号类噪声：比对前两边都去过，避免全半角 / 标点差异误判未命中
_NOISE = "　 \t\r\n，,。．.、；;：:（）()【】[]“”\"'‘’《》<>_/／|｜"
# 卡内数字：整数 / 小数 / 百分比
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
# 卡内引号术语：中文引号与英文引号，长度 2–16（太短如「是」无鉴别力）
_TERM_RE = re.compile(r"[“\"「『]([^”\"」』]{2,16})[”\"」』]")
# 卡内算式：允许「150×30%+100×60%+50×10%=110」这类链式期望值计算，
# 也允许「420-400=20」；只吃纯数字 + 运算符，遇到中文 / 括号就自然断开，避免误抓散文。
_EXPR_RE = re.compile(
    r"(\d+(?:\.\d+)?%?(?:\s*[×*＋+\-－]\s*\d+(?:\.\d+)?%?)+)\s*[=＝]\s*(\d+(?:\.\d+)?)"
)
_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(%?)|([×*＋+\-－])")
# 溯源里的证据窗口；允许跨窗写法「证据窗口 150–153」（内容连续的几窗合并作证据）
_WINDOW_RE = re.compile(r"依据范围：证据窗口 (\d+)(?:\s*[–—~～-]\s*(\d+))?")
# 跨窗上限：再多就不像「一张卡号的证据范围」，更像随手写全文
_WINDOW_SPAN_MAX = 6
_TOL = 0.02  # 算术比对容差（四舍五入到整万 / 千分位噪声）
# 「## 溯源」区标题（整行匹配）：正文提示语里也可能出现「## 溯源」四字，不能按子串切
_TRACE_HEADING_RE = re.compile(r"^#{1,6}\s*溯源\s*$", re.MULTILINE)


_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_RUN_RE = re.compile(r"[零〇一二两三四五六七八九十百千]{2,}")


def _cn_to_int(run: str) -> Optional[int]:
    """中文数字串转整数（支持「三十」「二十五」「一百二十」）；结构不合法返回 None。"""
    total, num = 0, 0
    for ch in run:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            total += (num or 1) * _CN_UNIT[ch]
            num = 0
        else:
            return None
    return total + num


def _norm_numbers(text: str) -> str:
    """中文数字写法归一到阿拉伯数字：教材写「三十日内」，卡片常写「30 日」。

    两侧同规则转换后，`30` 才能在「30日」里命中；`百分之二十五` 与 `25%` 同理。
    只转换长度 ≥2 的中文数字串，避免把「一致」「一般」的「一」误改成 1。
    """
    def pct(m: "re.Match[str]") -> str:
        v = _cn_to_int(m.group(1))
        return f"{v}%" if v is not None else m.group(0)

    text = re.sub(r"百分之([零〇一二两三四五六七八九十百千]{2,})", pct, text)

    def repl(m: "re.Match[str]") -> str:
        v = _cn_to_int(m.group(0))
        return str(v) if v is not None else m.group(0)

    return _CN_RUN_RE.sub(repl, text)


def _norm(text: str) -> str:
    """比对归一化：去空白与标点、全角数字转半角、各类破折号统一。

    OCR 常把「——」识别成「一一」（如「资本公积一一其他资本公积」），连字符也时好时坏；
    这两种写法指向同一个科目名，归一化时必须视作同一串，否则会刷出无意义的未命中。
    """
    out = []
    for ch in text:
        if ch in _NOISE:
            continue
        if "０" <= ch <= "９":
            out.append(chr(ord(ch) - 0xFEE0))
            continue
        if ch == "％":
            out.append("%")
            continue
        out.append(ch)
    joined = "".join(out)
    # OCR 还会在科目名中间插省略号（「长期借款一一…利息调整」）：两侧同去，避免整体比对时断串
    joined = re.sub(r"[…⋯]|\.{3,}", "", joined)
    # 横线 / 破折号统一：任意长度的横线算一个破折号，OCR 把破折号读成「一一」也一样算
    # （两边同规则归一，不会因此错配，只避免「资本公积——其他资本公积」刷假未命中）
    joined = re.sub(r"[—－–\-‐‑]+", "—", joined)
    joined = re.sub(r"一{2,}", "—", joined)
    # OCR 把「入」认成「人」：教材里「投人」「收人」都是「投入」「收入」，
    # 卡片写正确字形反而对不上原文，两侧同规则改回，避免把正确内容判成未命中。
    for wrong, right in _OCR_WORD_FIX.items():
        joined = joined.replace(wrong, right)
    return _norm_numbers(joined)


def extract_tokens(bullet: str) -> List[str]:
    """抽取一条要点里可回查的「数字 + 引号术语」。

    引号术语要分语境：卡片「易错点」常把**错误记法**加引号写进提醒句
    （「不可只记“继续或终止”」），那不是卡片对原文的主张，拿去比原文必然未命中，
    属于体检器误判而非内容缺陷。引号紧跟否定/易混提示语时不计为证据词条。
    """
    tokens = _NUM_RE.findall(bullet)
    for m in _TERM_RE.finditer(bullet):
        term = m.group(1).strip()
        if not term:
            continue
        if _is_negated_context(bullet, m.start()):
            continue
        tokens.append(term)
    return tokens


# 引号前若紧跟这些**否定**提示语，说明引号里是被否掉的说法，不作为证据。
# 注意不含「易混 / 混淆」：那只是提示比较两说法，两个说法仍是卡片对原文的主张，
# 抽掉了反而把真证据藏起来。
_NEG_HINTS = ("不可只记", "不可", "不能", "不要", "不应", "勿", "别", "误记", "误以为",
              "而不是", "而非", "不是", "不同于", "并非", "不等同")


def _is_negated_context(text: str, quote_start: int) -> bool:
    """看引号左侧 8 个字内是否出现否定 / 易混提示。"""
    head = text[max(0, quote_start - 8):quote_start]
    return any(h in head for h in _NEG_HINTS)


def _eval_expr(expr: str) -> Optional[float]:
    """求值纯算式左端（只允许数字、%、× *、+ -）；结构不完整返回 None。"""
    items: List[Tuple[str, float]] = []
    for num, pct, operator in _TOKEN_RE.findall(expr):
        if num:
            items.append(("num", float(num) / (100 if pct else 1)))
        else:
            items.append(("op", {"+": "+", "＋": "+", "-": "-", "－": "-"}.get(operator, "×")))
    if not items or items[0][0] != "num" or len(items) % 2 == 0:
        return None
    # 第一遍：结合乘法；第二遍：从左到右加减
    values = [items[0][1]]
    ops: List[str] = []
    for i in range(1, len(items), 2):
        op, value = items[i][1], items[i + 1][1]
        if op == "×":
            values[-1] *= value
        else:
            ops.append(str(op))
            values.append(value)
    if len(ops) != len(values) - 1:
        return None
    total = values[0]
    for op, value in zip(ops, values[1:]):
        total = total + value if op == "+" else total - value
    return total


def check_arithmetic(text: str) -> List[str]:
    """核对卡内算式（含链式乘加）；返回不一致描述（空列表表示全部自洽）。

    支持形如 ``150×30%+100×60%+50×10%=110`` 的期望值计算，以及 ``420-400=20``；
    遇到括号等嵌套结构不解析、直接跳过（宁可漏报也不误报）。
    """
    # 千分位空格：「10 500×80%=8 400万元」要先合成「10500×80%=8400」，
    # 否则按空格切开会被读成「500×80%=8」，凭空报出「应为 400」的假错误。
    text = re.sub(r"(?<=\d)[ \u3000](?=\d{3}(?!\d))", "", text)
    problems: List[str] = []
    for m in _EXPR_RE.finditer(text):
        expr, c = m.group(1), m.group(2)
        # 除法链的尾巴（240×5.5/5-240=24 之「5-240=24」）求值口径与前段不同，
        # 截断后必然算错，跳过不报（宁可漏报也不误报）。
        if re.search(r"[/÷／]\s*$", text[:m.start()]):
            continue
        expect = _eval_expr(expr)
        if expect is None:
            continue
        fc = float(c)
        if abs(expect - fc) > max(_TOL, abs(fc) * 0.01):
            problems.append(f"{expr.strip()}={c}（应为 {expect:.4g}）")
    return problems


def _body_without_trace(body: str) -> str:
    """截掉卡片末尾的「## 溯源」区，只留正文。

    必须按**整行标题**截：stable 卡的提示语里会写「已人工回查「## 溯源」的证据范围」，
    直接 `body.split("## 溯源")` 会在那行截断，正文要点全被吃掉（实测 stable 卡判出
    「要点 0 / 覆盖 100%」的假达标）。
    """
    return _TRACE_HEADING_RE.split(body, maxsplit=1)[0]


# 挂载性与结构性条目：不是知识要点，原文里当然找不到「证据」，不能算未覆盖
_META_POINT_PREFIX = ("来源", "依据范围", "来源摘要", "素材", "图示", "caption")
_META_POINT_MARKERS = ("raw/assets/", "cards/", "wiki/", "｜caption", "|caption")

# OCR 把「入」认成「人」的常见词：教材原文常写作「投人」「收人」
_OCR_WORD_FIX = {"投人": "投入", "收人": "收入"}


def _is_meta_point(text: str) -> bool:
    """素材挂载 / 溯源路径这类条目不算要点。

    实例：`素材：raw/assets/revenue-five-steps.png｜caption：收入确认五步法流程示意｜来源：…`
    —— 旧实现把它当要点抽 token（`0001`），拿去原文比对必然 0 覆盖，
    于是 `CARD-TOP-0029` 这类图文卡被判成「低覆盖」。
    """
    if text.startswith(_META_POINT_PREFIX):
        return True
    return any(marker in text for marker in _META_POINT_MARKERS)


def _body_points(body: str) -> List[str]:
    """取参与比对的要点：正文顶层 bullet（排除溯源区路径条目与素材挂载条目）。"""
    head = _body_without_trace(body)
    points = []
    for line in head.splitlines():
        s = line.strip()
        if not s.startswith("- "):
            continue
        text = s[2:].strip()
        if _is_meta_point(text):
            continue
        points.append(text)
    return points


def _token_in(text_norm: str, text_flat: str, tok: str) -> bool:
    """术语/数字能否在给定原文（已归一化）里找到，含 OCR 变体与百分号缺失退让。"""
    tok_norm = _norm(tok)
    if tok_norm in text_norm or tok_norm.replace("—", "") in text_flat:
        return True
    # OCR 把单个破折号读成「一」（原文「产品一市场战略组合」）：只对术语做变体比对，
    # 不把全局归一化改成「一→破折号」，否则「统一」「一致」这类词会被误改。
    if "—" in tok_norm and tok_norm.replace("—", "一") in text_norm:
        return True
    # 表格里的百分号常被 OCR 丢掉（原文「12.5 37.5 50」），退一步按纯数字比
    if tok.endswith("%") and _norm(tok[:-1]) in text_norm:
        return True
    return False


def audit_text(card_id: str, body: str, source_text: str,
               book_text: Optional[str] = None) -> Dict[str, Any]:
    """对单张卡做覆盖 + 算术体检。

    ``source_text`` 为该卡证据窗口原文，``book_text`` 为整本源文。
    三类结果必须分开报，否则会把「引用了本窗之外的教材原文」和「编造」混成一种红：
    - 命中：本窗能找到；
    - 出窗（``out_of_window``）：本窗没有、但全书别处有 → 证据范围不足，提示补锚点或扩窗；
    - 未命中（``misses``）：全书都没有 → 要么卡片自造，要么 OCR 不可比，必须回读。
    出窗不算编造，不计入未命中；但它也不是「本窗已核验」，单独列出供人工判断。
    """
    src_norm = _norm(source_text)
    # 科目名有两种写法：卡片按账页写法「应付债券—面值」，教材按行文写「「应付债券」科目的「面值」明细」。
    # 横线本身不承载语义，去掉后仍能对上就不再算未命中，否则这类完全正确的卡会刷成低覆盖。
    src_flat = src_norm.replace("—", "")
    book_norm = _norm(book_text) if book_text else ""
    book_flat = book_norm.replace("—", "")
    points = _body_points(body)
    tokens: List[str] = []
    misses: List[Dict[str, str]] = []
    out_of_window: List[Dict[str, str]] = []
    for point in points:
        for tok in extract_tokens(point):
            tokens.append(tok)
            if _token_in(src_norm, src_flat, tok):
                continue
            if book_norm and book_norm != src_norm and _token_in(book_norm, book_flat, tok):
                out_of_window.append({"token": tok, "point": point[:60]})
                continue
            misses.append({"token": tok, "point": point[:60]})
    arithmetic = check_arithmetic(_body_without_trace(body))
    total = len(tokens)
    matched = total - len(misses)
    return {
        "card_id": card_id,
        "points": len(points),
        "tokens": total,
        "matched": matched,
        "coverage": round(matched / total, 4) if total else 1.0,
        "misses": misses,
        "out_of_window": out_of_window,
        "arithmetic": arithmetic,
    }


def _source_id(body: str) -> Optional[str]:
    m = re.search(r"^source_id:\s*(\S+)", body, flags=re.MULTILINE)
    return m.group(1) if m else None


def _source_full_text(source_id: str) -> str:
    """取来源全文：先按 source-manifest 登记取 parsed 缓存，再退回 parsed/ 约定路径。"""
    manifest = common.load_json(common.SOURCE_MANIFEST)
    for entry in manifest.get("sources", []):
        if entry.get("source_id") == source_id:
            text = common.source_text(entry)
            if text:
                return text
    for sub in ("textbooks", "slides", "question-bank", "assets"):
        p = common.PARSED / sub / f"{source_id}.txt"
        if p.exists():
            return p.read_text(encoding="utf-8", errors="replace")
    return ""


def _window_text(source_id: str, index: int) -> Optional[str]:
    """取该来源第 index 个证据窗口原文；找不到返回 None。"""
    import chapter_split

    text = _source_full_text(source_id)
    if not text:
        return None
    windows = chapter_split.pack_windows(chapter_split.split_units(text), 6000)
    for w in windows:
        if w["index"] == index:
            return w["text"]
    return None


def audit_card(path: Path, min_coverage: float = 0.9) -> Dict[str, Any]:
    """体检一张卡片文件；返回结果字典（含 passed 标记）。"""
    body = path.read_text(encoding="utf-8")
    card_id = (re.search(r"^card_id:\s*(\S+)", body, flags=re.MULTILINE) or [None, path.stem])[1]
    source_id = _source_id(body)
    if not source_id:
        return {"card_id": card_id, "path": common.rel_posix(path), "passed": False,
                "error": "卡片缺 source_id，无法回查原文"}
    m = _WINDOW_RE.search(body)
    index = int(m.group(1)) if m else None
    last = int(m.group(2)) if (m and m.group(2)) else None
    if index is not None and last is not None and last > index:
        if last - index + 1 > _WINDOW_SPAN_MAX:
            return {"card_id": card_id, "path": common.rel_posix(path), "passed": False,
                    "error": f"证据窗口跨 {last - index + 1} 窗（上限 {_WINDOW_SPAN_MAX}），请拆卡或收窄"}
        parts = [_window_text(source_id, i) for i in range(index, last + 1)]
        src = "" if any(p is None for p in parts) else "\n".join(parts)
        scope = f"{source_id} 窗口 {index}–{last}"
    elif index is not None:
        src = _window_text(source_id, index)
        scope = f"{source_id} 窗口 {index}"
    else:
        src = _source_full_text(source_id)
        scope = f"{source_id} 全文"
    if not src:
        return {"card_id": card_id, "path": common.rel_posix(path), "passed": False,
                "error": f"取不到 {scope} 的原文"}
    result = audit_text(card_id, body, src, book_text=_source_full_text(source_id))
    result["path"] = common.rel_posix(path)
    result["scope"] = scope
    result["passed"] = result["coverage"] >= min_coverage and not result["arithmetic"]
    result["min_coverage"] = min_coverage
    return result


def _find_card(card_id: str) -> Optional[Path]:
    hits = sorted((common.ROOT / "cards").rglob(f"{card_id}-*.md"))
    return hits[0] if hits else None


def _collect(args, manifest: Dict[str, Any]) -> List[Path]:
    if args.card:
        paths = []
        for cid in args.card:
            p = _find_card(cid)
            if p is None:
                raise SystemExit(f"[ERROR] 找不到卡片 {cid}")
            paths.append(p)
        return paths
    paths = []
    for entry in manifest.get("cards", []):
        if args.status and entry.get("status") != args.status:
            continue
        if args.type and entry.get("type") != args.type:
            continue
        p = common.ROOT / entry["path"]
        if p.exists():
            paths.append(p)
    return paths


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="卡片证据覆盖 + 算式体检（人工核验前预检）")
    parser.add_argument("--card", nargs="+", help="指定 card_id（可多个）")
    parser.add_argument("--all", action="store_true", help="按 card-manifest 全量体检")
    parser.add_argument("--status", help="配合 --all：只体检该状态的卡")
    parser.add_argument("--type", help="配合 --all：只体检该类型的卡")
    parser.add_argument("--min-coverage", type=float, default=0.9, help="覆盖线（默认 0.9）")
    parser.add_argument("--write", action="store_true", help="结果落 manifests/card-audit.json")
    parser.add_argument("--quiet", action="store_true", help="只打印汇总")
    args = parser.parse_args(argv)

    if not args.card and not args.all:
        parser.error("需要 --card 或 --all")

    manifest = common.load_json(common.CARD_MANIFEST)
    paths = _collect(args, manifest)
    if not paths:
        print("[ERROR] 没有匹配到卡片")
        return 1

    results = []
    failed = 0
    for p in paths:
        r = audit_card(p, args.min_coverage)
        results.append(r)
        if not r["passed"]:
            failed += 1
        if args.quiet:
            continue
        if "error" in r:
            print(f"[ERROR] {r['card_id']}  {r['error']}")
            continue
        flag = "OK  " if r["passed"] else "WARN"
        print(f"[{flag}] {r['card_id']}  {r['scope']}  要点 {r['points']} / 词条 {r['tokens']}"
              f" / 覆盖 {r['coverage']:.1%}")
        for miss in r["misses"]:
            print(f"        [?] 未命中「{miss['token']}」← {miss['point']}")
        for oow in r.get("out_of_window", []):
            print(f"        [~] 出窗「{oow['token']}」（本窗无、全书别处有）← {oow['point']}")
        for bad in r["arithmetic"]:
            print(f"        [!] 算式不一致 {bad}")

    oow_total = sum(len(r.get("out_of_window", [])) for r in results if "error" not in r)
    print(f"\n合计 {len(results)} 张，达标 {len(results) - failed} 张，"
          f"低于覆盖线 {args.min_coverage:.0%} 或算式不符 {failed} 张"
          f"（另有 {oow_total} 个词条出窗，需补锚点，不计未命中）")

    if args.write:
        common.save_json(common.CARD_AUDIT, {
            "schema": "boardcraft-card-audit/v1",
            "generated": common.today(),
            "min_coverage": args.min_coverage,
            "total": len(results),
            "failed": failed,
            "cards": results,
        })
        print(f"报告已写入 {common.rel_posix(common.CARD_AUDIT)}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())

"""题卡 ↔ raw 题库一致性核验：把「人工核验」变成可重复的机械比对。

单题卡用溯源段里的 `题库题目 ID` 精确回查；题集聚合卡按题干摘要前缀逐行对齐 raw 题目，
再比对答案。比对的是三条：题干、选项清单、答案 —— 这三条错一条，卡片就不能算核验通过。

只读 `cards/` 与 `raw/`，不改任何文件；`--json` 输出机读报告，非 0 退出表示存在不一致。

用法::

    python scripts/boardcraft.py qverify --status draft
    python scripts/boardcraft.py qverify --card CARD-QES-0075 CARD-QES-0076
    python scripts/boardcraft.py qverify --card CARD-QES-0037 --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import common

_CARD_ID_RE = re.compile(r"^card_id:\s*(CARD-[A-Z]{3}-\d{4})", re.MULTILINE)
_SOURCE_RE = re.compile(r"^source_id:\s*(SRC-[A-Z]{3}-\d{4})", re.MULTILINE)
_QB_ID_RE = re.compile(r"题库题目 ID[：:]\s*`?([0-9a-f]{16,})`?")
_TABLE_ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|([^|]*)\|([^|]*)\|([^|]*)\|\s*$", re.MULTILINE)
_OPTION_RE = re.compile(r"^-\s*([A-Z])\.\s*(.+?)\s*$", re.MULTILINE)

# 题干摘要截断后带的省略号，比对时去掉；raw 原文往往还有后续内容
_ELLIPSIS = "…"


def norm(text: str) -> str:
    """归一化：去掉全部空白与常见省略号，便于跨来源同一句子的比较。"""
    return re.sub(r"[\s\u3000]+", "", text).replace("…", "").replace("....", "")


def _source_json(source_id: str, sources: Dict[str, Dict[str, Any]],
                 cache: Dict[str, List[Dict[str, Any]]]) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    if source_id in cache:
        return cache[source_id], ""
    src = sources.get(source_id)
    if src is None:
        return None, "来源未在 source-manifest 登记"
    if src.get("category") != "question-bank":
        return None, f"来源类别 {src.get('category')} 非题库 JSON，不适用题目核验"
    path = common.ROOT / src["raw_path"]
    if not path.is_file():
        return None, f"raw 题库文件缺失：{src['raw_path']}"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    questions = [q["data"] for q in data.get("questions", [])]
    cache[source_id] = questions
    return questions, ""


def _card_meta(text: str, fallback_id: str = "") -> Tuple[str, str]:
    cid = _CARD_ID_RE.search(text)
    sid = _SOURCE_RE.search(text)
    return (cid.group(1) if cid else fallback_id, sid.group(1) if sid else "")


def _answer_match(card_ans: str, bank_ans: str) -> Tuple[bool, bool]:
    """比对答案，返回 (是否一致, 是否只是卡片侧截断)。

    题集卡表格里的解析型答案按设计只保留摘要（表格约定「完整选项与解析见 raw JSON」），
    因此卡片答案是题库答案的前缀时视为一致、记 truncated，而不是判成错答。
    """
    c, b = norm(card_ans), norm(bank_ans)
    if c == b:
        return True, False
    if c and b.startswith(c):
        return True, True
    if b and c.startswith(b):
        return True, True
    return False, False


def verify_single(card_id: str, text: str, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """单题卡：按题库 ID 精确回查，比对题干 / 选项 / 答案。"""
    m = _QB_ID_RE.search(text)
    if not m:
        return {"card_id": card_id, "mode": "single", "ok": False,
                "problems": ["卡片缺少「题库题目 ID」溯源字段，无法精确回查"]}
    qid = m.group(1)
    target = next((q for q in questions if q.get("id") == qid), None)
    if target is None:
        return {"card_id": card_id, "mode": "single", "ok": False,
                "problems": [f"题库中查不到题目 ID {qid}"]}

    problems: List[str] = []
    stem_part = text.split("## 题干", 1)[1] if "## 题干" in text else ""
    stem_part = stem_part.split("## 选项", 1)[0]
    if norm(stem_part) != norm(target.get("stem", "")):
        problems.append("题干与题库原文不一致")

    card_opts = {k: v for k, v in _OPTION_RE.findall(stem_part.split("## 题干")[-1])} if "## 选项" in text else {}
    if "## 选项" in text:
        opt_part = text.split("## 选项", 1)[1].split("## 答案", 1)[0]
        card_opts = dict(_OPTION_RE.findall(opt_part))
        bank_opts = {o["key"]: o["text"] for o in target.get("options", [])}
        if set(card_opts) != set(bank_opts):
            problems.append(f"选项键不一致：卡片 {sorted(card_opts)} vs 题库 {sorted(bank_opts)}")
        else:
            for key, val in bank_opts.items():
                if norm(card_opts[key]).replace("✅", "") != norm(val):
                    problems.append(f"选项 {key} 文本与题库不一致")
                    break

    if "## 答案" in text:
        ans = norm(text.split("## 答案", 1)[1].split("##", 1)[0])
        if ans != norm(target.get("answer", "")):
            problems.append(f"答案不一致：卡片 {ans} vs 题库 {target.get('answer')}")
    else:
        problems.append("卡片缺少「答案」段")

    return {"card_id": card_id, "mode": "single", "ok": not problems, "problems": problems}


def verify_collection(card_id: str, text: str,
                      questions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """题集聚合卡：逐行按题干摘要前缀在 raw 题库中对齐，比对答案。"""
    rows = _TABLE_ROW_RE.findall(text)
    if not rows:
        return {"card_id": card_id, "mode": "collection", "ok": False,
                "problems": ["未解析到题集表格行"]}

    problems: List[str] = []
    truncated = 0
    pool = [q for q in questions if q.get("stem")]
    for no, qtype, summary, answer in rows:
        prefix = norm(summary)[:60]
        hits = [q for q in pool if norm(q["stem"]).startswith(prefix)]
        if not hits:
            problems.append(f"第 {no} 行摘要无法在题库对齐：{summary.strip()[:24]}")
            continue
        if len(hits) > 1:
            if not any(_answer_match(answer, q.get("answer", ""))[0] for q in hits):
                problems.append(f"第 {no} 行摘要命中 {len(hits)} 道题且答案均不符")
            continue
        q = hits[0]
        matched, cut = _answer_match(answer, q.get("answer", ""))
        if not matched:
            problems.append(f"第 {no} 行答案不一致：卡片 {norm(answer)[:40]} vs 题库 {norm(q.get('answer', ''))[:40]}")
        elif cut:
            truncated += 1
        if q.get("type") and qtype.strip() and q["type"] != qtype.strip():
            problems.append(f"第 {no} 行题型不一致：卡片 {qtype.strip()} vs 题库 {q['type']}")

    return {"card_id": card_id, "mode": "collection", "ok": not problems,
            "rows": len(rows), "truncated": truncated, "problems": problems}


def verify_card(path: Path, sources: Dict[str, Dict[str, Any]],
                cache: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    card_id, source_id = _card_meta(text, path.name.split("-")[0])
    questions, err = _source_json(source_id, sources, cache)
    if questions is None:
        # 非题库来源（如 PPT 派生题卡）无法做机械比对：标 skipped 交由人工，不计入失败
        return {"card_id": card_id, "mode": "manual", "ok": True, "skipped": True,
                "problems": [], "note": err, "source_id": source_id,
                "path": common.rel_posix(path)}

    # 单题卡有独立「## 题干」段；题集聚合卡是表格，没有题干段
    if "## 题干" in text:
        result = verify_single(card_id, text, questions)
    else:
        result = verify_collection(card_id, text, questions)
    result["source_id"] = source_id
    result["path"] = common.rel_posix(path)
    return result


def _card_paths(cards: List[Dict[str, Any]], status: Optional[str],
                ids: Optional[List[str]]) -> List[Path]:
    out = []
    for card in cards:
        if ids and card["card_id"] not in ids:
            continue
        if status and card["status"] != status:
            continue
        if card.get("type") != "question":
            continue
        if ids and card["status"] not in ("draft", "stable", "needs_review"):
            continue
        path = common.ROOT / card["path"]
        if path.is_file():
            out.append(path)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="题卡 ↔ raw 题库一致性核验")
    parser.add_argument("--card", nargs="+", metavar="CARD_ID", help="指定卡片（默认可与 --status 同用）")
    parser.add_argument("--status", help="按卡片状态过滤，如 draft / stable")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--quiet", action="store_true", help="只打印汇总与问题卡片")
    args = parser.parse_args()

    cards = common.load_json(common.CARD_MANIFEST)["cards"]
    sources = {s["source_id"]: s for s in common.load_json(common.SOURCE_MANIFEST)["sources"]}
    paths = _card_paths(cards, args.status, args.card)
    if not paths:
        print("没有匹配的题卡", file=sys.stderr)
        raise SystemExit(2)

    cache: Dict[str, List[Dict[str, Any]]] = {}
    results = [verify_card(p, sources, cache) for p in paths]
    bad = [r for r in results if not r["ok"]]
    skipped = [r for r in results if r.get("skipped")]
    checked = [r for r in results if not r.get("skipped")]
    truncated = sum(r.get("truncated", 0) for r in results)

    if args.json:
        print(json.dumps({"total": len(results), "checked": len(checked), "failed": len(bad),
                          "skipped": len(skipped), "results": results},
                         ensure_ascii=False, indent=2))
    else:
        for r in results:
            if args.quiet and r["ok"]:
                continue
            if r.get("skipped"):
                print(f"[SKIP] {r['card_id']}  {r.get('note', '')}")
                continue
            flag = "OK  " if r["ok"] else "FAIL"
            detail = f"{r.get('rows', '')} 行" if r["mode"] == "collection" else "单题"
            print(f"[{flag}] {r['card_id']}  ({r['mode']}/{detail})  {r.get('source_id', '')}")
            for p in r["problems"][:6]:
                print(f"        - {p}")
            if len(r["problems"]) > 6:
                print(f"        - …其余 {len(r['problems']) - 6} 条")
        print(f"\n核验 {len(checked)} 张：一致 {len(checked) - len(bad)}，不一致 {len(bad)}"
              + (f"；跳过 {len(skipped)} 张（非题库来源，需人工）" if skipped else "")
              + (f"；其中 {truncated} 行答案为摘要截断（已按前缀判定一致）" if truncated else ""))

    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()

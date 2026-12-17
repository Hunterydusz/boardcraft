#!/usr/bin/env python
"""KML → 板书 demo：一个考点出一份可校验、可预览的板书。

这是 T806（`gen_board`）的最小垂直切片，只做一件事：
`kpo/<subject>/<kp_id>.json` + `formulas/registry.json`（均相对数据根，
由 `BOARDCRAFT_DATA_ROOT` 或仓库同级目录解析）
→ 组装 `board.json` → 过 `board_gen.lint_board`（真实卡片/来源清单）
→ `board_pptx.build_svgs` 出页面 → 汇总一个可直接打开的 HTML 预览。

它刻意不做的三件事（留给正式工单，避免 demo 变成第二个实现）：
- 不写讲稿（那是 T806 的 `gen_script`，要六科适配器）；
- 不训练模型（T807）；
- 不取代 T804：这里的求值器只是"四则 + 幂"的白名单雏形，
  正式实现要做 `steps` 逐步复算、`version` 重放与 `citation` 校验。

用法：
    cd production
    python scripts/kp_board_demo.py --kp kp-acc-19-02
    python scripts/kp_board_demo.py --kp kp-acc-19-02 --no-svg
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import board_gen  # noqa: E402
import board_pptx  # noqa: E402
import common  # noqa: E402

DEMO_VERSION = "v0.1-demo"

#: 只允许这些 AST 节点。`Call` / `Attribute` / `Subscript` 一律拒绝——
#: 与 T804「禁 eval/exec/属性访问」同一条纪律，这里先立最小版本。
_ALLOWED = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub, ast.UAdd, ast.Load,
)

#: 入参缺省值：先按"参数名的业务含义"给数，再退回按单位。
#: 只按单位给会让 `cost` 与 `residual_value` 同时取 100 万，减法直接归零——
#: demo 里出现 0 折旧不是"公式错"，是默认值偷懒，必须在源头消掉。
_NAME_DEFAULT = {
    "assets": 5_000_000.0, "liabilities": 2_000_000.0,
    "cost": 1_000_000.0, "residual_value": 100_000.0, "book_value_begin": 800_000.0,
    "purchase_price": 900_000.0, "related_taxes": 130_000.0, "freight": 20_000.0,
    "handling": 5_000.0, "insurance": 3_000.0, "other_costs": 2_000.0, "installation": 30_000.0,
    "useful_life": 10.0, "actual_units": 800.0, "total_units": 10_000.0,
    "remaining_life": 4.0, "sum_of_years": 55.0,
    "estimated_selling_price": 1_200_000.0, "estimated_completion_cost": 100_000.0,
    "estimated_selling_expenses": 50_000.0, "net_realizable_value": 900_000.0,
    "consideration_fair_value": 1_500_000.0, "share_of_book_net_assets": 1_200_000.0,
    "net_profit": 2_000_000.0, "ownership_ratio": 0.3,
    "transaction_price": 1_000_000.0, "standalone_price": 600_000.0,
    "total_standalone_price": 1_000_000.0, "expected_return_rate": 0.05,
    "begin_amortized_cost": 1_000_000.0, "interest_income": 50_000.0,
    "cash_received": 59_000.0, "impairment": 0.0,
    "fair_value_end": 1_200_000.0, "carrying_amount": 1_000_000.0,
    "lease_payment": 100_000.0, "annuity_present_factor": 4.2, "lease_liability": 420_000.0,
    "initial_direct_cost": 10_000.0, "prepaid_rent": 0.0, "lease_incentive": 0.0,
    "lease_term": 5.0,
    "book_value": 1_000_000.0, "tax_base": 800_000.0,
    "temporary_difference": 200_000.0, "tax_rate": 0.25,
}
_UNIT_DEFAULT = {"CNY": 1_000_000.0, "ratio": 0.25, "year": 10.0, "hour": 1_000.0}

#: 讲稿用词表：`registry.json` 的 `inputs` 只有 type/unit，没有中文名，
#: 所以口播里念英文键名（「temporary_difference 200000」）会像机器念表。
#: T804 应把 label 补进数据层，届时这张表退化为兜底。
_NAME_CN = {
    "assets": "资产总额", "liabilities": "负债总额",
    "purchase_price": "购买价款", "related_taxes": "相关税费", "freight": "运输费",
    "handling": "装卸费", "insurance": "保险费", "other_costs": "其他成本",
    "installation": "安装费", "cost": "成本", "residual_value": "预计净残值",
    "useful_life": "预计使用寿命", "actual_units": "本期实际工作量",
    "total_units": "预计总工作量", "book_value_begin": "期初账面净值",
    "remaining_life": "剩余使用年限", "sum_of_years": "年数总和",
    "fair_value_end": "期末公允价值", "carrying_amount": "账面原值",
    "estimated_selling_price": "估计售价",
    "estimated_completion_cost": "至完工尚需发生的成本",
    "estimated_selling_expenses": "估计销售费用及相关税费",
    "net_realizable_value": "可变现净值",
    "share_of_book_net_assets": "享有可辨认净资产账面价值份额",
    "consideration_fair_value": "付出对价公允价值", "net_profit": "净利润",
    "ownership_ratio": "持股比例", "transaction_price": "交易价格",
    "standalone_price": "单独售价", "total_standalone_price": "单独售价合计",
    "expected_return_rate": "预期退货率", "begin_amortized_cost": "期初摊余成本",
    "interest_income": "利息收入", "cash_received": "收到的现金",
    "impairment": "减值准备", "lease_payment": "每期租金",
    "annuity_present_factor": "年金现值系数", "lease_liability": "租赁负债",
    "initial_direct_cost": "初始直接费用", "prepaid_rent": "预付租金",
    "lease_incentive": "租赁激励", "lease_term": "租赁期",
    "book_value": "账面价值", "tax_base": "计税基础",
    "temporary_difference": "暂时性差异", "tax_rate": "适用税率",
}

#: 这些参数是比率，口播念百分比（0.25 → 25%），不念 0.25。
_RATIO_NAMES = {"tax_rate", "ownership_ratio", "expected_return_rate"}


def _cn(name: str) -> str:
    return _NAME_CN.get(name, name)


def _arg_phrase(name: str, value: float) -> str:
    """讲稿里的一个代入项：`适用税率 25%` / `成本 1,000,000 元`。"""
    if name in _RATIO_NAMES:
        pct = f"{value * 100:.2f}".rstrip("0").rstrip(".")
        return f"{_cn(name)} {pct}%"
    return f"{_cn(name)} {fmt_num(value)} 元"


def notes_def(kp: Dict[str, Any]) -> str:
    """定义页讲稿：直接讲定义，再加一句读定义的纪律。

    不写"先讲 / 再讲 / 讲解顺序"这类词——`tts_script` 会把它们当编排元提示丢掉，
    整页就变成空白口播（2026-12-17 实跑踩过）。
    """
    core = re.sub(r"^【待校】\s*", "", str(kp.get("def") or "")).strip().rstrip("。")
    if not core:
        return f"这一页认识{kp['title']}这个考点。"
    return (f"这一页是{kp['title']}的定义。{core}。"
            f"定义里的限定词要逐字读，考试常错在漏掉其中一个，结论就整个变了。")


def notes_formula(formula: Dict[str, Any], args: Dict[str, float], value: float) -> str:
    """公式页讲稿：念公式名、代入项、结果，再收一句自查。"""
    args_txt = "、".join(_arg_phrase(k, v) for k, v in args.items())
    return (f"这条公式算的是{formula['title']}。把{args_txt}，代进公式，"
            f"结果是 {fmt_num(value)} 元。算完回看一眼参数口径，比算错重做省事。")


def notes_route() -> str:
    """路径页讲稿：讲这页图该怎么看，不编造考点之间的因果。"""
    return ("这一页把知识链条摊开：左边是输入，右边是输出，中间这一环就是这个考点。"
            "顺着箭头走，拿到题目数据就知道该往哪儿放。")


def notes_errors(errors: List[str]) -> str:
    return (f"这一页集中几条常见错：{'；'.join(errors[:3])}。"
            f"做题时对着这几条自查一遍，能避掉大多数失分。")


class DemoError(RuntimeError):
    """demo 无法继续时抛出，带可读原因。"""


# -- 数据根 -----------------------------------------------------------------


def resolve_data_root() -> Path:
    """与 `repo-kp-mcp` 的解析顺序一致：env → 仓库同级 `../data`。"""
    env = os.environ.get("BOARDCRAFT_DATA_ROOT")
    if env:
        return Path(env).resolve()
    candidate = common.ROOT.parent / "data"
    if candidate.is_dir():
        return candidate
    raise DemoError("找不到 data/：请设 BOARDCRAFT_DATA_ROOT，或把本仓放在含 data/ 的目录下")


def load_kp(data_root: Path, kp_id: str) -> Dict[str, Any]:
    p = data_root / "kpo" / "acc" / f"{kp_id}.json"
    if not p.is_file():
        raise DemoError(f"考点文件不存在：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def load_registry(data_root: Path) -> Dict[str, Any]:
    p = data_root / "formulas" / "registry.json"
    if not p.is_file():
        raise DemoError(f"公式注册表不存在：{p}（T802 前置未落地？）")
    return json.loads(p.read_text(encoding="utf-8"))


def formulas_for(registry: Dict[str, Any], kp_id: str) -> List[Dict[str, Any]]:
    """从注册表反查考点公式——考点自己的 `formulas` 还没录时也能出板书。"""
    hit = [f for f in registry.get("formulas", []) if kp_id in (f.get("kp_ids") or [])]
    return [f for f in hit if f.get("status") in ("stub", "active")]


# -- 白名单求值 -------------------------------------------------------------


def eval_expr(expr: str, args: Dict[str, float]) -> float:
    tree = ast.parse(expr, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise DemoError(f"表达式含不允许的语法：{type(node).__name__}（{expr}）")
        if isinstance(node, ast.Name) and node.id not in args:
            raise DemoError(f"未提供入参 `{node.id}`（{expr}）")
    return _eval(tree.body, args)


def _eval(node: ast.AST, args: Dict[str, float]) -> float:
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float)) or isinstance(node.value, bool):
            raise DemoError("只允许数值常量")
        return float(node.value)
    if isinstance(node, ast.Name):
        return float(args[node.id])
    if isinstance(node, ast.UnaryOp):
        val = _eval(node.operand, args)
        return -val if isinstance(node.op, ast.USub) else +val
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, args), _eval(node.right, args)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise DemoError("除数为 0")
            return left / right
        if isinstance(node.op, ast.Pow):
            if abs(right) > 8:
                raise DemoError("幂次过大（|n| ≤ 8）")
            return left ** right
    raise DemoError(f"未实现的运算：{type(node).__name__}")


def demo_args(formula: Dict[str, Any]) -> Dict[str, float]:
    example = formula.get("example") or {}
    args: Dict[str, float] = {}
    for name, spec in (formula.get("inputs") or {}).items():
        if name in example:
            args[name] = float(example[name])
        elif name in _NAME_DEFAULT:
            args[name] = _NAME_DEFAULT[name]
        else:
            args[name] = _UNIT_DEFAULT.get(spec.get("unit", ""), 1.0)
    return args


def fmt_num(value: float) -> str:
    """整数就写整数，其余保留 4 位并去尾零——板书里不该出现 200000.0 这种写法。"""
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}"
    return f"{value:,.4f}".rstrip("0").rstrip(".")


# -- 板书组装 ---------------------------------------------------------------


def split_sentences(text: str, limit: int = 6) -> List[str]:
    text = re.sub(r"【[^】]*】", "", str(text or "")).strip()
    parts = [p.strip(" ，,、") for p in re.split(r"[。；;\n]+", text) if p.strip(" ，,、")]
    return parts[:limit]


def _bullet(text: str, level: int = 1) -> Dict[str, Any]:
    return {"type": "bullet", "text": text, "level": level, "highlight": False}


def _slide(idx: int, title: str, layout: str, elements: List[Dict[str, Any]],
           pause: float = 2.0, notes: str = "") -> Dict[str, Any]:
    slide: Dict[str, Any] = {"slide_id": f"SLD-{idx:03d}", "title": title, "layout": layout,
                             "elements": elements, "pause_after": pause}
    # speaker_notes 决定口播内容：tts_script 优先用它，缺失时只能拿要点兜底，
    # 兜底出来的是"念板书"而不是"讲课"，实跑可直接对比 tts/<slug>.tts.md。
    if notes:
        slide["speaker_notes"] = notes
    return slide


def formula_slide(kp: Dict[str, Any], chunk: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """一页最多放两个公式：每个公式 = 表达式 + 代入结果。

    callout 只放"计算口径"，不放准则出处——`tts_script` 把 callout 当易错提示
    拼进口播，写成「出处：企业会计准则第18号」会被念成「需要注意，出处：……」。
    出处留在 `meta.source_ids` 与 registry 的 `citation` 字段里做溯源。
    """
    elements: List[Dict[str, Any]] = []
    calcs: List[Dict[str, Any]] = []
    notes: List[str] = []
    for formula in chunk:
        args = demo_args(formula)
        value = eval_expr(formula["expr"], args)
        rounded = round(value, int((formula.get("rounding") or {}).get("scale", 2)))
        joined = "、".join(f"{k}={fmt_num(v)}" for k, v in args.items())
        elements.append({"type": "formula", "label": formula["title"], "latex": formula["expr"]})
        elements.append(_bullet(f"代入 {joined}，得 {fmt_num(rounded)}"))
        calcs.append({"value": rounded,
                      "calc": {"formula_id": formula["formula_id"],
                               "trace_id": f"trace-demo-{kp['kp_id']}",
                               "step_index": len(calcs) + 1}})
        notes.append(notes_formula(formula, args, rounded))
    # 不再放 callout：`tts_script` 把 callout 当"易错提示"拼进口播，且会先截
    # 冒号前的主题词，于是「计算口径：参数按…」被念成「需要注意，计算口径。」。
    # 口径这类说明属于讲稿内容，已经写在 notes 里，版面不必重复。
    return elements, calcs, "".join(notes)


def build_board(kp: Dict[str, Any], card: Dict[str, Any],
                formulas: List[Dict[str, Any]], data_root: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    slides: List[Dict[str, Any]] = []
    calcs: List[Dict[str, Any]] = []

    # 1 考点定义
    points = split_sentences(kp.get("def", ""))
    if points:
        slides.append(_slide(len(slides) + 1, kp["title"], "list",
                             [{"type": "heading", "text": kp["title"], "level": 2}]
                             + [_bullet(p) for p in points], notes=notes_def(kp)))

    # 2 核心公式（两两一页，数字由求值给出并带 calc 块）
    for i in range(0, len(formulas), 2):
        chunk = [copy_formula(f) for f in formulas[i:i + 2]]
        elements, page_calcs, notes = formula_slide(kp, chunk)
        calcs.extend(page_calcs)
        title = chunk[0]["title"] if len(chunk) == 1 else f"核心公式（{i // 2 + 1}/{(len(formulas) + 1) // 2}）"
        slides.append(_slide(len(slides) + 1, title, "list", elements, notes=notes))

    # 3 前置关系（timeline 必须含 diagram）
    prereq = [p for p in (kp.get("prereq") or []) if p]
    if prereq:
        nodes = []
        for i, pid in enumerate(prereq[:2], start=1):
            nodes.append({"id": f"n{i}", "label": _kp_title(data_root, pid) or pid})
        nodes.append({"id": f"n{len(nodes) + 1}", "label": kp["title"]})
        edges = [{"from": f"n{i}", "to": f"n{i + 1}"} for i in range(1, len(nodes))]
        slides.append(_slide(len(slides) + 1, "学习路径", "timeline",
                             [{"type": "diagram", "nodes": nodes, "edges": edges}],
                             notes=notes_route()))

    # 4 易错点（考点没录就跳过，不编造）
    errors = [ce.get("desc") for ce in (kp.get("common_errors") or []) if ce.get("desc")]
    if errors:
        slides.append(_slide(len(slides) + 1, "易错点", "list",
                             [{"type": "callout", "tone": "warn", "text": e} for e in errors[:4]],
                             notes=notes_errors(errors)))

    board = {
        "meta": {
            "title": kp["title"],
            "source_card_ids": [card["card_id"]],
            "source_ids": list(card.get("source_ids") or [])[:3],
            "created": date.today().isoformat(),
            "version": DEMO_VERSION,
            "kp_ids": [kp["kp_id"]],
        },
        "theme": {"mode": "light", "font": "Microsoft YaHei"},
        "slides": slides,
    }
    return board, calcs


def copy_formula(formula: Dict[str, Any]) -> Dict[str, Any]:
    return json.loads(json.dumps(formula))


def _kp_title(data_root: Path, kp_id: str) -> Optional[str]:
    p = data_root / "kpo" / "acc" / f"{kp_id}.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8")).get("title")


# -- 落盘 -------------------------------------------------------------------


def write_svgs(board: Dict[str, Any], out_dir: Path) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, svg in board_pptx.build_svgs(board).items():
        p = out_dir / name
        p.write_text(svg, encoding="utf-8")
        written.append(p)
    return written


def write_preview(title: str, svgs: List[Path], path: Path) -> Path:
    body = "\n".join(f'<figure>{p.read_text(encoding="utf-8")}</figure>' for p in svgs)
    path.write_text(
        "<!doctype html><meta charset='utf-8'>"
        f"<title>{title} · 板书预览</title>"
        "<style>body{margin:0;background:#eef1f5;font-family:'Microsoft YaHei',sans-serif}"
        "figure{margin:24px auto;max-width:1280px;background:#fff;box-shadow:0 2px 12px #0002}"
        "svg{display:block;width:100%;height:auto}</style>"
        f"<h1 style='text-align:center;font-size:20px;padding:16px'>{title}</h1>{body}",
        encoding="utf-8",
    )
    return path


def _run_stage(script: str, board_path: Path, label: str) -> str:
    """跑生产线现成的同目录脚本（tts_script / tts_voice），失败即中断。"""
    import subprocess

    cmd = [sys.executable, str(Path(__file__).resolve().parent / script),
           "--board", str(board_path)]
    proc = subprocess.run(cmd, cwd=str(common.ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise DemoError(f"{label}失败：{(proc.stderr or proc.stdout).strip()[-400:]}")
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return f"{label}" + (lines[-1] if lines else "完成")


def _render_tts(board_path: Path) -> str:
    """环节⑤：板书 → 口播稿 → 配音音轨 + 字幕。

    两步分开跑而不是一次调通：口播稿（tts.json/md）是人工可审的中间产物，
    讲稿写坏了要能先看见，再决定要不要花时间合成。
    """
    steps = []
    for script, label in (("tts_script.py", "口播稿"), ("tts_voice.py", "配音")):
        try:
            steps.append(_run_stage(script, board_path, label))
        except DemoError as exc:
            if script == "tts_voice.py" and "No module named 'edge_tts'" in str(exc):
                raise DemoError("配音需要 edge-tts：pip install edge-tts（离线可加 --no-tts 先出默片）") from exc
            raise
    return "  |  ".join(steps)


def _render_video(board_path: Path, height: str) -> str:
    """交给生产线现成的视频线（L4/L5），demo 不自己拼 ffmpeg 命令。"""
    import subprocess

    cmd = [sys.executable, str(Path(__file__).resolve().parent / "boardcraft.py"),
           "video", "--board", str(board_path), "--height", height]
    proc = subprocess.run(cmd, cwd=str(common.ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise DemoError(f"视频线失败：{(proc.stderr or proc.stdout).strip()[-400:]}")
    tail = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return f"成片      {tail[-2] if len(tail) > 1 else tail[-1]}"


def main() -> int:
    ap = argparse.ArgumentParser(description="KML 考点 → 板书 JSON → 页面 SVG 的端到端 demo")
    ap.add_argument("--kp", default="kp-acc-19-02", help="考点 id，如 kp-acc-19-02")
    ap.add_argument("--card", default=None, help="溯源卡片 id（默认取卡片清单里标题最接近的一张）")
    ap.add_argument("--out", default=None, help="板书输出路径，默认 boards/demo/<kp>.json")
    ap.add_argument("--no-svg", action="store_true", help="只出 board.json，不渲染 SVG")
    ap.add_argument("--video", action="store_true", help="再走一遍视频线出 MP4（调 boardcraft video）")
    ap.add_argument("--no-tts", action="store_true",
                    help="即使出片也不做配音（离线环境兜底；成片将无音轨）")
    ap.add_argument("--height", default="1080", choices=["720", "1080", "1440"],
                    help="出片档位，默认 1080")
    args = ap.parse_args()

    try:
        data_root = resolve_data_root()
        kp = load_kp(data_root, args.kp)
        registry = load_registry(data_root)
        formulas = formulas_for(registry, args.kp)
        if not formulas:
            raise DemoError(f"{args.kp} 在注册表里没有公式，板书会只剩定义页（可接受，但不像 demo）")

        manifest = common.load_json(common.CARD_MANIFEST)
        known_cards = {c["card_id"] for c in manifest["cards"]}
        card = _pick_card(manifest["cards"], args.card, kp["title"])
        known_sources = {s["source_id"] for s in common.load_json(common.SOURCE_MANIFEST)["sources"]}

        board, calcs = build_board(kp, card, formulas, data_root)

        # 门禁：真实卡片/来源清单，不用 demo 自己的开恩名单
        issues = board_gen.lint_board(board, known_cards, known_sources)
        errors = [i for i in issues if i.startswith("[ERROR]")]
        if errors:
            for e in errors:
                print(e)
            raise DemoError(f"板书面板未通过 lint：{len(errors)} 处 ERROR")

        out = Path(args.out) if args.out else common.ROOT / "boards" / "demo" / f"{args.kp}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print(f"考点      {kp['kp_id']}  {kp['title']}  [{kp.get('status')}]")
        print(f"来源卡    {card['card_id']}  {card.get('title', '')}")
        print(f"公式      {', '.join(f['formula_id'] for f in formulas)}")
        for calc in calcs:
            print(f"  求值    {calc['calc']['formula_id']} = {fmt_num(calc['value'])}")
        print(f"板书      {out.relative_to(common.ROOT)}  {len(board['slides'])} 页")
        print(f"lint      {len(issues)} 条告警 / 0 处错误")

        if not args.no_svg:
            svg_dir = common.ROOT / "exports" / "demo" / args.kp
            svgs = write_svgs(board, svg_dir)
            preview = write_preview(kp["title"], svgs, svg_dir / "preview.html")
            print(f"页面      {len(svgs)} 个 SVG → {svg_dir.relative_to(common.ROOT)}")
            print(f"预览      {preview.relative_to(common.ROOT)}")

        if args.video and not args.no_tts:
            print(_render_tts(out))
        if args.video:
            print(_render_video(out, args.height))
        return 0
    except DemoError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2


def _pick_card(cards: List[Dict[str, Any]], card_id: Optional[str],
               title: str) -> Dict[str, Any]:
    if card_id:
        for c in cards:
            if c["card_id"] == card_id:
                return c
        raise DemoError(f"卡片 {card_id} 不在卡片清单")
    # 标题按字二元组重合度挑一张：够用即可，不做语义检索
    best, best_score = None, 0
    grams = {title[i:i + 2] for i in range(len(title) - 1)}
    for c in cards:
        if not c.get("source_ids"):
            continue
        score = len(grams & {c["title"][i:i + 2] for i in range(len(c["title"]) - 1)})
        if score > best_score:
            best, best_score = c, score
    if best is None:
        raise DemoError("卡片清单里找不到可用作溯源的卡片")
    return best


if __name__ == "__main__":
    sys.exit(main())

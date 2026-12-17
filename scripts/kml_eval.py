"""KML 考点级评测看板与门禁（T805 · KML-G3 / KML-G4）。

三件事：
1. `--coverage`：把本体、题集、公式三份数据合成一份报告，判 KML-G3（覆盖）
2. `--regress`：与上一份通过的报告逐考点比对，任一指标降幅 > 0.02 即失败（KML-G4）
3. `--dashboard`：把报告渲染成一页静态 HTML（内联 CSS，不引前端框架）

## 一条必须守住的纪律：没 artifact 就报 null，不编数

四分（覆盖/计算/表述/跨考点）里的后三项是**针对板书产物**的指标。当前还没有真实板书时，
它们只能是 `null`，绝不能拿「题集自身看着挺合规」冒充「模型答得不错」——
那正是 BC-KML-001 §7.2 反复强调的「不用模型评估模型」要防的自欺。

所以报告分两层：
- **产物层**（`coverage` / `calc_accuracy` / `style_score` / `cross_kp_pass`）：
  需要 `--boards DIR` 提供 artifact 才算，否则一律 `null`
- **题集层**（`set_covered` / `items` / `calc_items` / `set_health`）：
  只描述题集本身的质量，随时可算

KML-G3 按 §7.3 的原文判「已冻结考点 100% 有 golden set」；`--require-built` 是更严的
本地口径，要求**已建考点**也全覆盖——不加这个开关时 G3 在当前全 `draft` 的本体上会是
空集恒真，属于假绿，不能当成通过。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
REPORT_DIR = REPO / "_build" / "reports"

# 直接复用两个技能包的实现，而不是复制一份口径：
# 评测四分只在 repo-eval-mcp 里定义，重算只在 repo-calc-mcp 里定义。
for _p in ("repo-eval-mcp", "repo-calc-mcp"):
    _src = REPO / "skills" / _p / "src"
    if _src.is_dir() and str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

SCHEMA_VERSION = "1.0.0"

# §7.2 阈值
THRESH_COVERAGE = 1.0
THRESH_CALC = 1.0
THRESH_STYLE = 0.90
THRESH_CROSS = 0.75

# §7.3 KML-G4：任一考点降幅不得超过 0.02
REGRESS_TOLERANCE = 0.02

# 题集层健康度的达标线（低于它算 weak）
SET_HEALTH_OK = 1.0

MIN_ITEMS = 8
MIN_CALC_ITEMS = 2


# ---------------------------------------------------------------------------
# 数据读取
# ---------------------------------------------------------------------------


def data_root() -> Path:
    raw = os.environ.get("BOARDCRAFT_DATA_ROOT", "").strip()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_dir():
            raise SystemExit(f"[FAIL] BOARDCRAFT_DATA_ROOT 指向的目录不存在：{p}")
        return p
    d = REPO / "data"
    if not d.is_dir():
        raise SystemExit(f"[FAIL] 数据根不存在：{d}")
    return d


def load_kps(root: Path, subject: str) -> List[Dict[str, Any]]:
    """按本体索引列考点。以 index.json 的 chapters 为准，不扫目录猜。"""
    idx_path = root / "kpo" / subject / "index.json"
    if not idx_path.is_file():
        raise SystemExit(f"[FAIL] 本体索引不存在：{idx_path}")
    idx = json.loads(idx_path.read_text(encoding="utf-8"))

    out: List[Dict[str, Any]] = []
    for ch in idx.get("chapters") or []:
        for kp_id in ch.get("kp_ids") or []:
            p = root / "kpo" / subject / f"{kp_id}.json"
            if not p.is_file():
                out.append({"kp_id": kp_id, "title": "", "status": "missing", "chapter": ch.get("chapter")})
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append(
                {
                    "kp_id": kp_id,
                    "title": d.get("title", ""),
                    "status": d.get("status", "draft"),
                    "chapter": ch.get("chapter"),
                    "chapter_title": ch.get("title", ""),
                    "formulas": d.get("formulas") or [],
                }
            )
    return out


def load_sets(root: Path, subject: str) -> Dict[str, Dict[str, Any]]:
    """题集按 kp_id 建索引。文件名必须等于 gs_id.json（GS-03），不合规的单独记。"""
    gdir = root / "goldenset"
    out: Dict[str, Dict[str, Any]] = {}
    bad: List[str] = []
    if not gdir.is_dir():
        return out
    for p in sorted(gdir.glob(f"gs-{subject}-*.json")):
        try:
            gs = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            bad.append(p.name)
            continue
        if p.stem != gs.get("gs_id"):
            bad.append(f"{p.name}（文件名≠gs_id）")
            continue
        kp = gs.get("kp_id")
        if kp:
            out[kp] = gs
    if bad:
        print(f"[WARN] 题集文件异常 {len(bad)} 个：{', '.join(bad)}", file=sys.stderr)
    return out


def kp_declares_formulas(kp: Dict[str, Any], formula_kps: set) -> bool:
    """该考点是否计算型：本体自己声明了 formulas，或注册表里有公式挂到它。"""
    return bool(kp.get("formulas")) or kp["kp_id"] in formula_kps


def registry_kps(root: Path) -> set:
    p = root / "formulas" / "registry.json"
    if not p.is_file():
        return set()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return set()
    s = set()
    for f in doc.get("formulas") or []:
        for k in f.get("kp_ids") or []:
            s.add(k)
    return s


# ---------------------------------------------------------------------------
# 题集层打分
# ---------------------------------------------------------------------------


def _ratio(flags: List[bool]) -> float:
    return round(sum(1 for f in flags if f) / len(flags), 4) if flags else 0.0


def score_set(gs: Dict[str, Any], kp_id: str, has_formulas: bool) -> Dict[str, Any]:
    """题集自身健康度。四项各自封顶 1.0，取平均。

    刻意不用「题目难不难/好不好」这类要模型判断的东西——只看可机检的结构事实：
    题量够不够、计算题够不够、rubric 有没有写、来源标没标、有没有挂错考点。
    """
    items = gs.get("items") or []

    qty = min(len(items) / MIN_ITEMS, 1.0)

    calc_items = [i for i in items if (i.get("expects") or {}).get("calc")]
    if has_formulas:
        calc_qty = min(len(calc_items) / MIN_CALC_ITEMS, 1.0)
    else:
        # 概念型考点不强制计算题；如果硬塞了反而说明题集设计有问题
        calc_qty = 1.0

    rubric_ok = _ratio([bool(i.get("rubric")) for i in items])
    source_ok = _ratio([bool(i.get("source")) for i in items])
    kp_ok = _ratio([kp_id in (i.get("kp_ids") or []) for i in items])

    parts = {"qty": round(qty, 4), "calc_qty": round(calc_qty, 4),
             "rubric": rubric_ok, "source": source_ok, "kp_ids": kp_ok}
    health = round(sum(parts.values()) / len(parts), 4)

    return {
        "gs_id": gs.get("gs_id"),
        "items": len(items),
        "calc_items": len(calc_items),
        "set_health": health,
        "set_health_parts": parts,
    }


# ---------------------------------------------------------------------------
# 产物层：带 artifact 才跑的四分
# ---------------------------------------------------------------------------


def score_board(kp_id: str, board_path: Path) -> Dict[str, Any]:
    """跑一次 eval_run 拿四分，再用 calc_verify 独立重算一遍做交叉确认。

    两者刻意分开：eval 的 calc_accuracy 比的是「题集标准值 vs 板书值」，
    calc_verify 比的是「注册表重算值 vs 板书值」。两条都过才算数——
    只过前者说明板书对了但公式登记错了，只过后者说明算对了但答偏了。
    """
    from eval_mcp.tools import eval_run  # noqa: PLC0415
    from calc_mcp.tools import calc_verify  # noqa: PLC0415

    out: Dict[str, Any] = {"artifact": board_path.name}
    try:
        board = json.loads(board_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {**out, "ok": False, "error_code": "E_INPUT", "message": f"板书不是合法 JSON：{e}"}

    ev = eval_run(kp_id, board)
    out["eval_ok"] = bool(ev.get("ok"))
    for k in ("coverage", "calc_accuracy", "style_score", "cross_kp_pass", "blocked"):
        out[k] = ev.get(k)
    out["eval_error"] = ev.get("error_code")
    out["failed_items"] = ev.get("failed_items") or []

    cv = calc_verify(board)
    out["calc_verified"] = bool(cv.get("ok"))
    out["calc_blocks"] = cv.get("checked", 0)
    out["calc_error"] = cv.get("error_code")

    out["ok"] = out["eval_ok"] and out["calc_verified"]
    return out


# ---------------------------------------------------------------------------
# 报告组装
# ---------------------------------------------------------------------------


def build_report(
    root: Path, subject: str, boards_dir: Optional[Path]
) -> Dict[str, Any]:
    kps = load_kps(root, subject)
    sets = load_sets(root, subject)
    fkps = registry_kps(root)

    by_kp: List[Dict[str, Any]] = []
    for kp in kps:
        kp_id = kp["kp_id"]
        has_formulas = kp_declares_formulas(kp, fkps)
        gs = sets.get(kp_id)

        row: Dict[str, Any] = {
            "kp_id": kp_id,
            "title": kp.get("title", ""),
            "chapter": kp.get("chapter"),
            "status": kp.get("status"),
            "has_formulas": has_formulas,
            "set_covered": 1.0 if gs else 0.0,
            # 产物层：默认全是 null，只有跑了 artifact 才有数字
            "coverage": None,
            "calc_accuracy": None,
            "style_score": None,
            "cross_kp_pass": None,
            "calc_verified": None,
            "failed_items": [],
        }

        if gs:
            row.update(score_set(gs, kp_id, has_formulas))
        else:
            row.update({"gs_id": None, "items": 0, "calc_items": 0,
                        "set_health": 0.0, "set_health_parts": {}})

        if boards_dir and gs:
            bp = boards_dir / f"{kp_id}.json"
            if bp.is_file():
                sc = score_board(kp_id, bp)
                row["artifact"] = sc.pop("artifact", None)
                row.update({k: sc.get(k) for k in
                            ("coverage", "calc_accuracy", "style_score",
                             "cross_kp_pass", "calc_verified")})
                row["failed_items"] = sc.get("failed_items") or []
                row["board_ok"] = sc.get("ok")
                row["board_error"] = sc.get("eval_error") or sc.get("calc_error")

        by_kp.append(row)

    frozen = [r for r in by_kp if r["status"] == "frozen"]
    provisional = [r for r in by_kp if r["status"] == "provisional"]
    built = [r for r in by_kp if r["status"] != "missing"]
    covered = [r for r in by_kp if r["set_covered"] == 1.0]

    # weak：题集层不达标；有产物时叠加 §7.2 阈值
    weak: List[str] = []
    for r in by_kp:
        bad = False
        if r["set_health"] < SET_HEALTH_OK:
            bad = True
        if r["coverage"] is not None and r["coverage"] < THRESH_COVERAGE:
            bad = True
        if r["calc_accuracy"] is not None and r["calc_accuracy"] < THRESH_CALC:
            bad = True
        if r["style_score"] is not None and r["style_score"] < THRESH_STYLE:
            bad = True
        if r["cross_kp_pass"] is not None and r["cross_kp_pass"] < THRESH_CROSS:
            bad = True
        if bad:
            weak.append(r["kp_id"])

    blocked_reasons: List[str] = []
    for r in by_kp:
        if r.get("board_ok") is False:
            blocked_reasons.append(f"{r['kp_id']}: {r.get('board_error') or '评测未通过'}")

    mode = "with_boards" if boards_dir else "sets_only"
    return {
        "schema_version": SCHEMA_VERSION,
        "date": datetime.now().strftime("%Y-%m-%d"),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "subject": subject,
        "base_model": None,
        "adapters": {},
        "by_kp": by_kp,
        "summary": {
            "kps_total": len(by_kp),
            "kps_built": len(built),
            "kps_frozen": len(frozen),
            # 暂认（BC-DEC-KML-004）：能出题、能进 demo，但没经人核。
            # 单独计数，是为了让"欠账"在每一份报告里都露头——
            # 混进 kps_built 里就再也看不出来了。
            "kps_provisional": len(provisional),
            "kps_reviewed_or_frozen": sum(1 for r in by_kp if r["status"] in ("reviewed", "frozen")),
            "kps_covered": len(covered),
            "coverage_rate_built": round(len(covered) / len(built), 4) if built else 0.0,
            "coverage_rate_frozen": (
                round(sum(1 for r in frozen if r["set_covered"] == 1.0) / len(frozen), 4)
                if frozen else None
            ),
            "weak_kps": weak,
            "blocked": bool(blocked_reasons),
            "blocked_reasons": blocked_reasons,
        },
    }


# ---------------------------------------------------------------------------
# KML-G3 / KML-G4 判定
# ---------------------------------------------------------------------------


def judge_coverage(report: Dict[str, Any], require_built: bool) -> Tuple[bool, List[str]]:
    """KML-G3：§7.3 原文是「已冻结考点 100% 有 golden set」。

    当前本体全是 `draft`，`frozen` 是空集——按字面判会恒真，是个假绿。
    所以额外支持 `--require-built`：把「已建考点」也要求全覆盖。
    门禁脚本用 `--require-built`，才是真的在验东西。
    """
    probs: List[str] = []
    s = report["summary"]

    if s["kps_frozen"] > 0 and s["coverage_rate_frozen"] != 1.0:
        missing = [r["kp_id"] for r in report["by_kp"]
                   if r["status"] == "frozen" and r["set_covered"] != 1.0]
        probs.append(f"已冻结考点未全覆盖：{', '.join(missing)}")
    elif s["kps_frozen"] == 0:
        print("  [note] 当前没有 frozen 考点，§7.3 字面口径为空集恒真；"
              "以 --require-built 的已建口径为准")

    # 暂认不是签过：它允许出题，但不允许用来把 G3 说成"已校覆盖"。
    # 这里只提示不判红——判红就等于暂认没有放行，和 BC-DEC-KML-004 的初衷相反。
    if s.get("kps_provisional"):
        print(f"  [note] {s['kps_provisional']} 条为暂认（未人工核），"
              f"已计入已建口径，但不计入已校口径")

    if require_built:
        missing = [r["kp_id"] for r in report["by_kp"]
                   if r["status"] != "missing" and r["set_covered"] != 1.0]
        if missing:
            probs.append(f"已建考点未全覆盖：{', '.join(missing)}")

    return (not probs), probs


def _numeric_metrics(row: Dict[str, Any]) -> Dict[str, float]:
    """回归比对只比有数的指标；null 不参与（没有产物时不该凭空判退化）。"""
    keys = ("set_covered", "items", "calc_items", "set_health",
            "coverage", "calc_accuracy", "style_score", "cross_kp_pass")
    out: Dict[str, float] = {}
    for k in keys:
        v = row.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = float(v)
    return out


def judge_regress(
    current: Dict[str, Any], baseline: Dict[str, Any], tol: float = REGRESS_TOLERANCE
) -> Tuple[bool, List[str]]:
    """KML-G4：逐考点逐指标比对，降幅 > tol 即失败。

    考点在基线里有、当前没有，视为「整条消失」，按降 1.0 记——删数据不能当优化。
    指标从有数变 null 同样算退化（原本能测的现在测不了了）。
    """
    probs: List[str] = []
    cur = {r["kp_id"]: r for r in current["by_kp"]}
    base = {r["kp_id"]: r for r in baseline["by_kp"]}

    for kp_id, brow in base.items():
        if kp_id not in cur:
            probs.append(f"{kp_id}: 考点在当前报告中消失")
            continue

        bm = _numeric_metrics(brow)
        cm = _numeric_metrics(cur[kp_id])

        for name, bv in bm.items():
            if name not in cm:
                probs.append(f"{kp_id}.{name}: 由 {bv} 变为 null（原本可测，现在测不了）")
                continue
            cv = cm[name]
            if bv - cv > tol:
                probs.append(
                    f"{kp_id}.{name}: {bv} → {cv}（降 {round(bv - cv, 4)}，超容差 {tol}）"
                )

    return (not probs), probs


# ---------------------------------------------------------------------------
# 落盘与看板
# ---------------------------------------------------------------------------


def write_report(report: Dict[str, Any], keep_as_latest: bool) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    dated = REPORT_DIR / f"kml-eval-{report['date'].replace('-', '')}.json"
    dated.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if keep_as_latest:
        latest = REPORT_DIR / "kml-eval-latest.json"
        latest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    return dated


def _cell(v: Optional[float], thresh: Optional[float] = None) -> str:
    """null 显式写成「—」，不要用 0 冒充「没测过」。"""
    if v is None:
        return '<td class="na">—</td>'
    cls = "ok"
    if thresh is not None and v < thresh:
        cls = "bad"
    return f'<td class="{cls}">{v:.2f}</td>'


def render_dashboard(report: Dict[str, Any]) -> Path:
    s = report["summary"]
    rows = []
    for r in report["by_kp"]:
        rows.append(
            "<tr>"
            f'<td class="mono">{r["kp_id"]}</td>'
            f'<td>{r.get("chapter") or ""}</td>'
            f"<td>{r.get('title') or ''}</td>"
            f'<td class="mono">{r["status"]}</td>'
            f"<td>{r['items']}</td>"
            f"<td>{r['calc_items']}</td>"
            + _cell(r.get("set_health"), SET_HEALTH_OK)
            + _cell(r.get("coverage"), THRESH_COVERAGE)
            + _cell(r.get("calc_accuracy"), THRESH_CALC)
            + _cell(r.get("style_score"), THRESH_STYLE)
            + _cell(r.get("cross_kp_pass"), THRESH_CROSS)
            + "</tr>"
        )

    weak = "、".join(s["weak_kps"]) if s["weak_kps"] else "无"
    blocked = "是" if s["blocked"] else "否"
    cov_built = "—" if s["coverage_rate_built"] is None else f"{s['coverage_rate_built']:.0%}"
    cov_frozen = "—" if s["coverage_rate_frozen"] is None else f"{s['coverage_rate_frozen']:.0%}"

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>BoardCraft · 考点级评测看板 {report['date']}</title>
<style>
:root{{--ink:#1b1f24;--mute:#6b7280;--line:#e5e7eb;--ok:#0f7b3e;--bad:#b42318;--bg:#fbfbfc}}
*{{box-sizing:border-box}}
body{{margin:0;padding:28px;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
color:var(--ink);background:var(--bg)}}
h1{{margin:0 0 4px;font-size:20px}}
.sub{{color:var(--mute);font-size:13px;margin-bottom:20px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}}
.card{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 16px;min-width:132px}}
.card .k{{color:var(--mute);font-size:12px}}
.card .v{{font-size:20px;font-weight:600;margin-top:2px}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);
border-radius:10px;overflow:hidden;font-size:13px}}
th,td{{padding:8px 10px;text-align:left;border-bottom:1px solid var(--line)}}
th{{background:#f6f7f9;font-weight:600;white-space:nowrap}}
tr:last-child td{{border-bottom:none}}
td.ok{{color:var(--ok)}} td.bad{{color:var(--bad);font-weight:600}}
td.na{{color:var(--mute);text-align:center}}
.mono{{font-family:ui-monospace,Consolas,monospace;font-size:12px}}
.note{{margin-top:14px;color:var(--mute);font-size:12px}}
</style></head><body>
<h1>考点级评测看板 · {report['subject'].upper()}</h1>
<div class="sub">{report['date']} · 模式 <b>{report['mode']}</b> · 生成于 {report['generated_at']}</div>
<div class="cards">
  <div class="card"><div class="k">考点总数</div><div class="v">{s['kps_total']}</div></div>
  <div class="card"><div class="k">已有题集</div><div class="v">{s['kps_covered']}</div></div>
  <div class="card"><div class="k">覆盖率（已建）</div><div class="v">{cov_built}</div></div>
  <div class="card"><div class="k">覆盖率（已冻结）</div><div class="v">{cov_frozen}</div></div>
  <div class="card"><div class="k">暂认待抽检</div><div class="v">{s.get('kps_provisional', 0)}</div></div>
  <div class="card"><div class="k">弱项考点</div><div class="v">{len(s['weak_kps'])}</div></div>
  <div class="card"><div class="k">阻断</div><div class="v">{blocked}</div></div>
</div>
<table>
<thead><tr><th>考点</th><th>章</th><th>标题</th><th>状态</th><th>题量</th><th>计算题</th>
<th>题集健康</th><th>覆盖</th><th>计算正确</th><th>表述分</th><th>跨考点</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<div class="note">
「—」表示当前没有对应产物、该指标未测（<b>不是 0 分</b>）。产物层四项需要
<code>--boards</code> 提供板书才会出数。弱项考点：{weak}。
「暂认待抽检」是按 BC-DEC-KML-004 先放行、但<b>没有人签过字</b>的考点数；
它们算「已建」，不算「已校」。
</div>
</body></html>
"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / "kml-dashboard.html"
    out.write_text(html, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def cmd_coverage(a) -> int:
    root = data_root()
    boards = Path(a.boards).resolve() if a.boards else None
    report = build_report(root, a.subject, boards)
    ok, probs = judge_coverage(report, a.require_built)

    # 刻意**不**写 latest：latest 是 G4 的比对基线，只能由 regress 在通过时推进。
    # 如果 coverage 也写 latest，同一次门禁里 regress 就会拿「刚写的当前值」比「当前值」，
    # 恒等通过——那是空转，等于 G4 从来没生效。
    path = write_report(report, keep_as_latest=False)
    s = report["summary"]
    print(f"[coverage] 考点 {s['kps_total']}，已建 {s['kps_built']}，"
          f"有题集 {s['kps_covered']}，模式 {report['mode']}")
    print(f"[coverage] 覆盖率（已建）{s['coverage_rate_built']}，"
          f"（已冻结）{s['coverage_rate_frozen']}，弱项 {len(s['weak_kps'])}")
    print(f"[coverage] 报告：{path}")

    if a.dashboard:
        html = render_dashboard(report)
        print(f"[dashboard] {html}")
    for p in probs:
        print(f"[FAIL] {p}", file=sys.stderr)
    print("[KML-G3] PASS" if ok else "[KML-G3] FAIL")
    return 0 if ok else 1


def cmd_regress(a) -> int:
    root = data_root()

    if a.current:
        current = json.loads(Path(a.current).read_text(encoding="utf-8"))
    else:
        boards = Path(a.boards).resolve() if a.boards else None
        current = build_report(root, a.subject, boards)

    base_path = Path(a.baseline) if a.baseline else (REPORT_DIR / "kml-eval-latest.json")
    if not base_path.is_file():
        # 首次建立基线：比对无从谈起，直接接受并落盘，但要明确说出来
        path = write_report(current, keep_as_latest=True)
        print(f"[regress] 无基线，已建立首个基线：{path}")
        print("[KML-G4] PASS（基线新建）")
        return 0

    baseline = json.loads(base_path.read_text(encoding="utf-8"))
    ok, probs = judge_regress(current, baseline, a.tolerance)

    if ok:
        path = write_report(current, keep_as_latest=True)
        print(f"[regress] 基线 {base_path.name} → {path}，{len(current['by_kp'])} 个考点无退化")
    else:
        # 失败时**不覆盖** latest，保住上一次通过的口径，避免把基线带坏
        path = write_report(current, keep_as_latest=False)
        print(f"[regress] 对比失败，当前结果存档（不覆盖基线）：{path}", file=sys.stderr)
        for p in probs:
            print(f"[FAIL] {p}", file=sys.stderr)

    print("[KML-G4] PASS" if ok else "[KML-G4] FAIL")
    return 0 if ok else 1


def cmd_dashboard(a) -> int:
    latest = REPORT_DIR / "kml-eval-latest.json"
    if a.report:
        report = json.loads(Path(a.report).read_text(encoding="utf-8"))
    elif latest.is_file():
        report = json.loads(latest.read_text(encoding="utf-8"))
    else:
        report = build_report(data_root(), a.subject, None)
        write_report(report, keep_as_latest=True)
    print(f"[dashboard] {render_dashboard(report)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kml_eval")
    ap.add_argument("--subject", default="acc")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("coverage", help="KML-G3：出报告并判覆盖")
    p.add_argument("--boards", default="", help="板书目录（<kp_id>.json），给了才算产物层四分")
    p.add_argument("--require-built", action="store_true",
                   help="要求已建考点也 100%% 覆盖（比 §7.3 字面口径更严）")
    p.add_argument("--dashboard", action="store_true", help="顺带渲染看板页")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("regress", help="KML-G4：与基线比对，任一降幅 > 容差即失败")
    p.add_argument("--baseline", default="")
    p.add_argument("--current", default="", help="用现成报告当 current，不现场算")
    p.add_argument("--boards", default="")
    p.add_argument("--tolerance", type=float, default=REGRESS_TOLERANCE)
    p.set_defaults(func=cmd_regress)

    p = sub.add_parser("dashboard", help="渲染看板页")
    p.add_argument("--report", default="")
    p.set_defaults(func=cmd_dashboard)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

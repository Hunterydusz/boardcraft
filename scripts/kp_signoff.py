"""T802 签字材料的准备、回填与防伪校验（T802A 代理段的全部产出）。

## 这份脚本解决什么问题

`promote_kp.py` 只认人工签字，这没错；但它要求签字人直接手改 `review-ledger.json`
（638 行 JSON，20 条 × 十余字段），并且要把 `state`、`source_refs[].verified`、
`reviewer`、`reviewed_at` 四处同时改对。结果是：**内容核对只要 5 分钟，改 JSON 要半小时，
改错一处还得重来**。签字人越嫌麻烦，越倾向于「全选 approve 一路过」，签字就失去意义。

所以把这件事拆开：
- 代理负责`prepare`：把机器能判的全判掉，只留「必须人眼判」的项，并铺好回填表
- 人工负责填表：只需在 CSV 里对每条给 `accept` / `reject`、写名字和日期
- 脚本负责`apply`：校验后落盘，并调 `promote_kp.py` 与 `verify_kpo.py`

## 一条不可越的线

`apply` 只在 CSV 里 **真的写了人** 时才推进。以下取值一律拒绝：
空、`ai` / `bot` / `model` / `gpt` / `claude` / `doubao` / `agent` / `assistant` 等
代理标识。这不是形式主义——`verified` 的语义是「人对照原文核过」，
让模型把自己写的东西标成已核，等于给下游看板喂假证据（BC-KML-001 §4 红线）。

用法：
    python scripts/kp_signoff.py prepare                 # 生成签字单 + 回填 CSV
    python scripts/kp_signoff.py check                   # 只报「现在还不能签的项」
    python scripts/kp_signoff.py apply                   # 读回填 CSV，dry-run
    python scripts/kp_signoff.py apply --write           # 真落盘 + promote + verify
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO / "data" / "kpo" / "acc"
SUBJECT_DIR = DEFAULT_ROOT          # 可被 --root 覆盖（别科复用 / 临时副本自测）
SIGNOFF_DIR = REPO / "_build" / "signoff"
SIGNOFF_MD = REPO / "docs" / "T802-SIGNOFF-PACK.md"
SIGNOFF_CSV = SIGNOFF_DIR / "acc-signoff.csv"


def set_root(path: str) -> None:
    """切换科目目录。--root 只换数据来源，不改签字单的输出位置规则。

    会计科沿用不带后缀的文件名（文档里已多处引用），其余科目带科目后缀，
    避免将来加财管/税法时互相覆盖。
    """
    global SUBJECT_DIR, SIGNOFF_MD, SIGNOFF_CSV
    SUBJECT_DIR = Path(path).resolve()
    subject = SUBJECT_DIR.name
    suffix = "" if subject == "acc" else f"-{subject}"
    SIGNOFF_MD = REPO / "docs" / f"T802-SIGNOFF-PACK{suffix}.md"
    SIGNOFF_CSV = SIGNOFF_DIR / f"{subject}-signoff.csv"

PLACEHOLDER = "【待校】"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 代理不得冒用为签字人。用子串匹配（大小写不敏感），宁可误伤也不放过。
FORBIDDEN_REVIEWERS = (
    "ai", "bot", "model", "gpt", "claude", "doubao", "agent", "assistant",
    "cursor", "copilot", "自动化", "模型", "助手",
)

# 回填表列。中文表头便于人读；脚本按序号取值，不依赖表头文字。
CSV_HEADER = [
    "kp_id", "结论(accept/reject)", "签字人", "签字日期(YYYY-MM-DD)",
    "定义修订(可空)", "版次补填(序号:版次;可空)", "备注",
]


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def load_ledger() -> Dict[str, Any]:
    p = SUBJECT_DIR / "review-ledger.json"
    if not p.is_file():
        raise SystemExit(f"[FAIL] 缺校对台账：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def blocked_reasons(item: Dict[str, Any]) -> List[str]:
    """列出「这一条现在还不能签」的机器可判原因。

    只判**机器判得了的**：空值、占位残留、格式、越界。
    判断不了的不列——比如「这句定义是否忠于原文」，那是人眼的事，
    写成检查项只会让人以为机器已经把内容核过了，反而放松警惕。
    """
    out: List[str] = []

    if item.get("state") in ("verified", "promoted"):
        return out  # 已签，不需要再拦

    d = (item.get("def_final") or "").strip()
    if not d:
        out.append("定义为空")
    elif d.startswith(PLACEHOLDER):
        out.append("定义仍带【待校】前缀")
    elif len(d) < 20:
        out.append(f"定义过短（{len(d)} 字），疑似占位未展开")

    refs = item.get("source_refs") or []
    if not refs:
        out.append("无来源锚点")
    for i, r in enumerate(refs, 1):
        for k in ("doc", "clause", "edition"):
            if not (r.get(k) or "").strip():
                out.append(f"锚点{i}的 {k} 为空")
        if (r.get("edition") or "").strip() == "待核":
            out.append(f"锚点{i}版次待核（{r.get('doc', '')}）")

    ces = item.get("common_errors") or []
    if not ces:
        out.append("无常见错误（至少 1 条）")
    for j, ce in enumerate(ces, 1):
        if "weight" not in ce:
            out.append(f"易错{j}缺 weight 字段")
        elif ce["weight"] == 0:
            out.append(f"易错{j} weight 为 0（无统计须 null）")
        elif ce["weight"] is not None and not (0 < float(ce["weight"]) <= 1):
            out.append(f"易错{j} weight 越界：{ce['weight']}")

    return out


def summary_rows(ledger: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for it in ledger.get("items") or []:
        rows.append({
            "kp_id": it["kp_id"],
            "title": it.get("title", ""),
            "state": it.get("state", "?"),
            "blocked": blocked_reasons(it),
            "refs": len(it.get("source_refs") or []),
            "errors": len(it.get("common_errors") or []),
            "def_len": len((it.get("def_final") or "").strip()),
        })
    return rows


# ---------------------------------------------------------------------------
# prepare：生成签字单与回填表
# ---------------------------------------------------------------------------


def cmd_prepare(a) -> int:
    ledger = load_ledger()
    items = ledger.get("items") or []
    rows = summary_rows(ledger)

    SIGNOFF_DIR.mkdir(parents=True, exist_ok=True)

    # —— 回填 CSV：预先填好 kp_id，其余留空等人填 ——
    with SIGNOFF_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for r in rows:
            w.writerow([r["kp_id"], "", "", "", "", "", ""])

    # —— 签字单：人读，逐条给「核什么」与签字位 ——
    blocked_total = sum(1 for r in rows if r["blocked"])
    lines: List[str] = []
    lines.append("# T802 考点签字单（会计科首批 20 条）\n")
    lines.append("| 项 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| 文档 | `T802-SIGNOFF-PACK.md`（由 `scripts/kp_signoff.py prepare` 生成，勿手改） |")
    lines.append(f"| 生成时间 | {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} |")
    lines.append(f"| 条数 | {len(items)} 条，其中 {blocked_total} 条有机器可判的待补项 |")
    lines.append("| 回填表 | `_build/signoff/acc-signoff.csv`（未入库） |")
    lines.append("")
    lines.append("> 怎么用：先看 §0 的待补项清单把机器能指出的问题补掉，再逐条核对 §1，")
    lines.append("> 在 CSV 里给每条写 `accept` 或 `reject`、签上名字与日期，然后跑")
    lines.append("> `python scripts/kp_signoff.py apply --write`。")
    lines.append("")
    lines.append("## 0 机器可判的待补项\n")
    if blocked_total == 0:
        lines.append("全部 20 条无机器可判的缺项，可以直接进入人工核对。\n")
    else:
        lines.append("| kp_id | 待补 |")
        lines.append("| --- | --- |")
        for r in rows:
            if r["blocked"]:
                lines.append(f"| `{r['kp_id']}` | {'；'.join(r['blocked'])} |")
        lines.append("")
    lines.append("## 1 逐条核对\n")
    lines.append("### 判定标准（唯一一条）\n")
    lines.append("> 别人拿这里的 `锚点` 去翻原文，能在 30 秒内找到对应那句话，")
    lines.append("> 并且认为这里的 `定义` 是它的忠实概括，而不是延伸解释。\n")
    lines.append("以下四条一律不合格：拿网课讲义当原文；把「理解」写成「定义」；")
    lines.append("编一个看起来合理的易错权重；一条定义跨两个考点。\n")

    for it, r in zip(items, rows):
        lines.append(f"### `{r['kp_id']}` · {r['title']}\n")
        flag = f"（待补：{'；'.join(r['blocked'])}）" if r["blocked"] else ""
        lines.append(f"状态 `{r['state']}`{flag}　锚点 {r['refs']} 条　易错 {r['errors']} 条\n")
        lines.append("**定义（待核）**\n")
        lines.append("```text")
        lines.append((it.get("def_final") or "").strip())
        lines.append("```\n")
        lines.append("**来源锚点（核对位置）**\n")
        for i, ref in enumerate(it.get("source_refs") or [], 1):
            ed = (ref.get("edition") or "").strip()
            ed_flag = "　⚠ 待填版次" if ed == "待核" else ""
            lines.append(f"{i}. {ref.get('doc', '')} — {ref.get('clause', '')}"
                         f"　版次：{ed}{ed_flag}")
        lines.append("")
        if r["errors"]:
            lines.append("**常见错误（核对是否真的常见）**\n")
            for ce in it.get("common_errors") or []:
                lines.append(f"- `{ce.get('code', '')}`：{ce.get('desc', '')}")
            lines.append("")
        lines.append("**签字位**　☐ 通过　☐ 需修改（修改内容写进 CSV 的「定义修订」列）\n")
        lines.append("---\n")

    lines.append("## 2 CSV 怎么填\n")
    lines.append("| 列 | 填法 |")
    lines.append("| --- | --- |")
    lines.append("| `kp_id` | 已预填，不要改 |")
    lines.append("| `结论` | `accept`（通过）或 `reject`（需改，会保留 `pending` 并列出原因） |")
    lines.append("| `签字人` | 你的名字。填 `AI`/`模型`/`doubao` 这类会被拒绝 |")
    lines.append("| `签字日期` | `YYYY-MM-DD`，不得晚于今天 |")
    lines.append("| `定义修订` | 仅当要改定义时填；填了就以此为准（仍须通过 promote 的校验） |")
    lines.append("| `版次补填` | 形如 `2:2025`，表示第 2 条锚点版次填 2025；多条用 `;` 分隔 |")
    lines.append("| `备注` | 自由文本，会写进台账 `notes` |")
    lines.append("")

    SIGNOFF_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[prepare] 签字单：{_rel(SIGNOFF_MD)}")
    print(f"[prepare] 回填表：{_rel(SIGNOFF_CSV)}")
    print(f"[prepare] {len(items)} 条，其中 {blocked_total} 条有机器可判的待补项")
    return 0


# ---------------------------------------------------------------------------
# check：只看能不能进人工环节
# ---------------------------------------------------------------------------


def cmd_check(a) -> int:
    ledger = load_ledger()
    rows = summary_rows(ledger)
    blocked = [r for r in rows if r["blocked"]]
    print(f"[check] 共 {len(rows)} 条；有机器可判待补项 {len(blocked)} 条")
    for r in blocked:
        print(f"  - {r['kp_id']}：{'；'.join(r['blocked'])}")
    if not blocked:
        print("[check] 全部可进入人工核对（内容是否忠于原文仍只能人判）")

    items = ledger.get("items") or []
    prov = [it for it in items if it.get("state") == "provisional"]
    signed = [it for it in items if it.get("state") in ("verified", "promoted")]
    pending = [it for it in items if it.get("state") == "pending"]
    print(f"[check] 状态：已签 {len(signed)} / 暂认 {len(prov)} / 待签 {len(pending)}")
    if prov:
        # 欠账必须每次都露头，否则"先暂认"会安静地变成"永久算核过"。
        print(f"[check] 欠账：{len(prov)} 条暂认未经人工核，待人抽检签字（T802B GUI 入口）")
    # 这不是门禁：待补项存在是正常状态，不该让 CI 红。真正的门禁是 apply 时的校验。
    return 0


# ---------------------------------------------------------------------------
# apply：回填 → 落盘
# ---------------------------------------------------------------------------


def _is_human(name: str) -> bool:
    low = name.strip().lower()
    if not low:
        return False
    return not any(bad in low for bad in FORBIDDEN_REVIEWERS)


def _parse_edition_fix(text: str) -> Dict[int, str]:
    """`2:2025;1:2014` → {2: '2025', 1: '2014'}"""
    out: Dict[int, str] = {}
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"版次补填格式应为「序号:版次」，收到：{part}")
        idx, val = part.split(":", 1)
        out[int(idx.strip())] = val.strip()
    return out


def _rel(p: Path) -> str:
    """仓库内路径显示相对名，仓库外（临时副本自测）显示绝对路径。

    不能直接用 relative_to —— 它在 p 不在 REPO 下时抛 ValueError，
    而这一行位于「台账已写盘、promote 尚未跑」的中间，抛出去就会留下
    「签了但没提升」的半途状态，比不签更难解释。
    """
    try:
        return str(Path(p).relative_to(REPO))
    except ValueError:
        return str(p)


def cmd_apply(a) -> int:
    # --csv：签字人手上那份可能在别处（下载目录、共享盘），不强制塞回
    # _build/signoff/。只读不写，指哪读哪，避免「要么复制回来要么改不了」。
    csv_path = Path(getattr(a, "csv", None) or SIGNOFF_CSV).expanduser().resolve()
    if not csv_path.is_file():
        raise SystemExit(f"[FAIL] 回填表不存在：{csv_path}\n先跑 python scripts/kp_signoff.py prepare")
    ledger = load_ledger()
    by_id = {it["kp_id"]: it for it in ledger.get("items") or []}

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))[1:]

    accepts: List[str] = []
    rejects: List[Tuple[str, str]] = []
    probs: List[str] = []

    for row in rows:
        if not row or not row[0].strip():
            continue
        kp_id = row[0].strip()
        verdict = (row[1] if len(row) > 1 else "").strip().lower()
        who = (row[2] if len(row) > 2 else "").strip()
        when = (row[3] if len(row) > 3 else "").strip()
        override = (row[4] if len(row) > 4 else "").strip()
        edition_fix = (row[5] if len(row) > 5 else "").strip()
        note = (row[6] if len(row) > 6 else "").strip()

        if not verdict:
            probs.append(f"{kp_id}：结论为空（不填视为未核，不推进）")
            continue
        if kp_id not in by_id:
            probs.append(f"{kp_id}：台账里没有这个考点")
            continue

        if verdict == "reject":
            rejects.append((kp_id, note or "签字人要求修改，未写具体原因"))
            continue
        if verdict != "accept":
            probs.append(f"{kp_id}：结论只能是 accept / reject，收到「{verdict}」")
            continue

        # —— 以下任一不满足都不准推进 ——
        if not _is_human(who):
            probs.append(f"{kp_id}：签字人为「{who or '空'}」，不接受代理标识或空值"
                         f"（verified 的语义是人对照原文核过）")
            continue
        if not DATE_RE.match(when):
            probs.append(f"{kp_id}：签字日期须为 YYYY-MM-DD，收到「{when}」")
            continue
        try:
            if dt.date.fromisoformat(when) > dt.date.today():
                probs.append(f"{kp_id}：签字日期晚于今天（{when}）")
                continue
        except ValueError:
            probs.append(f"{kp_id}：签字日期不是合法日期（{when}）")
            continue

        item = by_id[kp_id]
        if item.get("state") in ("verified", "promoted"):
            print(f"[skip] {kp_id} 已签，跳过")
            continue

        # 应用修订
        applied_note: List[str] = []
        if override:
            item["def_final"] = override
            applied_note.append("定义已按签字人修订")
        try:
            fixes = _parse_edition_fix(edition_fix)
        except ValueError as e:
            probs.append(f"{kp_id}：{e}")
            continue
        refs = item.get("source_refs") or []
        for idx, val in fixes.items():
            if not (1 <= idx <= len(refs)):
                probs.append(f"{kp_id}：版次补填序号 {idx} 超出锚点条数 {len(refs)}")
                continue
            refs[idx - 1]["edition"] = val
            applied_note.append(f"锚点{idx}版次={val}")
        for r in refs:
            r["verified"] = True
        item["source_refs"] = refs

        item["reviewer"] = who
        item["reviewed_at"] = when
        base_note = (item.get("notes") or "").strip()
        extra = "；".join(applied_note)
        if note:
            extra = f"{extra}；{note}" if extra else note
        item["notes"] = f"{base_note}｜T802 签字 {when} by {who}" + (f"（{extra}）" if extra else "")
        item["state"] = "verified"
        accepts.append(kp_id)

    # 有阻断就打住，不半途写盘——避免「签了一半」的状态难以解释
    if probs:
        print("[apply] 拒绝执行，先修下列问题：")
        for p in probs:
            print(f"  - {p}")
        return 1

    print(f"[apply] 可推进 {len(accepts)} 条；reject {len(rejects)} 条；未填 {len(rows) - len(accepts) - len(rejects)} 条")
    for kp_id, why in rejects:
        print(f"  [reject] {kp_id}：{why}")

    if not accepts:
        print("[apply] 没有可推进的条目")
        return 0

    if not a.write:
        print("[apply] 以上为 dry-run；加 --write 才会写台账并 promote")
        return 0

    # —— 先落台账，再让 promote 决定能不能真提升 ——
    ledger_path = SUBJECT_DIR / "review-ledger.json"
    ledger["updated"] = dt.date.today().isoformat()
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[apply] 台账已更新：{_rel(ledger_path)}")

    # promote 会再校验一遍（含 def_final 是否与占位相同等），不过就退 1
    for cmd, label in (
        ([sys.executable, str(REPO / "skills" / "_schema" / "promote_kp.py"),
          str(SUBJECT_DIR), "--apply"], "promote"),
        ([sys.executable, str(REPO / "skills" / "_schema" / "verify_kpo.py"),
          str(SUBJECT_DIR)], "verify"),
    ):
        print(f"\n=== {label} ===")
        r = subprocess.run(cmd, cwd=str(REPO))
        if r.returncode != 0:
            print(f"[FAIL] {label} 未通过（exit {r.returncode}）")
            return 1
    print("\n[apply] 完成：台账已 promoted，节点已 reviewed，结构校验通过")
    return 0


def cmd_verify(a) -> int:
    """防伪校验（AG8）：已签条目必须真的签过人，不能是代理自己盖的章。

    这一条只能查「签字人字段长得像不像代理」，查不出「人到底有没有核内容」——
    但它是唯一能机检的防线，且能拦住最省事的那种造假：让模型把 reviewer 写成
    自己的名字然后一路 promote。查不出的部分靠 T802 的人工责任，不靠脚本。
    """
    ledger = load_ledger()
    bad: List[str] = []
    signed = 0
    for it in ledger.get("items") or []:
        state = it.get("state")
        if state not in ("verified", "promoted"):
            continue
        signed += 1
        kp = it.get("kp_id", "?")
        who = (it.get("reviewer") or "").strip()
        when = (it.get("reviewed_at") or "").strip()
        if not who:
            bad.append(f"{kp}：state={state} 但 reviewer 为空")
        elif not _is_human(who):
            bad.append(f"{kp}：reviewer「{who}」是代理标识，不能作为签字人")
        if not DATE_RE.match(when):
            bad.append(f"{kp}：reviewed_at 非法（{when or '空'}）")

    # 节点侧也要查：台账说签了，节点却没有 reviewer，说明有人绕过 promote 手改了节点
    for it in ledger.get("items") or []:
        if it.get("state") != "promoted":
            continue
        node_path = SUBJECT_DIR / f"{it['kp_id']}.json"
        if not node_path.is_file():
            bad.append(f"{it['kp_id']}：台账已 promoted 但节点文件不存在")
            continue
        node = json.loads(node_path.read_text(encoding="utf-8"))
        if node.get("status") != "reviewed":
            bad.append(f"{it['kp_id']}：台账 promoted 但节点 status={node.get('status')}")
        if not (node.get("reviewer") or "").strip():
            bad.append(f"{it['kp_id']}：节点无 reviewer（疑似手改节点绕过 promote）")

    # 暂认侧（BC-DEC-KML-005）：不许有任何"像签过"的痕迹，台账与节点必须同为 provisional
    prov = 0
    for it in ledger.get("items") or []:
        if it.get("state") != "provisional":
            continue
        prov += 1
        kp = it.get("kp_id", "?")
        if (it.get("reviewer") or "").strip():
            bad.append(f"{kp}：台账 provisional 却有 reviewer，暂认被写成了签字")
        if (it.get("reviewed_at") or "").strip():
            bad.append(f"{kp}：台账 provisional 却有 reviewed_at")
        if not isinstance(it.get("provisional"), dict):
            bad.append(f"{kp}：台账 provisional 缺 provisional 块（决策人/日期/工单）")
        for ref in it.get("source_refs") or []:
            if ref.get("verified") is True:
                bad.append(f"{kp}：provisional 条目的来源被标成 verified=true")
        node_path = SUBJECT_DIR / f"{kp}.json"
        if not node_path.is_file():
            bad.append(f"{kp}：台账 provisional 但节点文件不存在")
            continue
        node = json.loads(node_path.read_text(encoding="utf-8"))
        if node.get("status") != "provisional":
            bad.append(f"{kp}：台账 provisional 但节点 status={node.get('status')}")
        if (node.get("reviewer") or "").strip():
            bad.append(f"{kp}：节点 provisional 却有 reviewer")

    print(f"[verify] 已签 {signed} 条 / 暂认 {prov} 条 / 台账共 {len(ledger.get('items') or [])} 条")
    for b in bad:
        print(f"  [FAIL] {b}")
    if bad:
        print("[AG8] FAIL：签字来源可疑")
        return 1
    if prov:
        print(f"[AG8] PASS：已签条目签字人合法，台账与节点一致（另有 {prov} 条暂认，"
              f"未计入已签，待人工抽检）")
    else:
        print("[AG8] PASS：已签条目签字人合法，台账与节点一致")
    return 0


def _fill_content(item: Dict[str, Any], node: Dict[str, Any]) -> None:
    """把台账里的成稿内容写进节点，但**不**写 reviewer。

    这是暂认能出板书的前提：节点的 `def` 一直是【待校】占位，板书生成器拿到占位
    就等于拿到空题。内容来自 AI 初校稿（台账 `def_final`），责任仍在人——所以
    status 停在 provisional，`reviewer` 与 `source_refs[].verified` 都不动。
    """
    if (item.get("def_final") or "").strip():
        node["def"] = item["def_final"].strip()
    if item.get("common_errors"):
        node["common_errors"] = item["common_errors"]
    if item.get("source_refs"):
        node["source_refs"] = item["source_refs"]


def cmd_provisional(a) -> int:
    """把待签条目置为「暂认放行」（BC-DEC-KML-005）。

    为什么需要这个状态：签字要排期，而开发不能等。原来的三态只有「签了」和
    「没签」，没签就连板书都不许出，结果是整条 KML 线停在 T802 上。

    但它**不是**签字，所以这里刻意做三件事：
      1. 不写 reviewer、不写 reviewed_at、不改 source_refs[].verified
      2. 必须记 decided_by / decided_at / ticket，谁决定的、哪天、哪张工单
      3. 只处理 pending；已 verified/promoted 的不动，避免把真签降级成暂认

    欠账要可数。`check` 与看板都会报「暂认待抽检 N 条」，GUI 抽检入口（T802B）
    就是照这份清单干活，签完才转 reviewed。
    """
    who = (getattr(a, "decided_by", "") or "").strip()
    if not who:
        raise SystemExit("[FAIL] 必须显式给 --decided-by（谁同意先不人工核，要留名）")
    if _is_human(who) is False:
        # 决策人不是签字人，可以是任何自然人；但用代理标识当决策人等于无人负责
        raise SystemExit(f"[FAIL] decided_by「{who}」是代理标识，必须写真实决策人")
    when = (getattr(a, "date", None) or dt.date.today().isoformat()).strip()
    if not DATE_RE.match(when):
        raise SystemExit(f"[FAIL] --date 须为 YYYY-MM-DD，收到「{when}」")
    if dt.date.fromisoformat(when) > dt.date.today():
        raise SystemExit("[FAIL] --date 晚于今天")

    ids = [s.strip() for s in (getattr(a, "ids", None) or "").split(",") if s.strip()]
    ledger = load_ledger()
    items = ledger.get("items") or []
    by_id = {it["kp_id"]: it for it in items}
    if ids:
        unknown = [i for i in ids if i not in by_id]
        if unknown:
            raise SystemExit(f"[FAIL] 台账里没有：{', '.join(unknown)}")

    block = {"decided_by": who, "decided_at": when, "ticket": "T802",
             "reason": "开发期不阻挡：先按暂认放行，真实抽检与签字后置到 GUI 入口（T802B）"}

    done: List[str] = []
    refilled: List[str] = []
    skipped: List[str] = []
    for it in items:
        kp = it["kp_id"]
        if ids and kp not in ids:
            continue
        state = it.get("state")
        node_path = SUBJECT_DIR / f"{kp}.json"
        if not node_path.is_file():
            skipped.append(f"{kp}(无节点)")
            continue
        node = json.loads(node_path.read_text(encoding="utf-8"))
        def_is_placeholder = str(node.get("def") or "").startswith(PLACEHOLDER)

        if state in ("verified", "promoted"):
            skipped.append(f"{kp}({state})")
            continue
        if state == "provisional":
            # 已经暂认过：只有当节点定义还是【待校】占位时才补写内容。
            # 这是为了让"暂认"真的能出板书——占位定义出不了题，等于没放行。
            if not def_is_placeholder:
                skipped.append(f"{kp}(已有内容)")
                continue
            _fill_content(it, node)
            if a.write:
                node_path.write_text(json.dumps(node, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
            refilled.append(kp)
            continue
        if str(node.get("status")) == "frozen":
            skipped.append(f"{kp}(节点已 frozen)")
            continue

        it["state"] = "provisional"
        it["provisional"] = dict(block)
        # 显式清空，防止历史脏数据里残留 reviewer 让暂认看起来像签字
        it["reviewer"] = None
        it["reviewed_at"] = None
        for ref in it.get("source_refs") or []:
            ref["verified"] = False

        node["status"] = "provisional"
        node["provisional"] = dict(block)
        node.pop("reviewer", None)
        _fill_content(it, node)
        done.append(kp)

        if a.write:
            node_path.write_text(json.dumps(node, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")

    if a.write and (done or refilled):
        ledger["updated"] = when
        (SUBJECT_DIR / "review-ledger.json").write_text(
            json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    total = len(items)
    n_prov = sum(1 for it in items if it.get("state") == "provisional")
    print(f"[provisional] {'已写盘' if a.write else 'dry-run'}：本轮新转 {len(done)} 条，"
          f"补写内容 {len(refilled)} 条，暂认合计 {n_prov}/{total} 条")
    if skipped:
        print(f"  跳过 {len(skipped)} 条：{', '.join(skipped[:6])}"
              + (" …" if len(skipped) > 6 else ""))
    if done:
        print(f"  决策人：{who}　日期：{when}　工单：T802")
        print("  注意：这些条目**未**经人工核过，未写 reviewer，不得据以冻结或对外声明已校。")
    if not a.write and done:
        print("\n以上为 dry-run；加 --write 才会写入。")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kp_signoff",
                                 description="T802 签字材料：准备 / 预检 / 回填")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, helptext in (
        ("prepare", cmd_prepare, "生成签字单与回填 CSV"),
        ("check", cmd_check, "只报机器可判的待补项"),
        ("apply", cmd_apply, "读回填 CSV 推进台账"),
        ("provisional", cmd_provisional, "置为暂认放行（不签字，BC-DEC-KML-005）"),
        ("verify", cmd_verify, "防伪校验：已签条目必须签的是人（AG8）"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--root", default=str(DEFAULT_ROOT),
                       help="科目目录（默认会计科；自测时可指向临时副本）")
        if name == "apply":
            p.add_argument("--write", action="store_true", help="真写盘并 promote")
            p.add_argument("--csv", default=None,
                           help="回填表路径（默认 _build/signoff/<科目>-signoff.csv）")
        if name == "provisional":
            p.add_argument("--write", action="store_true", help="真写盘")
            p.add_argument("--decided-by", default="", help="决策人姓名（必填，不可写代理标识）")
            p.add_argument("--date", default=None, help="决策日期，默认今天")
            p.add_argument("--ids", default="", help="只处理这些 kp_id，逗号分隔")
        p.set_defaults(func=fn)
    args = ap.parse_args(argv)
    set_root(args.root)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

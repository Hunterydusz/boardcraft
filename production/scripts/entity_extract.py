"""阶段③：cards 硬参数 → wiki/entities 参数实体登记。

职责（遵守 AGENTS.md 第 5.1 / 7 节，为 #53「板内硬参数 ↔ entities 登记表」一致性 Lint 供数据）：
- 从已复核卡片正文抽取**可溯源的硬参数**（税率档、比例、年限等口径值）；
- 按主题归并为 parameter 实体，沉淀到 ``wiki/entities/*.md`` 与 ``manifests/entity-manifest.json``；
- 每条参数必须回指 ``source_id`` / ``card_id``；同键冲突标记 ``needs_review``，不强行合并；
- 裸数字（章节号、年份、概率/计提比例）噪声大，**不自动登记**——只收录带明确口径句式（如「X% 适用于 …」）的参数。

保守边界：
- 本脚本只做候选归集与登记，不臆造卡片中不存在的取值；未被规则识别的参数留待人工复核补录。
- 自动抽取仅覆盖分档比例税率；累进区间税率、折算比例、年限口径结构复杂，留人工/后续规则扩展。
- 参数取值必须能在来源 parsed/raw 原文中命中才登记，未命中计入 unverified 不登记。

用法：
    python scripts/entity_extract.py                # 扫描卡片并重建 entities 清单
    python scripts/entity_extract.py --dry-run      # 只输出候选，不写盘
    python scripts/entity_extract.py --card CARD-TOP-0080
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import common


# 主题规则：命中标题或正文关键词 → 归并到一个 parameter 实体。
# keyword 命中即视为该卡属于本主题，仅抽取本主题下的口径参数，避免跨税种误纳。
# 累进区间税率（如个税七级、土增超率累进）折算结构复杂，本阶段不纳入自动规则，留人工补录。
TOPIC_RULES: List[Dict[str, Any]] = [
    {
        "keyword": "增值税",
        "name": "增值税税率",
        "slug": "vat",
        "definition": "增值税按纳税人身份与应税行为适用不同税率档；小规模及简易计税适用征收率。",
        "conditions": "一般计税方法下，按销售货物、劳务、服务、无形资产、不动产及进口货物对应档税率计税；出口货物及规定服务适用零税率。",
        "exclude": ["土地增值税"],
    },
    {
        "keyword": "企业所得税",
        "name": "企业所得税税率",
        "slug": "eit",
        "definition": "企业所得税按纳税人身份与所得类型适用比例税率；高新技术企业等减按优惠税率。",
        "conditions": "居民企业一般税率 25%；高新技术企业等减按 15%；非居民未设机构的境内所得按预提所得税优惠税率 10%。",
        "exclude": ["土地增值税"],
    },
    {
        # 城建税为地区差别比例三档，烟叶税为单一比例税率；均为分档比例，可自动登记。
        "keyword": "城建税",
        "name": "城建税与烟叶税税率",
        "slug": "city-leaf",
        "definition": "城建税按纳税人所在地适用地区差别比例税率；烟叶税按收购金额适用单一比例税率。",
        "conditions": "城建税：市区 7%、县城建制镇 5%、其他地区 1%；烟叶税：比例税率 20%。",
        "exclude": [],
    },
    {
        # 车购税为单一比例税率；同卡车船税为定额税额、印花税为 ‰ 千分比，均不被本规则纳入。
        "keyword": "车辆购置税",
        "name": "车辆购置税税率",
        "slug": "purchase",
        "definition": "车辆购置税对购置并自用应税车辆按不含增值税价格一次性征收，适用统一比例税率。",
        "conditions": "车辆购置税统一比例税率 10%，在办理车辆登记前一次性申报缴纳。",
        "exclude": [],
    },
]

# 百分比口径：只在「税率 / 征收率」语境行内取值；概率、扣除限额、计提比例行不登记。
RATE_RE = re.compile(r"\d+(?:\.\d+)?%")
TAX_CONTEXT = ("税率", "征收率")
# 裸年份/年限噪声大（章节号、出版年份混入），本阶段不自动抽取年限参数。


@dataclass
class Param:
    """单条可溯源硬参数。"""

    key: str
    label: str
    value: str
    scope: str
    source_id: str
    card_id: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "scope": self.scope,
            "source_id": self.source_id,
            "card_id": self.card_id,
        }


@dataclass
class Entity:
    entity_id: str
    name: str
    slug: str
    definition: str
    conditions: str
    status: str = "stable"
    source_ids: List[str] = field(default_factory=list)
    card_ids: List[str] = field(default_factory=list)
    params: List[Param] = field(default_factory=list)
    created: str = ""
    updated: str = ""


def _norm(text: str) -> str:
    """去掉空白，宽松比对数字口径是否在原始解析文本中出现。"""
    return re.sub(r"\s+", "", text or "")


def extract_params(
    card: Dict[str, Any], topic: Dict[str, Any], source_text: str
) -> tuple[List[Param], List[str]]:
    """从单卡正文抽取本主题下可登记的税率参数。

    返回 (登记参数, 未命中原文的取值列表)；未命中原文的参数不登记，避免臆造。
    """
    path = common.ROOT / card["path"]
    if not path.exists():
        return [], []
    _, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
    source_id = (card.get("source_ids") or [card.get("source_id") or ""])[0]
    card_id = card["card_id"]
    prefix = topic["slug"]
    src_norm = _norm(source_text)
    params: List[Param] = []
    unverified: List[str] = []
    seen: set[str] = set()

    for line in body.splitlines():
        if not any(k in line for k in TAX_CONTEXT):
            continue  # 非税率语境行（概率/扣除限额/计提比例）不登记
        # 按分号拆子句，每个百分比归属到其所在子句，避免一行多档串用同一范围。
        for clause in re.split(r"[；;]", line):
            scope = clause.lstrip("- ").strip()
            if not scope:
                continue
            for value in RATE_RE.findall(clause):
                # 溯源校验：取值必须能在原始解析文本中命中
                if src_norm and value not in src_norm:
                    unverified.append(value)
                    continue
                key = f"{prefix}-rate-{value.replace('%', '')}"
                if key in seen:
                    continue
                seen.add(key)
                params.append(
                    Param(
                        key=key,
                        label=scope[:18],
                        value=value,
                        scope=scope,
                        source_id=source_id,
                        card_id=card_id,
                    )
                )

    # 零税率无百分比数字，按短语单独登记（仅增值税主题）。
    if "零税率" in body and f"{prefix}-rate-zero" not in seen:
        if not src_norm or "零税率" in src_norm:
            seen.add(f"{prefix}-rate-zero")
            params.append(
                Param(
                    key=f"{prefix}-rate-zero",
                    label="出口货物及规定服务",
                    value="零税率",
                    scope="出口货物及规定服务",
                    source_id=source_id,
                    card_id=card_id,
                )
            )
    return params, unverified


class EntityExtractPipeline:
    """卡片 → 参数实体 → entities 页面 + 清单登记。"""

    def __init__(self, card_filter: Optional[str] = None) -> None:
        self.card_manifest = common.load_json(common.CARD_MANIFEST)
        self.entity_manifest = common.load_json(common.ENTITY_MANIFEST)
        self.source_manifest = common.load_json(common.SOURCE_MANIFEST)
        self._sources = {s["source_id"]: s for s in self.source_manifest.get("sources", [])}
        existing = [e["entity_id"] for e in self.entity_manifest.get("entities", [])]
        self._existing_ids = existing
        self._existing_by_slug = {
            e.get("topic"): e
            for e in self.entity_manifest.get("entities", [])
            if e.get("category") == "parameter"
        }
        self._ent_seq = self._max_seq(existing)
        self.card_filter = card_filter
        self.unverified: List[str] = []

    @staticmethod
    def _max_seq(ids: List[str]) -> int:
        max_n = 0
        for item in ids:
            m = re.search(r"-(\d{4})$", item or "")
            if m:
                max_n = max(max_n, int(m.group(1)))
        return max_n

    def _next_ent_id(self) -> str:
        self._ent_seq += 1
        return f"ENT-PAR-{self._ent_seq:04d}"

    def _cards(self) -> List[Dict[str, Any]]:
        cards = self.card_manifest.get("cards", [])
        if self.card_filter:
            cards = [c for c in cards if c["card_id"] == self.card_filter]
        return cards

    def _topic_for(self, title: str, body: str) -> Optional[Dict[str, Any]]:
        # 只按标题归类，避免正文交叉引用（如城建税以增值税为依据）把子串误判到别的税种；
        # exclude 排除同名子串（如「土地增值税」不属于增值税）。
        for rule in TOPIC_RULES:
            if rule["keyword"] not in title:
                continue
            if any(ex in title for ex in rule.get("exclude", [])):
                continue
            return rule
        return None

    def build(self) -> List[Entity]:
        entities: Dict[str, Entity] = {}
        for card in self._cards():
            path = common.ROOT / card["path"]
            if not path.exists():
                continue
            # 题集卡（question）为真题选项叙述，口径噪声大，不作参数取值依据。
            if card.get("type") == "question":
                continue
            _, body = common.split_frontmatter(path.read_text(encoding="utf-8"))
            topic = self._topic_for(card.get("title", ""), body)
            if not topic:
                continue
            sid = (card.get("source_ids") or [card.get("source_id") or ""])[0]
            source_text = common.source_text(self._sources.get(sid, {}))
            params, unverified = extract_params(card, topic, source_text)
            self.unverified.extend(f"{card['card_id']}:{v}" for v in unverified)
            if not params:
                continue
            if topic["slug"] not in entities:
                prev = self._existing_by_slug.get(topic["slug"])
                eid = prev["entity_id"] if prev else self._next_ent_id()
                self._existing_ids.append(eid)
                entities[topic["slug"]] = Entity(
                    entity_id=eid,
                    name=topic["name"],
                    slug=topic["slug"],
                    definition=topic["definition"],
                    conditions=topic["conditions"],
                    # 幂等：已登记的实体沿用原 created / updated，重跑不改日期；
                    # 内容真的变了才在汇总阶段把 updated 推到今天（见 `_stamp_dates`）。
                    created=(prev or {}).get("created") or common.today(),
                    updated=(prev or {}).get("updated") or common.today(),
                )
            ent = entities[topic["slug"]]
            # 实体复核标记：任一贡献卡非 stable，整体降为 needs_review（卡片本身待复核）。
            if card.get("status") != "stable":
                ent.status = "needs_review"
            added_any = False
            for p in params:
                # 去重：同 key+value+scope
                if any(x.key == p.key and x.value == p.value for x in ent.params):
                    continue
                # 同 key 不同取值 → 冲突，标记待复核，不合并
                clash = next((x for x in ent.params if x.key == p.key and x.value != p.value), None)
                if clash:
                    ent.status = "needs_review"
                    continue
                ent.params.append(p)
                added_any = True
            if added_any:
                if card["card_id"] not in ent.card_ids:
                    ent.card_ids.append(card["card_id"])
                if sid and sid not in ent.source_ids:
                    ent.source_ids.append(sid)
        # 补 id：setdefault 时已占位；按顺序确保编号唯一
        out: List[Entity] = []
        for slug, ent in entities.items():
            if not ent.entity_id:
                ent.entity_id = self._next_ent_id()
                self._existing_ids.append(ent.entity_id)
            self._stamp_dates(ent)
            out.append(ent)
        return out

    def _stamp_dates(self, ent: Entity) -> None:
        """内容未变则保持原 updated；参数 / 关联卡 / 状态有任何变化才推到今天。"""
        prev = self._existing_by_slug.get(ent.slug)
        if not prev:
            return
        same = (
            prev.get("status") == ent.status
            and list(prev.get("card_ids") or []) == list(ent.card_ids)
            and list(prev.get("source_ids") or []) == list(ent.source_ids)
            and [p.to_dict() for p in ent.params] == list(prev.get("params") or [])
        )
        if not same:
            ent.updated = common.today()

    def _card_path(self, card_id: str) -> str:
        for c in self.card_manifest.get("cards", []):
            if c["card_id"] == card_id:
                return c["path"]
        return f"cards/{card_id}.md"

    def _render_md(self, ent: Entity) -> str:
        src_links = "、".join(f"[{s}](../../../wiki/sources/{s}.md)" for s in ent.source_ids)
        card_links = "、".join(
            f"[{c}](../../../{self._card_path(c)})" for c in ent.card_ids
        )
        rows = "\n".join(
            f"| {p.label} | {p.value} | {p.source_id} | {p.scope} |" for p in ent.params
        )
        return (
            "---\n"
            f"entity_id: {ent.entity_id}\n"
            f"name: {ent.name}\n"
            "category: parameter\n"
            f"status: {ent.status}\n"
            f"created: {ent.created}\n"
            f"updated: {ent.updated}\n"
            "---\n\n"
            f"# {ent.name}\n\n"
            f"## 定义\n{ent.definition}\n\n"
            "## 关键参数 / 口径\n"
            "| 项目 | 取值 | 依据版本 | 备注 |\n"
            "| --- | --- | --- | --- |\n"
            f"{rows}\n\n"
            f"## 适用条件\n{ent.conditions}\n\n"
            "## 关联\n"
            f"- 来源：{src_links or '（待补）'}\n"
            f"- 引用卡片：{card_links or '（待补）'}\n"
        )

    def write(self, entities: List[Entity]) -> None:
        common.ENTITIES_DIR.mkdir(parents=True, exist_ok=True)
        # 重写本脚本登记的 parameter 实体页；其他手工 concept/standard 实体不动。
        existing = self.entity_manifest.get("entities", [])
        keep = [e for e in existing if e.get("category") != "parameter"]

        for ent in entities:
            md = self._render_md(ent)
            fname = f"{ent.entity_id.lower()}-{ent.slug}.md"
            (common.ENTITIES_DIR / fname).write_text(md, encoding="utf-8")
            keep.append(
                {
                    "entity_id": ent.entity_id,
                    "name": ent.name,
                    "category": "parameter",
                    "topic": ent.slug,
                    "status": ent.status,
                    "source_ids": ent.source_ids,
                    "card_ids": ent.card_ids,
                    "params": [p.to_dict() for p in ent.params],
                    "created": ent.created,
                    "updated": ent.updated,
                }
            )

        manifest = {
            "_schema": {
                "description": "参数 / 准则 / 概念实体登记清单，由 entity_extract.py 维护；供 Lint 一致性比对。",
                "param_rule": "仅登记带明确口径句式的硬参数；裸数字（章节号/年份/概率）不自动登记。",
            },
            "entities": keep,
        }
        common.save_json(common.ENTITY_MANIFEST, manifest)

    def report(self, entities: List[Entity]) -> Dict[str, Any]:
        total_params = sum(len(e.params) for e in entities)
        return {
            "entities": len(entities),
            "params": total_params,
            "unverified": len(self.unverified),
            "needs_review": [e.entity_id for e in entities if e.status == "needs_review"],
            "detail": [
                {"entity_id": e.entity_id, "name": e.name, "params": len(e.params),
                 "cards": e.card_ids, "status": e.status}
                for e in entities
            ],
        }


def main() -> None:
    ap = argparse.ArgumentParser(description="硬参数 → entities 参数实体登记")
    ap.add_argument("--dry-run", action="store_true", help="只输出候选，不写盘")
    ap.add_argument("--card", help="仅处理指定 card_id")
    args = ap.parse_args()

    pipe = EntityExtractPipeline(card_filter=args.card)
    entities = pipe.build()
    report = pipe.report(entities)

    if not args.dry_run:
        pipe.write(entities)
        common.append_log(
            action="entity_extract",
            target=f"entities/{report['entities']}个参数实体",
            reason="#53 沉淀 entities 参数表，解锁板内硬参数一致性 Lint",
            actor="entity_extract.py",
            note=f"params={report['params']}; needs_review={report['needs_review']}; unverified={report['unverified']}",
        )

    print(f"实体 {report['entities']} 个，参数 {report['params']} 条")
    for d in report["detail"]:
        print(f"  {d['entity_id']} {d['name']} 参数{d['params']} 卡{d['cards']} [{d['status']}]")
    if args.dry_run:
        print("（dry-run，未写盘）")


if __name__ == "__main__":
    main()

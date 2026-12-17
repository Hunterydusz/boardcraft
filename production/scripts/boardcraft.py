"""BoardCraft 单机备课 + 批量出片统一 CLI 入口。

本文件是**薄路由壳**：按子命令把剩余参数透传给对应脚本模块的 ``main()``，
不重复解析参数、不改写内核规则。内核模块仍可被其它入口（GUI / 未来服务层）复用。

用法（等价于直接调对应脚本）::

    python scripts/boardcraft.py search --search "增值税税率"
    python scripts/boardcraft.py board --card CARD-TOP-0080
    python scripts/boardcraft.py batch --stable --dry
    python scripts/boardcraft.py raq --card CARD-TOP-0080
    python scripts/boardcraft.py review --list
    python scripts/boardcraft.py index
    python scripts/boardcraft.py ingest inbox/xxx.pdf
    python scripts/boardcraft.py deps

子命令 → 模块映射见 ``COMMANDS``；``deps`` 为内置依赖探测，不走子模块 main。
"""
from __future__ import annotations

import argparse
import importlib
import sys
from typing import Dict, List

import deps

# 子命令名 → 脚本模块名（同目录，随 scripts 一起进 sys.path）
COMMANDS: Dict[str, str] = {
    "ingest": "wiki_ingest",        # inbox → raw 固化 + 来源登记
    "parse": "parse_raw",           # raw 二进制 → parsed 文本缓存（--engine 切换后端）
    "chapters": "chapter_split",     # 大来源切证据窗口（parsed/chunks/）
    "card-gen": "wiki_card_gen",    # 来源派生业务卡片
    "card-audit": "card_audit",     # 卡片要点 ↔ 证据窗口覆盖体检（晋升前预检）
    "entity": "entity_extract",     # 硬参数实体抽取登记
    "index": "wiki_index_sync",     # 重建 INDEX / wiki 索引并 Lint
    "source-page": "wiki_source_backfill",  # 补齐缺失的 wiki/sources 来源摘要页
    "search": "rag_retriever",      # RAG 检索（--search / --index）
    "board": "board_gen",           # 生成板书 JSON
    "raq": "raq_evaluator",         # 单卡 RAQ 评测
    "pptx": "board_pptx",           # 板书 JSON → 原生 PPTX（经 ppt-master）
    "audit": "board_audit",         # 板书版面体检 / 拆页 / 口播 / 时长 / 产物溯源
    "video": "board_video",         # 板书 JSON → MP4（复用 ppt-master SVG 画板）
    "approve": "export_approve",    # 成片 / PPTX 审批盖章（核哈希、留审核人）
    "calibrate": "tts_calibrate",   # 用真实 TTS 校准口播语速（字/秒）
    "batch": "batch_render",        # 批量板书→脚本→渲染→合成
    "review": "review_cards",       # 人工核验与 stable 晋升
    "review-queue": "review_queue",  # 生成人工核验清单（Markdown）
    "raq-queue": "raq_queue",        # 生成低分板回流清单（Markdown）
    "qverify": "question_verify",    # 题卡 ↔ raw 题库一致性核验
    "rag-eval": "rag_eval",         # 检索命中率 recall/MRR 评测
    "skills": "skill_check",        # 技能资产校验（五件套 + 漂移 + 评估集）
    "bots": "bot_check",            # Bot 清单校验（技能挂载 + 权限 + 覆盖）
}

# 命令分组说明（仅用于顶层 --help 展示）
_GROUPS: Dict[str, List[str]] = {
    "落库与沉淀": ["ingest", "parse", "chapters", "card-gen", "card-audit", "entity", "source-page", "index"],
    "备课与检索": ["search", "board", "review", "review-queue", "qverify", "rag-eval"],
    "出片与评测": ["calibrate", "raq", "raq-queue", "batch", "pptx", "video", "audit", "approve"],
    "技能资产": ["skills", "bots"],
}


def _print_help() -> None:
    print("BoardCraft 统一入口：boardcraft <command> [参数...]")
    print("参数透传给对应脚本，子命令帮助：boardcraft <command> --help\n")
    for group, cmds in _GROUPS.items():
        print(f"[{group}]")
        for c in cmds:
            print(f"  {c:10s} → {COMMANDS[c]}")
        print()
    print("  deps       探测解析(markitdown)/渲染/配音/合成 依赖可用性")


def _run_module(module_name: str, rest: List[str]) -> None:
    """重置 argv 后调用子模块 main，保持各脚本原有参数解析与退出码。"""
    sys.argv = [module_name, *rest]
    module = importlib.import_module(module_name)
    module.main()


def _run_deps() -> None:
    """内置依赖探测：按解析 / 渲染 / 配音 / 合成 / PPTX 导出的分组检查并打印缺失提示。

    解析组（parse）与 PPTX 导出组（pptx）只作信息展示，不计入退出码：
    解析的 markitdown 与内建库互为兜底；PPTX 只有 ``bc pptx`` 才需要，
    只要 MP4 或只做知识层的分发包可以不装 ppt-master。
    """
    groups = {
        "解析 PARSE": deps.PARSE_DEPS,
        "渲染 RENDER": deps.RENDER_DEPS,
        "配音 AUDIO": deps.AUDIO_DEPS,
        "合成 COMPOSE": deps.COMPOSE_DEPS,
        "导出 PPTX": deps.PPTX_DEPS,
    }
    informational = {"解析 PARSE", "导出 PPTX"}
    any_missing = False
    for label, required in groups.items():
        report, missing = deps.check_deps(required)
        status = "缺失 " + ",".join(missing) if missing else "就绪"
        print(f"[{label}] {status}")
        for key in required:
            mark = "✓" if report.get(key) else "✗"
            print(f"    {mark} {key}")
        if missing:
            print(f"    提示：{deps.missing_hint(missing)}")
            if label not in informational:
                any_missing = True
    sys.exit(2 if any_missing else 0)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="boardcraft",
        description="BoardCraft 单机备课 + 批量出片统一 CLI 入口（薄路由壳）",
        add_help=False,
    )
    parser.add_argument("command", nargs="?", help="子命令，见下方说明")
    args, rest = parser.parse_known_args()

    if not args.command or args.command in ("-h", "--help", "help"):
        _print_help()
        return

    if args.command == "deps":
        _run_deps()
        return

    if args.command not in COMMANDS:
        parser.error(f"未知子命令：{args.command}；可用：{', '.join(COMMANDS)} / deps")

    _run_module(COMMANDS[args.command], rest)


if __name__ == "__main__":
    main()

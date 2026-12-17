"""把统一 CLI 打包成单文件 ``bc.exe``（PyInstaller）。

为什么需要显式写 hidden-import：``boardcraft.py`` 用 ``importlib.import_module``
动态调用子命令模块，PyInstaller 静态分析看不到这些依赖，不声明就会在运行时报
``ModuleNotFoundError``。

用法::

    # 1) 准备独立构建环境（不污染仓库运行环境）
    py -3.14 -m venv _build\\venv-bc
    _build\\venv-bc\\Scripts\\python.exe -m pip install pyinstaller python-pptx pypdf

    # 2) 打包
    _build\\venv-bc\\Scripts\\python.exe scripts\\build_bc.py

产物：``_build\\dist\\bc.exe``。放在仓库根或任意子目录都能用（会自动向上找仓库根，
也可用 ``BOARDCRAFT_ROOT`` 显式指定）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "_build" / "dist"
WORK = ROOT / "_build" / "work"
SPEC = ROOT / "_build"

ENTRY = ROOT / "scripts" / "bc_entry.py"

# 动态 import 的子命令模块 + 公共底座，必须显式声明
HIDDEN_IMPORTS = [
    "common", "config", "deps", "llm_client", "parsers", "ir",
    "wiki_ingest", "wiki_card_gen", "wiki_generator", "entity_extract",
    "wiki_source_backfill",
    "wiki_index_sync", "rag_retriever", "board_gen", "raq_evaluator",
    "batch_raq", "review_cards", "rag_eval", "skill_check", "bot_check",
    "parse_raw", "raw_reindex", "question_bank_import", "bom_import",
    "batch_render", "render_pipeline", "manim_render", "tts_script",
    "tts_voice", "compose_video", "visual_check",
]

# 出片阶段的重依赖不打包：体积大且本机可能没有，bc deps 会如实报告缺失
EXCLUDES = [
    "manim", "edge_tts", "pydub", "numpy", "matplotlib", "PIL", "openai",
    "faiss", "sentence_transformers", "torch", "tkinter", "pytest",
    "fitz", "pdfplumber", "scipy", "pandas",
]


def main() -> int:
    if not ENTRY.exists():
        print(f"缺少打包入口：{ENTRY}")
        return 2
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile",
        "--name", "bc",
        "--paths", str(ROOT / "scripts"),
        "--distpath", str(DIST),
        "--workpath", str(WORK),
        "--specpath", str(SPEC),
    ]
    for m in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", m]
    for m in EXCLUDES:
        cmd += ["--exclude-module", m]
    cmd.append(str(ENTRY))

    print("执行：", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode
    exe = DIST / "bc.exe"
    if not exe.exists():
        print("打包结束但未找到 bc.exe")
        return 3
    print(f"[完成] {exe}  {exe.stat().st_size / 1024 / 1024:.2f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())

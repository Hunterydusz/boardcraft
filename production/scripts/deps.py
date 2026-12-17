"""依赖前置探测：解析（markitdown）/ 渲染（manim）/ 配音（edge_tts）/ 合成（ffmpeg）/ PPTX 导出（ppt-master）。

集中在一处检测可用性，避免下游子进程裸栈崩溃；调用方按阶段取所需依赖：
- 解析（raw → parsed 文本）：``PARSE_DEPS``（互备关系，缺任一项都有兜底，不阻断）；
- 渲染（manim 出 mp4）：``RENDER_DEPS``；
- 配音（真实音轨）：``AUDIO_DEPS``；
- 最终合成（ffmpeg 封装）：``COMPOSE_DEPS``；
- PPTX 导出（原生可编辑稿）：``PPTX_DEPS``（ppt-master 是仓库外目录，pptx 是 pip 包）。

外部命令用 ``shutil.which`` 探测；Python 库延迟导入，缺包返回 False 而非抛错；
目录型依赖（ppt-master）延迟导入 ``board_pptx.resolve_skill_dir`` 复用同一份候选顺序。
"""

from __future__ import annotations

import importlib
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Tuple

# 阶段所需依赖键
PARSE_DEPS = ("markitdown", "pdfminer", "pptx")
RENDER_DEPS = ("manim", "ffmpeg", "ffprobe")
AUDIO_DEPS = ("edge_tts", "pydub")
COMPOSE_DEPS = ("ffmpeg", "ffprobe")
PPTX_DEPS = ("ppt_master", "pptx")

# Python 库名 → 探测用 import 名
_LIB_MODULES = {
    "markitdown": "markitdown",
    "pdfminer": "pdfminer",
    "pptx": "pptx",
    "manim": "manim",
    "edge_tts": "edge_tts",
    "pydub": "pydub",
}
# 外部命令名
_CMD_NAMES = {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}


def _ppt_master_dir() -> Path:
    """复用 board_pptx 的候选顺序解析 ppt-master 目录（延迟导入，避免顶层重依赖）。"""
    import board_pptx  # noqa: PLC0415 - 延迟导入：只在探测 PPTX 依赖时才需要

    return board_pptx.resolve_skill_dir()


def _ppt_master_available() -> bool:
    """ppt-master 是否可直接供 ``bc pptx`` 调用（目录里必须有 svg_to_pptx.py）。"""
    try:
        return (_ppt_master_dir() / "scripts" / "svg_to_pptx.py").is_file()
    except Exception:
        return False


# 目录型依赖：键 → 可用性探测函数
_PATH_PROBES: Dict[str, Callable[[], bool]] = {"ppt_master": _ppt_master_available}


def _lib_available(module: str) -> bool:
    try:
        importlib.import_module(module)
        return True
    except Exception:
        return False


def _cmd_available(name: str) -> bool:
    return shutil.which(name) is not None


def check_deps(required: Tuple[str, ...] = ()) -> Tuple[Dict[str, bool], List[str]]:
    """返回 (可用性报告, 缺失依赖键列表)。

    只探测 ``required`` 中列出的依赖；报告键覆盖全部已知依赖，未探测项为 None 占位由调用方忽略。
    """
    report: Dict[str, bool] = {}
    for key in _LIB_MODULES:
        report[key] = _lib_available(_LIB_MODULES[key]) if key in required else False
    for key in _CMD_NAMES:
        report[key] = _cmd_available(_CMD_NAMES[key]) if key in required else False
    for key, probe in _PATH_PROBES.items():
        report[key] = probe() if key in required else False
    missing = [key for key in required if not report.get(key)]
    return report, missing


def missing_hint(missing: List[str]) -> str:
    """把缺失依赖转成人类可读的安装提示。"""
    hints = {
        "markitdown": 'pip install "markitdown[pdf,pptx,docx,xlsx]"',
        "pdfminer": "pip install pdfminer.six（或装 markitdown[pdf] 一并带入）",
        "pptx": "pip install python-pptx",
        "manim": "pip install manim",
        "edge_tts": "pip install edge-tts",
        "pydub": "pip install pydub",
        "ffmpeg": "安装 ffmpeg 并加入 PATH（ffprobe 随附）",
        "ffprobe": "安装 ffmpeg 并加入 PATH（ffprobe 随附）",
        "ppt_master": "clone ppt-master 到 bc.exe 同级的 repos/ppt-master/，"
                      "或设 BOARDCRAFT_PPTMASTER_SKILL 指向其 skills/ppt-master 目录",
    }
    return "；".join(f"{k}（{hints.get(k, '请安装')}）" for k in missing)

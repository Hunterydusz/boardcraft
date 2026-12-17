"""集中配置：从 ``.env`` 读取 LLM / RAG / RAQ 参数。

不依赖 python-dotenv：手写解析，缺省值保证标准库环境也能运行。
所有敏感信息只走环境变量或本地 ``.env``，不写入 manifests / 日志。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional


def _looks_like_root(path: Path) -> bool:
    """判定目录是否为仓库根：同时有 ``cards/`` 与 ``scripts/``。"""
    return (path / "cards").is_dir() and (path / "scripts").is_dir()


def _detect_root() -> Path:
    """定位仓库根目录。

    优先级：``BOARDCRAFT_ROOT`` 环境变量 > PyInstaller 冻结态（exe 所在目录，
    并向上最多找 4 级真实仓库根）> 当前工作目录向上查找 > 源码态（``scripts/``
    的上一级）。冻结态下 ``__file__`` 指向临时解包目录，不能用它推根，否则读不到
    ``.env``、``cards/``、``templates/``。

    增加「当前工作目录向上查找」这一步，是为了让 ``pip install`` 出来的 ``bc``
    命令在任意工作区根目录下都能定位到该工作区的 ``cards/`` / ``raw/``：
    源码态下 CWD 与 ``__file__`` 指向同一处，行为不变。
    """
    env_root = os.environ.get("BOARDCRAFT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    if getattr(sys, "frozen", False):
        start = Path(sys.executable).resolve().parent
        # exe 常放在 <root>/_build/dist/ 之类的子目录，向上找真实仓库根
        for cand in (start, *list(start.parents)[:4]):
            if _looks_like_root(cand):
                return cand
        return start
    cwd = Path.cwd().resolve()
    for cand in (cwd, *list(cwd.parents)):
        if _looks_like_root(cand):
            return cand
    return Path(__file__).resolve().parent.parent


ROOT = _detect_root()
ENV_FILE = ROOT / ".env"


def _load_env_file() -> None:
    """把同目录 ``.env`` 键值注入进程环境（不覆盖已存在的真实环境变量）。"""
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file()


def _get(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


class Config:
    """流水线接入配置集中读取点。"""

    # -- LLM ----------------------------------------------------------------
    # OpenAI 兼容端点：DeepSeek / 通义 DashScope 兼容模式 / OpenAI / 本地 vLLM、Ollama 均可
    LLM_BASE_URL: str = _get("LLM_BASE_URL", "https://api.deepseek.com/v1")  # type: ignore[assignment]
    LLM_API_KEY: Optional[str] = _get("LLM_API_KEY")
    LLM_CHAT_MODEL: str = _get("LLM_CHAT_MODEL", "deepseek-chat")  # type: ignore[assignment]
    LLM_EMBED_MODEL: Optional[str] = _get("LLM_EMBED_MODEL")
    LLM_TIMEOUT: float = float(_get("LLM_TIMEOUT", "60"))  # type: ignore[arg-type]
    LLM_TEMPERATURE: float = float(_get("LLM_TEMPERATURE", "0.2"))  # type: ignore[arg-type]

    # -- RAG ----------------------------------------------------------------
    RAG_TOP_K: int = int(_get("RAG_TOP_K", "5"))  # type: ignore[arg-type]
    RAG_SCORE_THRESHOLD: float = float(_get("RAG_SCORE_THRESHOLD", "0.15"))  # type: ignore[arg-type]
    RAG_INDEX_PATH: Path = ROOT / "manifests" / "rag-index.json"
    # 检索范围：优先 cards，再补 wiki；raw 永远不进检索
    RAG_SEARCH_CARDS: bool = _get("RAG_SEARCH_CARDS", "true").lower() != "false"
    RAG_SEARCH_WIKI: bool = _get("RAG_SEARCH_WIKI", "true").lower() != "false"

    # -- RAQ ----------------------------------------------------------------
    RAQ_PASS_SCORE: float = float(_get("RAQ_PASS_SCORE", "0.75"))  # type: ignore[arg-type]
    # 语义打分重复次数：单次 LLM 打分抖动可达 ±0.1，同一份板重跑会 PASS/REVIEW 翻转；
    # 取多次的中位数（RAQ_REPEAT≥2 才生效），让「回流」判定建立在稳定分数上
    RAQ_REPEAT: int = int(_get("RAQ_REPEAT", "3"))  # type: ignore[arg-type]
    RAQ_REPORT_PATH: Path = ROOT / "manifests" / "raq-report.json"

    # -- TTS / 成片 ---------------------------------------------------------
    TTS_VOICE: str = _get("TTS_VOICE", "zh-CN-XiaoxiaoNeural")  # type: ignore[assignment]
    TTS_RATE: str = _get("TTS_RATE", "+0%")  # type: ignore[assignment]
    # 中文口播估算语速（字/秒）：默认取 edge-tts 晓晓实测值（2026-12-14，8 段 / 830 字，
    # 单段区间 4.05–4.59），换成别的音色或语速后用 tts_calibrate.py 复测并改 env
    TTS_CHARS_PER_SEC: float = float(_get("TTS_CHARS_PER_SEC", "4.22"))  # type: ignore[arg-type]
    EXPORT_DIR: Path = ROOT / _get("EXPORT_DIR", "exports")  # type: ignore[assignment]
    VIDEO_QUALITY: str = _get("VIDEO_QUALITY", "480p15")  # type: ignore[assignment]
    # 评分维度权重（合计建议为 1）
    RAQ_WEIGHTS: dict[str, float] = {
        "coverage": float(_get("RAQ_W_COVERAGE", "0.3")),  # 依据覆盖度
        "accuracy": float(_get("RAQ_W_ACCURACY", "0.3")),  # 准确性 / 硬参数一致
        "traceability": float(_get("RAQ_W_TRACE", "0.2")),  # 溯源完整性
        "clarity": float(_get("RAQ_W_CLARITY", "0.2")),  # 表达清晰度
    }

    @classmethod
    def llm_ready(cls) -> bool:
        """LLM 是否具备调用条件（有 key 且配置了聊天模型）。"""
        return bool(cls.LLM_API_KEY) and bool(cls.LLM_CHAT_MODEL)

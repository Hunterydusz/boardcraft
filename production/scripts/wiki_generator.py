"""Wiki / 卡片内容生成器：把 LLM 接到 Ingest 链路。

职责划分（与 AGENTS.md 对齐）：
- 本模块只负责**依据原始文本抽取结构化结果**，不直接改写 ``raw/``；
- 落库、写回 ``wiki/``、``cards/`` 的动作由 ingest / card_gen 脚本调用后执行；
- 无 LLM 配置时各方法返回 ``None``，上层把卡片置为 ``draft`` 占位，不臆造结论。

三类抽取能力：
- ``summarize_source``：生成来源摘要与提取要点（写 ``wiki/sources/``）；
- ``extract_entities``：抽实体口径（写 ``wiki/entities/``）；
- ``fill_card``：补全知识点卡片的标题、要点、易错点（回填 ``cards/``）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from llm_client import LLMCallError, LLMClient, LLMNotConfiguredError


class GeneratorUnavailable(RuntimeError):
    """LLM 不可用（未配置 / 余额不足 / 网络失败）时的显式中止信号。

    上层派生链路收到它必须**中止并落空**，绝不能把「（待补）」占位卡写进知识库——
    空壳卡会污染查重键、RAG 索引与 RAQ 覆盖率。
    """


class WikiGenerator:
    """基于 LLM 的知识抽取器，prompt 模板集中在此。"""

    def __init__(self, client: Optional[LLMClient] = None) -> None:
        self.client = client
        self._available = client is not None
        self.last_error: Optional[str] = None  # 最近一次调用失败原因，供中止时上报

    # -- 来源摘要 -----------------------------------------------------------

    def summarize_source(self, raw_text: str, meta: Dict[str, str]) -> Optional[Dict[str, Any]]:
        """抽取来源摘要。返回 ``{summary, points[]}``；不可用时返回 None。"""
        if not self._available:
            return None
        prompt = (
            "你是 CPA 课件知识库编辑。依据下面原始材料写一份结构化摘要。\n"
            f"材料文件名：{meta.get('original_name', '')}\n"
            f"分类：{meta.get('category', '')}\n\n"
            "原始材料：\n"
            f"{raw_text[:6000]}\n\n"
            "按 JSON 返回：{\"summary\": \"一段话摘要\", \"points\": [\"要点1\", \"要点2\"]}。\n"
            "只能依据材料内容，材料未提及的不要补；不确定的标注“待核验”。"
        )
        result = self._call_json([{"role": "user", "content": prompt}])
        return result if isinstance(result, dict) and (result.get("summary") or result.get("points")) else None

    # -- 实体抽取 -----------------------------------------------------------

    def extract_entities(self, raw_text: str) -> Optional[List[Dict[str, Any]]]:
        """抽实体口径条目。返回 ``[{name, definition, params}]``。"""
        if not self._available:
            return None
        prompt = (
            "从下列材料中抽取需要统一口径的实体（准则、概念、税率/年限/比例/公式等硬参数）。\n"
            "只抽取材料中明确出现的内容。\n\n"
            f"材料：\n{raw_text[:6000]}\n\n"
            '按 JSON 数组返回：[{"name": "实体名", "definition": "定义", '
            '"params": [{"item": "参数名", "value": "取值", "note": "依据/版本"}]}]；'
            "没有实体时返回空数组 []。"
        )
        result = self._call_json([{"role": "user", "content": prompt}])
        return result if isinstance(result, list) and all(isinstance(x, dict) for x in result) else None

    # -- 卡片补全 -----------------------------------------------------------

    def fill_card(self, source_text: str, hint_title: str) -> Optional[Dict[str, Any]]:
        """补全知识点卡片。返回 ``{title, points, pitfalls, board_tip}``。"""
        if not self._available:
            return None
        prompt = (
            "你在为 CPA 课件生成知识点业务卡片。依据原始材料整理，不得引入材料外结论。\n"
            f"参考标题：{hint_title}\n\n"
            f"原始材料：\n{source_text[:6000]}\n\n"
            '按 JSON 返回：{"title": "规范标题", "points": ["要点1", "要点2"], '
            '"pitfalls": ["易错点"], "board_tip": "板书主干与讲解顺序建议"}。'
        )
        result = self._call_json([{"role": "user", "content": prompt}])
        return result if isinstance(result, dict) and (result.get("points") or result.get("title")) else None

    # -- 内部 ----------------------------------------------------------------

    def _call_json(self, messages: List[Dict[str, str]]) -> Any:
        if not self._available:
            self.last_error = "LLM 未配置"
            return None
        # 各抽取 prompt 本身已写明 JSON 格式；直接取文本再宽容解析，
        # 不叠加强硬 system 消息（本地小模型易跑偏成脏 JSON）。
        # 调用 / 解析失败重试一次，规避冷启动与瞬时网络错误，仍失败则返回 None，
        # 并把原因记在 last_error —— 调用方据此决定是否中止而非落占位卡。
        for attempt in range(2):
            try:
                text = self.client.chat(messages, temperature=0.0)  # type: ignore[union-attr]
                parsed = self.client._parse_json_lenient(text)  # type: ignore[union-attr]
                if parsed is None:
                    self.last_error = "LLM 返回无法解析为 JSON"
                return parsed
            except LLMNotConfiguredError as exc:
                self._available = False
                self.last_error = f"LLM 未配置：{exc}"
                return None
            except LLMCallError as exc:
                # 鉴权 / 余额 / 限流这类硬错误重试无意义，直接记下原因
                self.last_error = f"LLM 调用失败：{exc}"
                return None
            except Exception as exc:  # 网络抖动等：重试一次
                self.last_error = f"{type(exc).__name__}：{exc}"
                if attempt == 0:
                    continue
                return None
        return None


def build_generator() -> WikiGenerator:
    """工厂：尝试创建 LLM 客户端；未配置时返回降级生成器（全部返回 None）。"""
    try:
        client = LLMClient()
        return WikiGenerator(client)
    except LLMNotConfiguredError:
        return WikiGenerator(client=None)

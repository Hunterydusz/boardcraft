"""LLM 统一客户端（OpenAI 兼容协议）。

设计要点：
- 只依赖标准库 ``urllib``，不强制安装 openai SDK；
- 任意兼容 ``/chat/completions`` 的服务均可接入：DeepSeek、通义 DashScope 兼容模式、
  OpenAI、本地 vLLM / Ollama（OpenAI 兼容端口）；
- 提供 ``chat`` 文本对话与 ``chat_json`` 结构化输出；
- 未配置密钥时抛出 ``LLMNotConfiguredError``，由上层决定降级或中止。

配置来源：``scripts/config.py``（读取项目根 ``.env``）。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from config import Config


class LLMNotConfiguredError(RuntimeError):
    """缺少 API Key 或模型配置，无法调用 LLM。"""


class LLMCallError(RuntimeError):
    """HTTP 调用 / 响应解析失败。"""


Message = Dict[str, str]


class LLMClient:
    """OpenAI 兼容聊天客户端，复用同一连接配置。"""

    def __init__(self, config: Optional[Config] = None) -> None:
        self.cfg = config or Config
        if not self.cfg.llm_ready():
            raise LLMNotConfiguredError(
                "未配置 LLM：请在 .env 设置 LLM_API_KEY 与 LLM_CHAT_MODEL（或确认 LLM_BASE_URL）"
            )

    # -- 对外接口 -----------------------------------------------------------

    def chat(self, messages: List[Message], temperature: Optional[float] = None) -> str:
        """发起一次对话，返回模型文本内容。"""
        payload: Dict[str, Any] = {
            "model": self.cfg.LLM_CHAT_MODEL,
            "messages": messages,
            "temperature": self.cfg.LLM_TEMPERATURE if temperature is None else temperature,
            "stream": False,
        }
        data = self._request(payload)
        return self._extract_content(data)

    def chat_json(self, messages: List[Message]) -> Any:
        """要求模型返回 JSON，并解析为 Python 对象（dict / list）。

        容错：剥离 ```json ... ``` 代码块、截取首个 JSON 数组/对象。
        """
        forced = messages + [
            {"role": "system", "content": "只输出合法 JSON，不要解释、不要 Markdown 代码块包裹。"}
        ]
        text = self.chat(forced, temperature=0.0)
        return self._parse_json_lenient(text)

    # -- 内部实现 -----------------------------------------------------------

    def _request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.cfg.LLM_BASE_URL.rstrip('/')}/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg.LLM_API_KEY}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.cfg.LLM_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:  # 业务侧错误状态码
            detail = exc.read().decode("utf-8", errors="replace")
            raise LLMCallError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMCallError(f"网络请求失败: {exc.reason}") from exc

        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LLMCallError(f"响应不是合法 JSON: {raw[:200]}") from exc

    @staticmethod
    def _extract_content(data: Dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not choices:
            raise LLMCallError(f"响应缺少 choices: {data}")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if not isinstance(content, str):
            raise LLMCallError("响应 message.content 为空或类型错误")
        return content.strip()

    @staticmethod
    def _parse_json_lenient(text: str) -> Any:
        text = text.strip()
        # 剥离代码块包裹
        fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
        if fence:
            text = fence.group(1).strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        # 截取首个完整对象或数组
        for opener, closer in (("{", "}"), ("[", "]")):
            start = text.find(opener)
            end = text.rfind(closer)
            if start != -1 and end > start:
                snippet = text[start : end + 1]
                try:
                    return json.loads(snippet)
                except json.JSONDecodeError:
                    continue
        raise LLMCallError(f"无法解析模型 JSON 输出: {text[:200]}")

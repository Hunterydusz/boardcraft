"""OpenAI 兼容端点的最小客户端（只用标准库）。

两种模式，界线必须清楚：
- `http`    ：真打 `POST {base}/chat/completions`，用于实跑；
- `offline` ：**不假装调模型**，由调用方走确定性模板，并在返回里如实标 offline。

为什么保留 offline：门禁与单测不能依赖网络与密钥，否则 CI 一断网就红，
最后大家学会的是"跳过门禁"。offline 的性质在输出的 `provider` 字段里写明，
不会被误当成模型产出。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

BASE_ENV = "BOARDCRAFT_LLM_BASE"
MODEL_ENV = "BOARDCRAFT_LLM_MODEL"
KEY_ENV = "BOARDCRAFT_LLM_KEY"
TIMEOUT_ENV = "BOARDCRAFT_LLM_TIMEOUT"

E_LLM_UNCONFIGURED = "E_LLM_UNCONFIGURED"
E_LLM_HTTP = "E_LLM_HTTP"
E_LLM_BAD_OUTPUT = "E_LLM_BAD_OUTPUT"


@dataclass
class Provider:
    base: str = ""
    model: str = ""
    key: str = ""
    timeout: float = 60.0
    mode: str = "offline"                      # http | offline
    notes: List[str] = field(default_factory=list)

    def describe(self) -> Dict[str, Any]:
        # 只回显"配没配"，绝不回显密钥本身（哪怕打码也不——打码长度会泄露位数）
        return {"mode": self.mode, "model": self.model or None,
                "base": self.base or None, "key_set": bool(self.key),
                "notes": list(self.notes)}


def from_env() -> Provider:
    base = (os.environ.get(BASE_ENV) or "").strip().rstrip("/")
    model = (os.environ.get(MODEL_ENV) or "").strip()
    key = (os.environ.get(KEY_ENV) or "").strip()
    try:
        timeout = float(os.environ.get(TIMEOUT_ENV) or 60)
    except ValueError:
        timeout = 60.0
    if base and model:
        return Provider(base=base, model=model, key=key, timeout=timeout, mode="http")
    notes = []
    if not base:
        notes.append(f"未设 {BASE_ENV}")
    if not model:
        notes.append(f"未设 {MODEL_ENV}")
    return Provider(timeout=timeout, mode="offline", notes=notes)


def chat(provider: Provider, messages: List[Dict[str, str]],
         temperature: float = 0.2, max_tokens: int = 1200) -> Tuple[str, Optional[str], Dict[str, Any]]:
    """返回 (文本, 错误码, 元信息)。错误不抛异常——上游要能"降级继续"。"""
    if provider.mode != "http":
        return "", E_LLM_UNCONFIGURED, {"provider": provider.describe()}

    url = f"{provider.base}/chat/completions"
    payload = json.dumps({
        "model": provider.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if provider.key:
        headers["Authorization"] = f"Bearer {provider.key}"

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=provider.timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return "", E_LLM_HTTP, {"status": exc.code, "provider": provider.describe()}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return "", E_LLM_HTTP, {"reason": str(exc)[:200], "provider": provider.describe()}

    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return "", E_LLM_BAD_OUTPUT, {"provider": provider.describe()}
    usage = body.get("usage") or {}
    return str(text), None, {"provider": provider.describe(), "usage": usage}

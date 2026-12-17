"""MCP stdio 服务：JSON-RPC 2.0 over newline-delimited JSON。

只实现本技能需要的四个方法：initialize / tools/list / tools/call / ping。
不引第三方 SDK，避免为一条门禁增加安装面。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

from .engine import lint
from .rules import RULES_VERSION, rules_catalog

PKG_VERSION = "0.1.0"
SERVER_NAME = "repo-lint-mcp"


def _load_skill_json() -> Dict[str, Any]:
    """tools/list 直接读 skill.json，保证"契约唯一事实来源"。"""
    p = Path(__file__).resolve().parents[2] / "skill.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _tool_defs():
    return _load_skill_json()["tools"]


def _call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "lint_run":
        return lint(
            target=args.get("target", ""),
            trace_id=args.get("trace_id", ""),
            rule_level=args.get("rule_level", "all"),
        )
    if name == "lint_rules_list":
        return {"ok": True, "rules_version": RULES_VERSION, "rules": rules_catalog()}
    raise KeyError(name)


def _ok(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(msg: Dict[str, Any]) -> Dict[str, Any]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        return _ok(msg_id, {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": PKG_VERSION},
        })
    if method in ("notifications/initialized", "initialized"):
        return {}
    if method == "ping":
        return _ok(msg_id, {})
    if method == "tools/list":
        return _ok(msg_id, {"tools": [
            {"name": t["name"], "description": t["description"],
             "inputSchema": t["input_schema"]}
            for t in _tool_defs()
        ]})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            out = _call_tool(name, args)
        except KeyError:
            return _err(msg_id, -32602, f"未知工具：{name}")
        # 业务失败用 isError 表达，不当作协议错误（否则调用方拿不到报告）
        is_error = bool(out.get("error_code"))
        return _ok(msg_id, {
            "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
            "isError": is_error,
        })
    return _err(msg_id, -32601, f"未知方法：{method}")


def main() -> int:
    # Windows 默认 stdin/stdout 是 GBK/CP936，而 MCP 线上协议要求 UTF-8；
    # 不显式改会让中文报告在调用方解码时报 UnicodeDecodeError。
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", newline="\n")
        except (AttributeError, ValueError):
            pass

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = _err(None, -32700, "JSON 解析失败")
        else:
            try:
                resp = handle(msg)
            except Exception as e:  # 服务端异常也要回一条，不能静默断流
                resp = _err(msg.get("id"), -32603, f"内部错误：{e}")
        if resp:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

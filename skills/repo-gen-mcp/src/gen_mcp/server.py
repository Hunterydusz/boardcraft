"""MCP stdio 服务（JSON-RPC 2.0，换行分隔）。与其余 repo-*-mcp 保持同一形状。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

from . import tools

PKG_VERSION = "0.1.0"
SERVER_NAME = "repo-gen-mcp"


def _tool_defs():
    p = Path(__file__).resolve().parents[2] / "skill.json"
    return json.loads(p.read_text(encoding="utf-8"))["tools"]


def _call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "gen_outline":
        return tools.gen_outline(args.get("subject", ""), args.get("kp_ids") or [],
                                 args.get("title", ""))
    if name == "gen_script":
        return tools.gen_script(args.get("subject", ""), args.get("kp_ids") or [],
                                args.get("calcs") or [], bool(args.get("no_formula", False)),
                                args.get("outline"))
    if name == "gen_board":
        return tools.gen_board(args.get("subject", ""), args.get("kp_ids") or [],
                               args.get("script_text", ""), args.get("out_dir", ""),
                               args.get("title", ""), bool(args.get("no_formula", False)))
    raise KeyError(name)


def _ok(i, result):
    return {"jsonrpc": "2.0", "id": i, "result": result}


def handle(msg: Dict[str, Any]) -> Dict[str, Any]:
    method, mid, params = msg.get("method"), msg.get("id"), (msg.get("params") or {})
    if method == "initialize":
        return _ok(mid, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                         "serverInfo": {"name": SERVER_NAME, "version": PKG_VERSION}})
    if method in ("notifications/initialized", "initialized"):
        return {}
    if method == "ping":
        return _ok(mid, {})
    if method == "tools/list":
        return _ok(mid, {"tools": [
            {"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]}
            for t in _tool_defs()]})
    if method == "tools/call":
        name = params.get("name")
        try:
            out = _call(name, params.get("arguments") or {})
        except KeyError:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"未知工具：{name}"}}
        return _ok(mid, {
            "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
            "isError": bool(out.get("error_code")),
        })
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"未知方法：{method}"}}


def main() -> int:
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
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "解析失败"}}), flush=True)
            continue
        resp = handle(msg)
        if resp:
            print(json.dumps(resp, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

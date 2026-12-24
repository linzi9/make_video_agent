#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Call a tool on any configured local MCP server via stdio (works inside Doubao CLI Bash/PowerShell).

Examples:
  python call_mcp.py --server photocraft --list-tools
  python call_mcp.py --server photocraft --tool command_list --args '{"compact": true}'
  python call_mcp.py --server hyperframes --tool hf_lint --args '{"project_dir": "C:/.../build"}'
"""
import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_str(value: str) -> str:
    def repl(m: re.Match) -> str:
        name = m.group(1)
        val = os.environ.get(name, "")
        if not val:
            raise RuntimeError(
                f"MCP 配置引用了环境变量 ${{{name}}}，但当前环境未设置该变量。"
                f"请设置环境变量，或在 mcp_servers/servers.local.json（不入库）中配置本机命令路径。"
            )
        return val

    return _VAR_RE.sub(repl, value)


def _resolve_spec(raw: dict) -> dict:
    spec = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in raw.items()}
    cmd = str(spec.get("command") or "").strip()
    if not cmd:
        raise RuntimeError("MCP 配置缺少 command 字段")
    if cmd in ("python", "python3"):
        cmd = sys.executable
    else:
        cmd = _expand_str(cmd)
    resolved_args: list[str] = []
    for arg in spec.get("args") or []:
        s = _expand_str(str(arg))
        # 非绝对路径的 .py 脚本名相对于本目录解析（例如 "remotion_mcp.py"）
        if s.endswith(".py") and not Path(s).is_absolute():
            cand = (HERE / s).resolve()
            if cand.is_file():
                s = str(cand)
        resolved_args.append(s)
    env = None
    if spec.get("env"):
        env = {str(k): _expand_str(str(v)) for k, v in spec["env"].items()}
    return {"command": cmd, "args": resolved_args, "env": env}


def load_servers(cwd: str = "") -> dict:
    reg = json.loads((HERE / "servers.json").read_text(encoding="utf-8"))
    if cwd:
        f = Path(cwd) / ".mcp.json"
        if f.exists():
            try:
                extra = json.loads(f.read_text(encoding="utf-8")).get("mcpServers", {})
                reg.update(extra)
            except Exception:
                pass
    # 本机私有覆盖（gitignored）优先级最高：含 reelmimic/.mcp.json 回读合并后的场景
    local_f = HERE / "servers.local.json"
    if local_f.exists():
        reg.update(json.loads(local_f.read_text(encoding="utf-8")))
    return reg


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True, help="Server name in servers.json / .mcp.json")
    ap.add_argument("--tool", default="", help="Tool name to call")
    ap.add_argument("--args", default="{}", help="JSON object of tool arguments")
    ap.add_argument("--list-tools", action="store_true")
    ap.add_argument("--cwd", default="", help="Optional dir containing .mcp.json")
    opt = ap.parse_args()

    servers = load_servers(opt.cwd or str(Path.cwd()))
    if opt.server not in servers:
        print(json.dumps({"ok": False, "error": f"Unknown server {opt.server}; available: {sorted(servers)}"}, ensure_ascii=False))
        sys.exit(2)
    try:
        spec = _resolve_spec(servers[opt.server])
    except Exception as e:
        print(json.dumps({"ok": False, "server": opt.server, "error": str(e)}, ensure_ascii=False))
        sys.exit(2)
    env = None
    if spec.get("env"):
        env = dict(os.environ, **spec["env"])
    params = StdioServerParameters(command=spec["command"], args=spec.get("args", []), env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            if opt.list_tools:
                res = await s.list_tools()
                out = [{"name": t.name, "description": (t.description or "")[:300], "inputSchema": t.inputSchema} for t in res.tools]
                print(json.dumps({"ok": True, "server": opt.server, "tools": out}, ensure_ascii=False, indent=2))
                return
            kwargs = json.loads(opt.args or "{}")
            res = await s.call_tool(opt.tool, kwargs)
            data = {
                "ok": not bool(getattr(res, "isError", False)),
                "server": opt.server,
                "tool": opt.tool,
                "isError": bool(getattr(res, "isError", False)),
                "content": [c.model_dump(exclude_none=True) for c in (res.content or [])],
            }
            sc = getattr(res, "structuredContent", None)
            if sc is None and res.content:
                try:
                    sc = json.loads(getattr(res.content[0], "text", "") or "")
                except Exception:
                    sc = None
            if sc is not None:
                data["structuredContent"] = sc
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())

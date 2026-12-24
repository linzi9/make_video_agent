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
from datetime import timedelta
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


def _read_json_arg(raw: str, args_file: str = "") -> dict:
    if args_file:
        return json.loads(Path(args_file).read_text(encoding="utf-8-sig"))
    s = (raw or "{}").strip()
    if s and not s.startswith("{") and Path(s).is_file():
        return json.loads(Path(s).read_text(encoding="utf-8-sig"))
    return json.loads(s or "{}")


async def _run_batch(steps: list[dict], default_server: str = "", cwd: str = "") -> dict:
    """批量顺序执行工具：连续同 server 的步骤共用同一持久 MCP 会话（解决 Craft 文档状态跨进程丢失）。"""
    sys.path.insert(0, str(HERE)) if str(HERE) not in sys.path else None
    from session_client import extract_payload, prepare_spec

    norm: list[tuple[str, str, dict]] = []
    for st in steps:
        sv = st.get("server") or default_server
        tool = st.get("tool") or ""
        a = st.get("args") or {}
        if isinstance(a, str):
            a = _read_json_arg(a)
        if not sv or not tool:
            raise ValueError(f"批量步骤缺少 server 或 tool：{st}")
        norm.append((sv, tool, a))

    servers = load_servers(cwd)
    results: list[dict] = []
    i = 0
    while i < len(norm):
        sv = norm[i][0]
        j = i
        while j < len(norm) and norm[j][0] == sv:
            j += 1
        if sv not in servers:
            for _ in range(i, j):
                results.append({"ok": False, "server": sv, "error": f"未知服务器 {sv}"})
            i = j
            continue
        try:
            spec = prepare_spec(sv, _resolve_spec(servers[sv]))
            env = dict(os.environ, **(spec.get("env") or {}))
            params = StdioServerParameters(command=spec["command"], args=spec.get("args", []), env=env)
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w, read_timeout_seconds=timedelta(seconds=3600)) as s:
                    await s.initialize()
                    for _, tool, a in norm[i:j]:
                        res = await s.call_tool(tool, a)
                        ok, payload, _ = extract_payload(res)
                        results.append({"ok": ok, "server": sv, "tool": tool, "result": payload})
        except Exception as e:
            for _ in range(i, j):
                results.append({"ok": False, "server": sv, "error": f"{type(e).__name__}: {e}"})
        i = j
    return {"ok": all(bool(r.get("ok")) for r in results), "count": len(results), "results": results}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="", help="Server name in servers.json / .mcp.json（--batch 时可作步骤默认服务器）")
    ap.add_argument("--tool", default="", help="Tool name to call")
    ap.add_argument("--args", default="{}", help="JSON object of tool arguments，或 JSON 文件路径")
    ap.add_argument("--args-file", default="", help="从 UTF-8 JSON 文件读取参数（Windows 复杂参数推荐）")
    ap.add_argument("--batch", default="", help="批量步骤 JSON 文件路径或内联 JSON（数组，或 {server, steps|calls}）；同服务器连续步骤在同一 MCP 会话执行")
    ap.add_argument("--list-tools", action="store_true")
    ap.add_argument("--cwd", default="", help="Optional dir containing .mcp.json")
    opt = ap.parse_args()

    if opt.batch:
        s = opt.batch.strip()
        obj = json.loads(Path(s).read_text(encoding="utf-8-sig")) if (s.startswith(("[", "{")) is False and Path(s).is_file()) else json.loads(s)
        if isinstance(obj, dict):
            default_sv = obj.get("server") or opt.server
            steps = obj.get("steps") or obj.get("calls") or []
        else:
            default_sv = opt.server
            steps = obj
        out = await _run_batch(steps, default_sv, opt.cwd)
        print(json.dumps(out, ensure_ascii=False, default=str))
        sys.exit(0 if out["ok"] else 1)

    if not opt.server:
        print(json.dumps({"ok": False, "error": "单工具调用需指定 --server，或使用 --batch"}, ensure_ascii=False))
        sys.exit(2)
    servers = load_servers(opt.cwd or str(Path.cwd()))
    if opt.server not in servers:
        print(json.dumps({"ok": False, "error": f"Unknown server {opt.server}; available: {sorted(servers)}"}, ensure_ascii=False))
        sys.exit(2)
    try:
        sys.path.insert(0, str(HERE)) if str(HERE) not in sys.path else None
        from session_client import prepare_spec
        spec = prepare_spec(opt.server, _resolve_spec(servers[opt.server]))
    except Exception as e:
        print(json.dumps({"ok": False, "server": opt.server, "error": str(e)}, ensure_ascii=False))
        sys.exit(2)
    env = None
    if spec.get("env"):
        env = dict(os.environ, **spec["env"])
    params = StdioServerParameters(command=spec["command"], args=spec.get("args", []), env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, read_timeout_seconds=timedelta(seconds=3600)) as s:
            await s.initialize()
            if opt.list_tools:
                res = await s.list_tools()
                out = [{"name": t.name, "description": (t.description or "")[:300], "inputSchema": t.inputSchema} for t in res.tools]
                print(json.dumps({"ok": True, "server": opt.server, "tools": out}, ensure_ascii=False, indent=2))
                return
            kwargs = _read_json_arg(opt.args, opt.args_file)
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

"""通用 STDIO MCP 单次调用桥（需用装了 mcp 库的 Python 运行，例如 ai-copywriter-agent 的 venv）。

用法：
python mcp_call.py --command <exe> --args-json '["arg1"]' --tool <tool> --arguments-json '{"a":1}' [--env-json '{"K":"V"}'] [--timeout 300]
stdout 只输出纯 JSON：{"isError": bool, "data": ...}
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--command", required=True)
    ap.add_argument("--args-json", default="[]")
    ap.add_argument("--tool", required=True)
    ap.add_argument("--arguments-json", default="{}")
    ap.add_argument("--env-json", default="{}")
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    args = json.loads(a.args_json)
    call_args = json.loads(a.arguments_json)
    extra_env = json.loads(a.env_json)
    env = dict(os.environ)
    env.update(extra_env)
    env.setdefault("PYTHONUTF8", "1")

    params = StdioServerParameters(command=a.command, args=args, env=env, cwd=None)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=a.timeout)) as session:
            await asyncio.wait_for(session.initialize(), timeout=min(120, a.timeout))
            res = await asyncio.wait_for(session.call_tool(a.tool, call_args), timeout=a.timeout)
            data = None
            sc = getattr(res, "structuredContent", None)
            if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
                data = sc["result"]
            elif sc is not None:
                data = sc
            else:
                texts = [c.text for c in (res.content or []) if getattr(c, "type", "") == "text"]
                joined = "\n".join(texts)
                try:
                    data = json.loads(joined)
                except Exception:
                    data = {"text": joined}
            out = {"isError": bool(getattr(res, "isError", False)), "data": data}
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(main())
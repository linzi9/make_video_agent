#!/usr/bin/env python3
"""持久 MCP stdio 会话与批量调用工具。

解决两个实测问题：
1. Craft（PhotoCraft / VectorCraft / EffectCraft）是状态型服务：doc_open → command_batch → doc_export
   必须在同一个 MCP 进程会话里完成。每次新起 call_mcp.py 会丢失文档，因此提供 run_in_session()
   让一段工作流在同一 stdio 会话内顺序执行，并保证 enter/exit 在同一个 asyncio task 内（兼容 anyio cancel scope）。
2. PhotoCraft MCP 默认拒绝文件读写与 GUI 外访问：启动参数必须带 --headless 及
   --automation-read-root / --automation-write-root；本模块自动补齐（若调用方未显式指定）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

HERE = Path(__file__).resolve().parent
ZONGKONG_ROOT = HERE.parent


def load_call_mcp():
    """按文件路径加载同目录 call_mcp.py（复用 load_servers / _resolve_spec），兼容脚本与包两种导入方式。"""
    name = "zk_mcp_call_mcp"
    cached = __import__("sys").modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, str(HERE / "call_mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    __import__("sys").modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def prepare_spec(server: str, spec: dict, default_root: str | Path | None = None) -> dict:
    """在 _resolve_spec 结果基础上补齐服务端运行所需参数（不改动原 dict）。"""
    out = {"command": spec["command"], "args": list(spec.get("args") or []), "env": dict(spec.get("env") or {})}
    args = out["args"]
    root = Path(default_root or os.environ.get("ZONGKONG_ROOT") or ZONGKONG_ROOT).resolve()
    if server == "photocraft":
        # 官方 photocraft-cli mcp 支持 --headless / --automation-read-root / --automation-write-root
        # 若是外部 Node/Python 包装桥（非 photocraft-cli）则不追加专有参数
        cmd_l = str(out["command"]).lower()
        is_native_cli = "photocraft" in cmd_l and out["command"].lower().endswith((".exe", ".cmd", ""))
        if is_native_cli or any("photocraft-cli" in str(a).lower() for a in args):
            if "--headless" not in args:
                args.append("--headless")
            if "--automation-read-root" not in args:
                args += ["--automation-read-root", str(root)]
            if "--automation-write-root" not in args:
                args += ["--automation-write-root", str(root)]
    return out


def extract_payload(res: Any) -> tuple[bool, Any, str]:
    """从 MCP CallToolResult 提取业务载荷。

    FastMCP 返回 dict 时，text 内容里通常是完整 JSON，而 structuredContent 可能被包成 {"result": ...}；
    因此优先解析 text JSON，再回退 structuredContent。返回值：(是否成功, 业务数据, 文本摘要)。
    """
    texts = [getattr(c, "text", "") for c in (res.content or []) if getattr(c, "text", None)]
    payload: Any = None
    for t in texts:
        s = (t or "").strip()
        if not s:
            continue
        try:
            payload = json.loads(s)
            break
        except Exception:
            continue
    if payload is None:
        sc = getattr(res, "structuredContent", None)
        if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
            payload = sc["result"]
        else:
            payload = sc
    ok = not bool(getattr(res, "isError", False))
    if ok and isinstance(payload, dict) and payload.get("ok") is False:
        ok = False
    summary = (texts[0] if texts else json.dumps(payload, ensure_ascii=False, default=str))
    return ok, payload, summary[:800]


def posix(p: str | Path) -> str:
    """MCP 路径参数统一转为正斜杠绝对路径（PhotoCraft 等拒绝反斜杠）。"""
    return Path(p).expanduser().resolve().as_posix()


class CallRecorder:
    """记录 MCP 工具调用统计（用于报告与审查，不逐条刷屏）。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._frame_counts: dict[tuple[str, str], int] = {}

    def record(self, server: str, tool: str, ok: bool, elapsed: float, summary: str = "", args: dict | None = None) -> None:
        # render_frame 逐帧调用只累计汇总，避免报告膨胀成上千条
        if tool == "render_frame":
            key = (server, tool)
            self._frame_counts[key] = self._frame_counts.get(key, 0) + 1
            if self._frame_counts[key] == 1:
                self.calls.append({"server": server, "tool": tool, "ok": ok, "elapsed_sec": round(elapsed, 3),
                                   "note": "frame sequence; see frame_count", "frame_count": 1})
            else:
                for row in self.calls:
                    if row["server"] == server and row["tool"] == tool:
                        row["frame_count"] = self._frame_counts[key]
                        row["ok"] = row["ok"] and ok
                        break
            return
        row = {"server": server, "tool": tool, "ok": bool(ok), "elapsed_sec": round(elapsed, 3)}
        if args:
            slim = {k: v for k, v in args.items() if k in ("path", "output_path", "composition_id", "id", "command", "format", "project_dir")}
            if slim:
                row["args"] = slim
        if not ok:
            row["summary"] = summary[:300]
        self.calls.append(row)

    def summary_by_server(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for row in self.calls:
            s = out.setdefault(row["server"], {"calls": 0, "failed": 0})
            s["calls"] += 1
            if not row["ok"]:
                s["failed"] += 1
        return out


async def run_in_session(
    server: str,
    workflow: Callable[[Any, CallRecorder], Awaitable[Any]],
    *,
    servers: dict | None = None,
    default_root: str | Path | None = None,
    extra_env: dict | None = None,
    read_timeout: float = 3600.0,
    recorder: CallRecorder | None = None,
) -> tuple[Any, CallRecorder]:
    """在一个持久 MCP stdio 会话内执行 async workflow(session, recorder)。

    workflow 内部请用 `await call_mcp_tool(session, server, tool, args, recorder=recorder)` 调用工具，
    这样每次调用都会计入 recorder。
    """
    from datetime import timedelta
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    cm = load_call_mcp()
    raw_servers = servers or cm.load_servers()
    if server not in raw_servers:
        raise ValueError(f"未知 MCP 服务器：{server}（已配置：{list(raw_servers.keys())}）")
    spec = prepare_spec(server, cm._resolve_spec(raw_servers[server]), default_root=default_root)
    env = {**os.environ, **(spec.get("env") or {}), **(extra_env or {})}
    params = StdioServerParameters(command=spec["command"], args=spec["args"], env=env)
    rec = recorder or CallRecorder()
    async with stdio_client(params) as (read_s, write_s):
        async with ClientSession(read_s, write_s, read_timeout_seconds=timedelta(seconds=read_timeout)) as session:
            await session.initialize()
            result = await workflow(session, rec)
    return result, rec


async def call_mcp_tool(session: Any, server: str, tool: str, args: dict | None, *, recorder: CallRecorder | None = None, timeout: float | None = None) -> tuple[bool, Any]:
    """调用一个 MCP 工具并规范化返回；超时/异常记为失败并抛出前记录。"""
    args = args or {}
    t0 = time.time()
    try:
        coro = session.call_tool(tool, args)
        if timeout:
            import anyio
            # 用 anyio 原生作用域超时，避免 asyncio.wait_for 跨 cancel scope 取消导致 TaskGroup 异常
            with anyio.fail_after(timeout):
                res = await coro
        else:
            res = await coro
        ok, payload, summary = extract_payload(res)
    except Exception as e:
        if recorder is not None:
            recorder.record(server, tool, False, time.time() - t0, f"{type(e).__name__}: {e}", args)
        raise
    if recorder is not None:
        recorder.record(server, tool, ok, time.time() - t0, summary, args)
    return ok, payload

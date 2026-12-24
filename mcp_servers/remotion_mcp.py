#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local Remotion MCP server (wraps remotion-project CLI without external network)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("remotion-local")

_REPO_PARENT = Path(__file__).resolve().parents[2]
_sibling_remotion = _REPO_PARENT / "remotion-project"
BASE = Path(os.environ.get("REMOTION_BASE") or (str(_sibling_remotion) if _sibling_remotion.is_dir() else "remotion-project"))
FFPROBE = os.environ.get("FFPROBE") or shutil.which("ffprobe") or "ffprobe"


def _cli_cmd(extra):
    env = dict(os.environ, REMOTION_TELEMETRY_DISABLED="1", NODE_NO_WARNINGS="1")
    if sys.platform == "win32":
        cli = BASE / "node_modules" / ".bin" / "remotion.cmd"
        return (["cmd.exe", "/c", str(cli)] + extra, str(BASE), env)
    cli = BASE / "node_modules" / ".bin" / "remotion"
    return ([str(cli)] + extra, str(BASE), env)


def _run(extra, timeout=600):
    cmd, cwd, env = _cli_cmd(extra)
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    return {"returncode": p.returncode, "ok": p.returncode == 0, "stdout": (p.stdout or "")[-12000:], "stderr": (p.stderr or "")[-6000:]}


@mcp.tool()
def remotion_info() -> dict:
    """Return local Remotion installation status and entry file path."""
    cli = BASE / "node_modules" / ".bin" / "remotion.cmd"
    r = _run(["versions"], timeout=120)
    return {"project_dir": str(BASE), "cli_exists": cli.exists(), "entry_point": str(BASE / "src" / "index.ts"), "versions": r["stdout"], "raw": r["stderr"][-500:] if not r["ok"] else ""}


def _props_arg(props: dict | None) -> tuple[list[str], str]:
    """Windows cmd.exe 对内联 JSON 引号转义极易失败，Remotion 官方支持传 JSON 文件路径（--props=<path>）。"""
    if not props:
        return [], ""
    fd, tmp = tempfile.mkstemp(suffix=".json", prefix="rm_props_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(props, f, ensure_ascii=False)
    return [f"--props={Path(tmp).as_posix()}"], tmp


def _cleanup(tmp_name: str) -> None:
    if tmp_name:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


@mcp.tool()
def remotion_compositions(entry_point: str = "", props: dict | None = None, project_dir: str = "", public_dir: str = "") -> dict:
    """List available Remotion composition IDs from an entry file (default: remotion-project/src/index.ts)."""
    ep = entry_point or str(BASE / "src" / "index.ts")
    pargs, tmp_name = _props_arg(props)
    args = ["compositions", ep, *pargs]
    if public_dir:
        args.append(f"--public-dir={Path(public_dir).resolve().as_posix()}")
    cwd = project_dir or str(BASE)
    try:
        r = _run(args, timeout=300)
    finally:
        _cleanup(tmp_name)
    r["cwd"] = cwd
    return r


@mcp.tool()
def remotion_still(composition_id: str, output_path: str, entry_point: str = "", frame: int = 0, props: dict | None = None, scale: float = 1.0, public_dir: str = "") -> dict:
    """Render a single PNG still frame from a Remotion composition (for style/keyframe verification)."""
    ep = entry_point or str(BASE / "src" / "index.ts")
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    pargs, tmp_name = _props_arg(props)
    args = ["still", ep, composition_id, output_path, "--frame", str(frame), "--image-format", "png"]
    if public_dir:
        args.append(f"--public-dir={Path(public_dir).resolve().as_posix()}")
    args += pargs
    if scale and scale != 1.0:
        args += ["--scale", str(scale)]
    try:
        r = _run(args, timeout=900)
    finally:
        _cleanup(tmp_name)
    p = Path(output_path)
    r["output_exists"] = p.exists() and p.stat().st_size > 0
    r["size_bytes"] = p.stat().st_size if p.exists() else 0
    r["output"] = output_path
    return r


@mcp.tool()
def remotion_render(composition_id: str, output_path: str, entry_point: str = "", props: dict | None = None, codec: str = "h264", crf: int = 18, concurrency: int = 4, frames: str = "", public_dir: str = "") -> dict:
    """Render a Remotion composition (or frame range like '0-89') to MP4 and verify with ffprobe. public_dir isolates assets to avoid copying the whole default public folder."""
    ep = entry_point or str(BASE / "src" / "index.ts")
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    pargs, tmp_name = _props_arg(props)
    args = ["render", ep, composition_id, output_path, "--codec", codec, "--crf", str(crf), "--concurrency", str(concurrency)]
    if frames:
        args += ["--frames", frames]
    if public_dir:
        args.append(f"--public-dir={Path(public_dir).resolve().as_posix()}")
    args += pargs
    try:
        r = _run(args, timeout=2400)
    finally:
        _cleanup(tmp_name)
    p = Path(output_path)
    r["output_exists"] = p.exists() and p.stat().st_size > 0
    r["size_bytes"] = p.stat().st_size if p.exists() else 0
    if r["output_exists"] and os.path.exists(FFPROBE):
        pr = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration:stream=width,height,r_frame_rate,codec_name", "-of", "json", str(p)], capture_output=True, stdin=subprocess.DEVNULL, text=True)
        r["ffprobe"] = pr.stdout
    return r


if __name__ == "__main__":
    mcp.run(transport="stdio")

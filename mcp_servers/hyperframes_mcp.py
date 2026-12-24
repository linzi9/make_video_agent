#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local HyperFrames MCP server (wraps locally installed 0.8.80 / 0.10.65, never downloads via npx)."""
import os
import shutil
import subprocess
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("hyperframes-local")

_REPO_PARENT = Path(__file__).resolve().parents[2]


def _find_hf_js(version: str) -> str:
    """按环境变量 > 同级 runtime 目录探测 > PATH 中已安装的 hyperframes 顺序查找，绝不联网下载。"""
    ver = str(version)
    env_keys = ["HYPERFRAMES_MJS"]
    if ver == "0.8.80":
        env_keys.insert(0, "HYPERFRAMES_088_BIN")
    elif ver.startswith("0.10"):
        env_keys.insert(0, "HYPERFRAMES_010_BIN")
    for k in env_keys:
        val = os.environ.get(k, "").strip()
        if val:
            return val
    sub = "hyperframes-runtime-088" if ver == "0.8.80" else "hyperframes-runtime"
    candidates = [
        _REPO_PARENT / sub / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
        Path(__file__).resolve().parents[1] / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    on_path = shutil.which("hyperframes")
    if on_path:
        return on_path
    raise FileNotFoundError(
        f"未找到本地 HyperFrames {ver}：请设置环境变量 HYPERFRAMES_088_BIN / HYPERFRAMES_010_BIN 指向 hyperframes.mjs，"
        "或将 hyperframes 安装到 PATH。"
    )


FFPROBE = os.environ.get("FFPROBE") or shutil.which("ffprobe") or "ffprobe"


def _default_chrome() -> str:
    for env_k in ("PRODUCER_HEADLESS_SHELL_PATH", "CHROME_PATH"):
        v = os.environ.get(env_k, "").strip()
        if v:
            return v
    pf = os.environ.get("ProgramFiles", "C:/Program Files")
    cands = [
        f"{pf}/Google/Chrome/Application/chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
    ]
    for c in cands:
        if os.path.exists(c):
            return c
    return ""


def _run(project_dir: str, args: list[str], timeout: int = 900, version: str = "0.8.80") -> dict:
    try:
        js = _find_hf_js(str(version))
    except FileNotFoundError as e:
        return {"returncode": 2, "ok": False, "stdout": "", "stderr": str(e)}
    chrome = _default_chrome()
    env = dict(os.environ, HYPERFRAMES_NO_TELEMETRY="1", DO_NOT_TRACK="1", PRODUCER_EXPERIMENTAL_FAST_CAPTURE="false", PRODUCER_PAGE_NAVIGATION_TIMEOUT_MS="60000")
    if chrome:
        env["PRODUCER_HEADLESS_SHELL_PATH"] = chrome
    # pass path list arg directly: snapshot expects --at=a,b (or --at a,b), keep '=' style like official help
    full = (["node", js] if js.endswith((".mjs", ".js")) else [js]) + list(args)
    p = subprocess.run(full, cwd=project_dir or None, env=env, capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    return {"returncode": p.returncode, "ok": p.returncode == 0, "stdout": (p.stdout or "")[-14000:], "stderr": (p.stderr or "")[-7000:]}


@mcp.tool()
def hf_doctor(version: str = "0.8.80") -> dict:
    """Check HyperFrames runtime dependencies (Node, FFmpeg, Chrome). version: '0.8.80' or '0.10.65'."""
    return _run("", ["doctor"], timeout=120, version=version)


@mcp.tool()
def hf_lint(project_dir: str, version: str = "0.8.80") -> dict:
    """Validate a HyperFrames project directory for common authoring mistakes."""
    return _run(project_dir, ["lint", "."], timeout=180, version=version)


@mcp.tool()
def hf_check(project_dir: str, version: str = "0.8.80") -> dict:
    """Run lint + runtime validation + layout inspection gate on a HyperFrames project."""
    return _run(project_dir, ["check", "."], timeout=300, version=version)


@mcp.tool()
def hf_compositions(project_dir: str, version: str = "0.8.80") -> dict:
    """List compositions in a HyperFrames project."""
    return _run(project_dir, ["compositions", "."], timeout=180, version=version)


@mcp.tool()
def hf_snapshot(project_dir: str, at: str = "0,2,5", output_dir: str = "", version: str = "0.8.80") -> dict:
    """Capture full-resolution PNG snapshots at comma-separated timestamps (seconds)."""
    out = output_dir or str(Path(project_dir) / "out" / "check" / "mcp_snap")
    Path(out).mkdir(parents=True, exist_ok=True)
    r = _run(project_dir, ["snapshot", ".", f"--at={at}", "--no-end", f"--output={out}", "--describe=false", "--timeout=30000"], timeout=600, version=version)
    pngs = sorted(str(p) for p in Path(out).glob("*.png"))
    r["images"] = pngs
    r["image_count"] = len(pngs)
    return r


@mcp.tool()
def hf_render(project_dir: str, output_path: str, fps: int = 30, quality: str = "delivery", workers: int = 0, version: str = "0.8.80") -> dict:
    """Render a HyperFrames project to MP4 locally (offline) and verify with ffprobe."""
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    args = ["render", ".", f"--output={output_path}", f"--fps={int(fps)}", f"--quality={quality}", "--experimental-fast-capture=false"]
    if workers and int(workers) > 0:
        args.append(f"--workers={int(workers)}")
    r = _run(project_dir, args, timeout=3600, version=version)
    p = Path(output_path)
    r["output_exists"] = p.exists() and p.stat().st_size > 0
    r["size_bytes"] = p.stat().st_size if p.exists() else 0
    if r["output_exists"] and (shutil.which(FFPROBE) or os.path.exists(FFPROBE)):
        pr = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration:stream=width,height,r_frame_rate,codec_name", "-of", "json", str(p)], capture_output=True, stdin=subprocess.DEVNULL, text=True)
        r["ffprobe"] = pr.stdout
    return r


if __name__ == "__main__":
    mcp.run(transport="stdio")

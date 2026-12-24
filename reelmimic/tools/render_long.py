#!/usr/bin/env python3
"""不限时长渲染监督器：把长耗时 hyperframes/ffmpeg 渲染放到独立进程组执行，前台分段等待。

解决痛点：Agent 的 Bash 工具单次 timeout 上限常为 600s（10 分钟），裸跑长渲染到 9 分多钟就被杀、
留下半截 _part1.mp4；而盲目后台跑又会在回合结束时被清理。本脚本：
1. 渲染子进程以独立会话/进程组运行（setsid / DETACHED_PROCESS），不随单次 Bash 调用超时一起被杀；
2. 渲染子进程执行原命令时 **不设置任何超时**（timeout=None，渲 1～2 小时以上均可）；
3. 父进程（Agent 在 Bash 里运行的命令）每次最多前台等待 --wait 秒（默认 480s，小于 Bash 10 分钟上限）；
   若超时仍未渲完，返回退出码 75，提示 Agent 立即再次执行同一命令继续等待，直到拿到真实退出码。

用法（在 assemble 提示词里原样给出）：
  python render_long.py --project <项目目录> --wait 480 -- node <HF_BIN> render . --output ../out/video.mp4 ...
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if os.name != "nt":
            os.kill(pid, 0)
            return True
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return False


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json_atomic(p: Path, obj: dict) -> None:
    tmp = p.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _tail(path: Path, lines: int = 15) -> str:
    try:
        if not path.is_file():
            return ""
        txt = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(txt[-lines:])
    except Exception:
        return ""


def run_child(project: Path, cmd: list[str]) -> int:
    sdir = project / "out" / ".render_long"
    sdir.mkdir(parents=True, exist_ok=True)
    log_path = sdir / "render.log"
    code_path = sdir / "exitcode.txt"
    if code_path.exists():
        try:
            code_path.unlink()
        except Exception:
            pass
    cwd = project / "build"
    cwd.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    rc = 1
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(f"[render_long] start at {time.strftime('%Y-%m-%d %H:%M:%S')} cmd={cmd}\n")
            f.flush()
            # 关键：渲染子进程不设置任何 timeout（不限渲染时长）
            proc = subprocess.Popen(cmd, cwd=str(cwd), stdout=f, stderr=subprocess.STDOUT)
            rc = proc.wait()
            f.write(f"\n[render_long] child exited rc={rc} elapsed={time.time() - t0:.1f}s\n")
    except Exception as e:
        with open(log_path, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"\n[render_long] exception: {e}\n")
        rc = 1
    code_path.write_text(str(int(rc)), encoding="utf-8")
    return int(rc)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw:
        i = raw.index("--")
        before, cmd = raw[:i], raw[i + 1:]
    else:
        before, cmd = raw, []
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--wait", type=float, default=480.0)
    ap.add_argument("--child", action="store_true")
    args = ap.parse_args(before)
    project = Path(args.project).resolve()
    sdir = project / "out" / ".render_long"
    sdir.mkdir(parents=True, exist_ok=True)
    state_path = sdir / "state.json"
    code_path = sdir / "exitcode.txt"
    log_path = sdir / "render.log"

    if args.child:
        return run_child(project, cmd)

    if not cmd:
        print("[render_long] 缺少 -- <渲染命令>", flush=True)
        return 2

    # 若已有渲染子进程仍在运行则接入等待；否则视为新一轮渲染（含修错后重渲），直接启动新进程。
    # 正常渲染结束时的退出码由下方轮询循环即时返回，不会误触发重渲。
    st = _read_json(state_path)
    child_pid = int(st.get("child_pid") or 0)
    if child_pid and _pid_alive(child_pid):
        print(f"[render_long] 已有渲染进程在独立进程组运行中 PID={child_pid}，接入等待（本次最多 {args.wait:.0f}s）", flush=True)
    else:
        # 启动全新独立进程组的渲染（不受单次 Bash 工具 timeout 杀进程树影响）
        child_cmd = [sys.executable, str(Path(__file__).resolve()), "--project", str(project), "--child", "--"] + cmd
        popen_kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
        if os.name == "nt":
            popen_kw["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        else:
            popen_kw["start_new_session"] = True
        if code_path.exists():
            try:
                code_path.unlink()
            except Exception:
                pass
        p = subprocess.Popen(child_cmd, **popen_kw)
        _write_json_atomic(state_path, {"child_pid": p.pid, "started_at": time.time(), "cmd": cmd})
        print(f"[render_long] 已启动独立渲染监督进程 PID={p.pid}，渲染本身不设任何时长限制", flush=True)

    deadline = time.time() + max(10.0, float(args.wait))
    while time.time() < deadline:
        if code_path.is_file():
            time.sleep(1.0)
            try:
                rc = int(code_path.read_text(encoding="utf-8").strip())
            except Exception:
                time.sleep(1.0)
                continue
            mp4 = project / "out" / "video.mp4"
            print(f"[render_long] 渲染结束，真实退出码={rc}，日志尾部：\n{_tail(log_path)}", flush=True)
            print(f"[render_long] out/video.mp4 exists={mp4.is_file()} size={mp4.stat().st_size if mp4.is_file() else 0}", flush=True)
            return rc if mp4.is_file() and mp4.stat().st_size > 0 else (rc or 1)
        time.sleep(3.0)

    st_now = _read_json(state_path)
    started = float(st_now.get("started_at") or time.time())
    elapsed = time.time() - started
    print(
        f"[render_long] STILL_RUNNING：渲染仍在后台独立进程组正常进行（已持续 {elapsed:.0f}s，PID={st_now.get('child_pid')}），未被中断。\n"
        f"日志最新几行：\n{_tail(log_path, 6)}\n"
        f"请立即再次运行完全相同的 render_long.py 命令继续前台等待（返回码 75 仅代表本次等待满 {args.wait:.0f}s，不代表渲染失败）。",
        flush=True,
    )
    return 75


if __name__ == "__main__":
    raise SystemExit(main())

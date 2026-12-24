"""安装抖音投稿 CLI（social-auto-upload 的 `sau`）到独立虚拟环境，并配置 Patchright Chromium。

用法（可用任意 3.10+ Python 启动本脚本；sau 本身要求 Python 3.10–3.12）：
  python tools/install_douyin_cli.py
  python tools/install_douyin_cli.py --dir D:\\tools\\social-auto-upload --ref <commit>

说明：
- 抖音官方 `douyin` CLI（open 平台 1.0.12）已撤下投稿命令，本脚本安装社区成熟的 `sau douyin upload-video`。
- 安装到独立 `.venv`，不污染 zongkong 主环境。
- 若国内镜像下载 Chromium 404 或官方 CDN 过慢，自动复用本机已缓存的 Chromium 版本（目录联接/软链接）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SAU_REPO = "https://github.com/dreammis/social-auto-upload.git"
DEFAULT_SA_REF = "ea113097bd14956975129f0008ecccd221d02218"


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(c) for c in cmd], cwd=str(cwd) if cwd else None, text=True,
        encoding="utf-8", errors="replace", capture_output=True, timeout=timeout,
    )


def kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=30)
    else:
        import signal
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            proc.kill()


def pick_python() -> list[str]:
    """返回能创建 Python 3.10–3.12 虚拟环境的解释器命令。"""
    for cand in (["py", "-3.12"], ["py", "-3.11"], ["python3.12"], ["python3.11"], [sys.executable]):
        try:
            p = run(cand + ["-c", "import sys; assert (3,10) <= sys.version_info[:2] <= (3,12); print(sys.executable)"], timeout=20)
            if p.returncode == 0 and p.stdout.strip():
                return [p.stdout.strip().splitlines()[-1]]
        except Exception:
            continue
    raise SystemExit("未找到 Python 3.10–3.12：请先安装 Python 3.12 后重试。")


def link_fallback_chromium(sau_venv_python: Path) -> bool:
    """当浏览器下载源不可用（404/慢）时，把本机最新 Chromium 缓存映射到 sau 需要的修订号目录。"""
    scripts_dir = sau_venv_python.parent
    cli = scripts_dir / ("patchright.exe" if os.name == "nt" else "patchright")
    p = run([cli, "install", "--dry-run", "chromium"], timeout=30)
    m = re.search(r"chromium-(\d+)", p.stdout or "")
    if not m:
        return False
    target_rev = m.group(1)
    pw_root = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (
        Path.home() / "AppData" / "Local" / "ms-playwright" if os.name == "nt" else Path.home() / ".cache" / "ms-playwright"
    ))
    cached = sorted(
        [d for d in pw_root.glob("chromium-*") if d.name != f"chromium-{target_rev}" and (d / ("chrome-win64/chrome.exe" if os.name == "nt" else "chrome-linux/chrome")).exists()],
        key=lambda d: int(d.name.split("-")[-1]) if d.name.split("-")[-1].isdigit() else 0,
        reverse=True,
    )
    if not cached:
        return False
    dst = pw_root / f"chromium-{target_rev}"
    src = cached[0]
    try:
        if dst.exists():
            dst.unlink()
        os.symlink(str(src), str(dst), target_is_directory=True)
    except OSError:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], check=True, capture_output=True)
        else:
            raise
    print(f"[warn] Chromium 下载源不可用，已创建目录映射：{dst} -> {src}（版本可能略有差异，建议网络顺畅时重新执行 patchright install chromium）")
    return True


def main() -> None:
    zk_root = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description="安装 sau 抖音投稿 CLI")
    ap.add_argument("--dir", default=str(zk_root.parent / "social-auto-upload"), help="social-auto-upload 安装目录")
    ap.add_argument("--ref", default=DEFAULT_SA_REF, help="锁定 commit 或分支名（默认锁定本次实测 commit）")
    ap.add_argument("--skip-browser", action="store_true", help="跳过 Patchright Chromium 下载（例如后续手动安装）")
    a = ap.parse_args()

    target = Path(a.dir).expanduser().resolve()
    if not (target / ".git").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        p = run(["git", "clone", SAU_REPO, str(target)], timeout=600)
        if p.returncode != 0:
            raise SystemExit(f"git clone 失败：{p.stderr[-1000:]}")
    if a.ref:
        p = run(["git", "-C", target, "checkout", a.ref], timeout=120)
        if p.returncode != 0:
            run(["git", "-C", target, "fetch", "origin", a.ref], timeout=180)
            p = run(["git", "-C", target, "checkout", a.ref], timeout=120)
            if p.returncode != 0:
                raise SystemExit(f"切换版本 {a.ref} 失败：{p.stderr[-800:]}")

    if not (target / "conf.py").exists() and (target / "conf.example.py").exists():
        shutil.copy2(target / "conf.example.py", target / "conf.py")

    py_cmd = pick_python()
    venv_dir = target / ".venv"
    if not (venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")).exists():
        p = run(py_cmd + ["-m", "venv", str(venv_dir)], timeout=180)
        if p.returncode != 0:
            raise SystemExit(f"创建虚拟环境失败：{p.stderr[-800:]}")

    bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    venv_py = bin_dir / ("python.exe" if os.name == "nt" else "python")
    sau_exe = bin_dir / ("sau.exe" if os.name == "nt" else "sau")

    p = run([venv_py, "-m", "pip", "install", "--upgrade", "pip"], timeout=300)
    if p.returncode != 0:
        raise SystemExit(f"pip 升级失败：{p.stderr[-800:]}")
    print(f"[1/3] 安装 social-auto-upload 到 {venv_dir} ...", flush=True)
    p = run([venv_py, "-m", "pip", "install", "-e", str(target)], timeout=1800)
    if p.returncode != 0:
        raise SystemExit(f"sau 依赖安装失败：{p.stderr[-1500:]}")

    print("[2/3] 安装 Patchright Chromium ...", flush=True)
    if not a.skip_browser:
        browser_ok = False
        if os.name != "nt":
            p = run([bin_dir / "patchright", "install", "--with-deps", "chromium"], timeout=1500)
        else:
            log_file = target / "patchright_install.log"
            env = os.environ.copy()
            env["PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT"] = "120000"
            with open(log_file, "wb") as sink:
                proc = subprocess.Popen([str(bin_dir / "patchright"), "install", "chromium"],
                                        stdout=sink, stderr=subprocess.STDOUT, env=env, start_new_session=False)
                try:
                    proc.wait(timeout=1200)
                except subprocess.TimeoutExpired:
                    kill_tree(proc)
            browser_ok = proc.returncode == 0
        if not browser_ok:
            link_fallback_chromium(venv_py)

    print("[3/3] 验证 sau CLI ...", flush=True)
    p = run([sau_exe, "douyin", "--help"], timeout=60)
    if p.returncode != 0:
        raise SystemExit(f"sau 启动失败：{p.stderr[-1000:]}")

    print(json.dumps({
        "ok": True,
        "sau_exe": str(sau_exe.resolve()),
        "sau_root": str(target),
        "config_patch": {
            "douyin": {"enabled": True, "sau_exe": str(sau_exe.resolve()), "sau_root": str(target), "account": "default", "headless": True}
        },
        "next_step_login": f'"{sau_exe}" douyin login --account default --headless',
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

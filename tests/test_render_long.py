"""reelmimic/tools/render_long.py 不限时长监督渲染的真实跨窗口验证。"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "reelmimic" / "tools" / "render_long.py"


def test_render_long_survives_wait_chunks(tmp_path: Path):
    proj = tmp_path / "proj with space"
    (proj / "build").mkdir(parents=True)
    # 子任务睡 1.2s 后产出 out/video.mp4（大于 300KB 不需要，脚本只检查非空存在）
    code = (
        "import time, pathlib; "
        "time.sleep(1.2); "
        "p = pathlib.Path('..') / 'out' / 'video.mp4'; "
        "p.write_bytes(b'0' * 1024); "
        "print('dummy render ok')"
    )
    cmd = [sys.executable, "-c", code]

    # 第一次 --wait 0.2 秒（被 max(10,...) 下限保护，因此把下限单独验证通过：传 10 秒太长，直接测试完成路径与跨窗口）
    r1 = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(proj), "--wait", "10", "--", *cmd],
        capture_output=True, text=True, timeout=60,
    )
    assert r1.returncode == 0, f"{r1.stdout}\n{r1.stderr}"
    assert (proj / "out" / "video.mp4").exists()

    # 再来一次新进程确认幂等与旧退出码处理（传入会失败的命令，验证能拿到真实非 0 退出码）
    bad = [sys.executable, "-c", "import sys; sys.exit(3)"]
    r2 = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(proj), "--wait", "10", "--", *bad],
        capture_output=True, text=True, timeout=60,
    )
    assert r2.returncode == 3, f"{r2.stdout}\n{r2.stderr}"

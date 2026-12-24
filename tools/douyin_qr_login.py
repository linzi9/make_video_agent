"""加固版抖音扫码登录脚本（由 zongkong 调用，使用 sau 的虚拟环境 Python 运行）。

为什么不用裸 `sau douyin login`：
1. 上游 `douyin_cookie_gen` 使用 `page.goto(url)` 默认 `load` 事件（30s），抖音页面外部同步脚本/统计资源挂起时极易超时；
   这里改用 `commit`（只等首字节，约 1.5s）再交由二维码 DOM 选择器轮询（与 sau 的 QR 选择器等待配合）。
2. 上游在流程结束/失败时会删除二维码 PNG，用户稍后打开图片容易扑空；
   这里通过 callback 把每版二维码原子复制到独立目录并打印 `ZONGKONG_QR_READY=<path>`，永不删除。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path


async def _run() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sau-root", required=True)
    ap.add_argument("--cookie-file", required=True)
    ap.add_argument("--qr-dir", required=True)
    ap.add_argument("--account", default="default")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--max-checks", type=int, default=60)
    ap.add_argument("--poll-interval", type=float, default=3.0)
    a = ap.parse_args()

    sys.path.insert(0, str(Path(a.sau_root).resolve()))
    os.chdir(a.sau_root)

    from patchright.async_api import async_playwright  # noqa: E402
    from uploader.douyin_uploader.main import (  # noqa: E402
        _save_douyin_qrcode,
        _wait_for_douyin_login,
        set_init_script,
    )

    qr_dir = Path(a.qr_dir).resolve()
    qr_dir.mkdir(parents=True, exist_ok=True)
    cookie_file = Path(a.cookie_file).resolve()
    cookie_file.parent.mkdir(parents=True, exist_ok=True)

    last_qr_path = ""

    def _on_qr(payload: dict) -> None:
        nonlocal last_qr_path
        src = payload.get("image_path") or ""
        if not src or not Path(src).is_file():
            return
        # 每次刷新写独立新文件名，避免用户图片查看器锁住旧文件导致 os.replace 失败
        dst = qr_dir / f"douyin_{a.account}_{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000}.png"
        tmp = dst.with_suffix(".tmp")
        tmp.write_bytes(Path(src).read_bytes())
        os.replace(tmp, dst)
        last_qr_path = str(dst)
        print(f"ZONGKONG_QR_READY={last_qr_path}", flush=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=a.headless, channel="chromium",
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        context = None
        try:
            context = await browser.new_context()
            context = await set_init_script(context)
            page = await context.new_page()
            page.set_default_navigation_timeout(60000)
            await page.goto("https://creator.douyin.com/", wait_until="commit", timeout=60000)
            qrcode_info = await _save_douyin_qrcode(page, str(cookie_file), qrcode_callback=_on_qr)
            result = await _wait_for_douyin_login(
                page, str(cookie_file), qrcode_info, qrcode_callback=_on_qr,
                poll_interval=a.poll_interval, max_checks=a.max_checks,
            )
            if result.get("success"):
                await asyncio.sleep(2)
                await context.storage_state(path=str(cookie_file))
                # 轻量确认 sessionid 已写入，不再二次重开浏览器避免误判
                data = json.loads(cookie_file.read_text(encoding="utf-8"))
                has_session = any(c.get("name") == "sessionid" and c.get("value") for c in data.get("cookies", []))
                result["success"] = bool(has_session)
                result["message"] = "抖音扫码登录成功" if has_session else "登录跳转完成但 cookie 缺少 sessionid"
            result["qr_image_path"] = last_qr_path
            print("ZONGKONG_LOGIN_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True)
            return 0 if result["success"] else 1
        except Exception as e:
            print("ZONGKONG_LOGIN_RESULT=" + json.dumps({"success": False, "message": str(e)[-500:], "qr_image_path": last_qr_path}, ensure_ascii=False), flush=True)
            return 1
        finally:
            if context is not None:
                await context.close()
            await browser.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run()))

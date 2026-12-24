"""竖屏信息图参数化模板渲染器（HTML/CSS + Playwright）。

输入 payload JSON：包含 style（色板）、slides（index/heading/stat/unit/points/narration）、width/height/fonts_dir。
输出：out_dir/slide_01.png ...（按 device_scale_factor=1.5 输出高分辨率大图，供 FFmpeg 无损慢推镜）。
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path


def file_url(p: Path) -> str:
    return p.resolve().as_uri()


def build_html(item: dict, idx: int, total: int, s: dict, payload: dict, font_css: str) -> str:
    W, H = payload["width"], payload["height"]
    tag = html.escape(payload.get("title_tag") or "精选资讯")
    import re as _re
    raw_footer = payload.get("footer_note") or "信息来源：公开资讯整理"
    # 把 Markdown 链接 [文字](URL) 转成纯文字，去掉裸链接字符，避免底部栏显示半截网址
    clean_footer = _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw_footer)
    clean_footer = clean_footer.split("http://")[0].split("https://")[0].strip(" ·—-")
    footer = html.escape(clean_footer[:38] or "信息来源：公开资讯整理")
    raw_heading = item.get("heading") or item["narration"][:12]
    heading = html.escape(raw_heading)
    stat = html.escape(str(item.get("stat") or ""))
    unit = html.escape(str(item.get("unit") or ""))
    points = [html.escape(str(p)) for p in (item.get("points") or [])][:3]
    compact = bool(payload.get("compact"))

    img_path_str = str(item.get("image_path") or "").strip()
    has_photo = bool(img_path_str and Path(img_path_str).exists())

    heading_size = (64 if len(raw_heading) <= 13 else 52) if has_photo else (74 if compact else 86)
    point_size = 40 if compact else 45
    stat_size = 196 if compact else 218

    # 卡片主体：有核心数字用「大数字卡 + 要点列表」，否则用「大要点卡列表」
    if stat:
        stat_block = f"""
        <div class="stat-card">
          <div class="stat-deco">DATA</div>
          <div class="stat-row"><span class="stat-num">{stat}</span><span class="stat-unit">{unit}</span></div>
          <div class="stat-bar"></div>
        </div>"""
        points_block = '<div class="mini-list">' + "".join(
            f'<div class="mini-item"><span class="mini-dot"></span><span class="mini-txt">{p}</span></div>'
            for p in points
        ) + "</div>"
    else:
        stat_block = ""
        n_pts = len(points)
        big_cls = "big-list single" if n_pts <= 1 else ("big-list two" if n_pts == 2 else "big-list")
        points_block = f'<div class="{big_cls}">' + "".join(
            f'<div class="big-item"><div class="big-idx">{i:02d}</div><div class="big-txt">{p}</div></div>'
            for i, p in enumerate(points, 1)
        ) + "</div>"

    if has_photo:
        img_url = file_url(Path(img_path_str))
        credit_badge = html.escape(item.get("image_credit") or "素材图")[:22]
        stat_badge = ""
        if stat:
            stat_badge = f'<div class="photo-stat"><span class="ps-num">{stat}</span><span class="ps-unit">{unit}</span></div>'
        pp_items = "".join(
            f'<div class="pp-item"><span class="pp-idx">{i:02d}</span><span class="pp-txt">{p}</span></div>'
            for i, p in enumerate(points, 1)
        ) or f'<div class="pp-item"><span class="pp-txt">{html.escape(item["narration"][:24])}</span></div>'
        photo_css = f"""
.head-wrap {{ top: 146px; }}
h1 {{ white-space: nowrap; }}
.head-kicker {{ font-size: 25px; margin-bottom: 8px; }}
.head-line {{ margin-top: 14px; height: 10px; width: 100px; }}
.photo-box {{ position: absolute; top: 304px; left: 72px; width: {W - 144}px; height: 540px; border-radius: 32px; overflow: hidden; border: 3px solid {s['border']}; box-shadow: 8px 8px 0 {s['border']}; background: {s['card']}; }}
.photo-box img {{ width: 100%; height: 100%; object-fit: cover; object-position: center; display: block; }}
.photo-credit {{ position: absolute; left: 20px; bottom: 18px; background: rgba(20,24,36,0.78); color: #FFFFFF; font-family: 'ZKB'; font-size: 22px; padding: 8px 18px; border-radius: 20px; max-width: 520px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.photo-stat {{ position: absolute; right: 20px; top: 20px; background: {s['card']}; border: 3px solid {s['border']}; border-radius: 24px; padding: 12px 24px; box-shadow: 6px 6px 0 rgba(0,0,0,0.24); display: flex; align-items: baseline; gap: 8px; }}
.ps-num {{ font-family: 'ZKA'; font-size: 76px; color: {s['accent']}; line-height: 1.05; }}
.ps-unit {{ font-family: 'ZKB'; font-size: 32px; color: {s['ink']}; }}
.photo-points {{ position: absolute; top: 882px; left: 72px; right: 72px; height: 470px; display: flex; flex-direction: column; justify-content: space-evenly; gap: 16px; }}
.pp-item {{ background: {s['card']}; border: 3px solid {s['border']}; border-radius: 26px; box-shadow: 6px 6px 0 {s['border']}; padding: 24px 32px; display: flex; align-items: center; gap: 22px; }}
.pp-idx {{ flex-shrink: 0; font-family: 'ZKA'; font-size: 52px; color: {s['accent']}; min-width: 62px; line-height: 1.1; }}
.pp-txt {{ font-family: 'ZKB'; font-size: {point_size - 1}px; line-height: 1.32; color: {s['ink']}; }}
.body-wrap {{ display: none; }}
"""
        photo_body = f"""
  <div class="photo-box"><img src="{img_url}" alt=""/><div class="photo-credit">{credit_badge}</div>{stat_badge}</div>
  <div class="photo-points">{pp_items}</div>
"""
    else:
        photo_css = ""
        photo_body = f"""
  <div class="body-wrap">
    {stat_block}
    {points_block}
  </div>
"""

    accent_soft = s["accent"] + "22"
    accent2_soft = s["accent2"] + "1A"
    border_style = "solid" if s["name"] == "paper_tech" else "solid"

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<style>
{font_css}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ width: {W}px; height: {H}px; overflow: hidden; background: {s['bg']}; font-family: 'ZKR', sans-serif; color: {s['ink']}; }}
.bg-grid {{
  position: absolute; inset: 0;
  background-image: linear-gradient({s['border']}0D 1px, transparent 1px), linear-gradient(90deg, {s['border']}0D 1px, transparent 1px);
  background-size: 72px 72px;
}}
.blob1 {{ position: absolute; width: 560px; height: 560px; border-radius: 50%; background: {accent_soft}; top: -180px; right: -180px; }}
.blob2 {{ position: absolute; width: 620px; height: 620px; border-radius: 50%; background: {accent2_soft}; bottom: 120px; left: -260px; }}
.top-progress {{ position: absolute; top: 0; left: 0; height: 10px; width: {int(W * idx / total)}px; background: {s['accent']}; }}
.brand-bar {{ position: absolute; top: 62px; left: 72px; right: 72px; height: 68px; display: flex; align-items: center; justify-content: space-between; }}
.brand-pill {{ background: {s['ink']}; color: {s['bg']}; font-family: 'ZKB'; font-size: 32px; letter-spacing: 2px; padding: 14px 28px; border-radius: 14px; display: flex; align-items: center; gap: 14px; }}
.brand-pill .dot {{ width: 16px; height: 16px; border-radius: 50%; background: {s['accent']}; }}
.page-no {{ font-family: 'ZKB'; font-size: 30px; color: {s['sub']}; letter-spacing: 1px; }}
.page-no b {{ color: {s['ink']}; font-size: 36px; }}
.head-wrap {{ position: absolute; top: 168px; left: 72px; right: 72px; }}
.head-kicker {{ font-family: 'ZKB'; font-size: 28px; color: {s['accent']}; letter-spacing: 3px; margin-bottom: 12px; }}
h1 {{ font-family: 'ZKA'; font-size: {heading_size}px; line-height: 1.18; color: {s['ink']}; letter-spacing: 1px; word-break: break-all; }}
.head-line {{ width: 120px; height: 12px; background: {s['accent']}; border-radius: 6px; margin-top: 22px; }}
.body-wrap {{ position: absolute; top: 448px; left: 72px; right: 72px; height: 890px; display: flex; flex-direction: column; gap: 30px; }}
.stat-card {{ position: relative; background: {s['card']}; border: 3px {border_style} {s['border']}; border-radius: 32px; padding: 36px 48px; box-shadow: 10px 10px 0 {s['border']}; overflow: hidden; }}
.stat-deco {{ position: absolute; right: 34px; top: 26px; font-family: 'ZKB'; font-size: 24px; color: {s['accent']}; letter-spacing: 4px; opacity: 0.7; }}
.stat-row {{ display: flex; align-items: baseline; gap: 22px; }}
.stat-num {{ font-family: 'ZKA'; font-size: {stat_size}px; color: {s['accent']}; line-height: 1.05; letter-spacing: -2px; }}
.stat-unit {{ font-family: 'ZKA'; font-size: 54px; color: {s['ink']}; }}
.stat-bar {{ width: 180px; height: 10px; background: {s['accent2']}; border-radius: 5px; margin-top: 12px; }}
.mini-list {{ display: flex; flex-direction: column; gap: 20px; }}
.mini-item {{ background: {s['card']}; border: 2px solid {s['border']}22; border-radius: 24px; padding: 26px 34px; display: flex; align-items: center; gap: 22px; }}
.mini-dot {{ flex-shrink: 0; width: 18px; height: 18px; border-radius: 50%; background: {s['accent2']}; }}
.mini-txt {{ font-family: 'ZKB'; font-size: {point_size - 2}px; color: {s['ink']}; line-height: 1.35; }}
.big-list {{ display: flex; flex-direction: column; gap: 30px; flex: 1; justify-content: center; }}
.big-item {{ background: {s['card']}; border: 3px solid {s['border']}; border-radius: 30px; box-shadow: 8px 8px 0 {s['border']}; padding: 38px 40px; display: flex; align-items: center; gap: 30px; min-height: 228px; }}
.big-list.two .big-item {{ min-height: 300px; }}
.big-list.single .big-item {{ min-height: 360px; }}
.big-idx {{ flex-shrink: 0; font-family: 'ZKA'; font-size: 76px; color: {s['accent']}; line-height: 1; min-width: 96px; }}
.big-txt {{ font-family: 'ZKB'; font-size: {point_size + 4}px; line-height: 1.38; color: {s['ink']}; word-break: break-all; }}
.footer {{ position: absolute; top: 1382px; left: 72px; right: 72px; height: 56px; display: flex; align-items: center; justify-content: space-between; font-family: 'ZKR'; font-size: 26px; color: {s['sub']}; }}
.footer .line {{ flex: 1; height: 2px; background: {s['border']}22; margin-left: 24px; }}
{photo_css}
</style></head>
<body>
  <div class="bg-grid"></div><div class="blob1"></div><div class="blob2"></div>
  <div class="top-progress"></div>
  <div class="brand-bar">
    <div class="brand-pill"><span class="dot"></span><span>{tag}</span></div>
    <div class="page-no"><b>{idx:02d}</b> / {total:02d}</div>
  </div>
  <div class="head-wrap">
    <div class="head-kicker">POINT {idx:02d}</div>
    <h1>{heading}</h1>
    <div class="head-line"></div>
  </div>
  {photo_body}
  <div class="footer"><span>{footer}</span><div class="line"></div></div>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", required=True)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()

    payload = json.loads(Path(a.payload).read_text(encoding="utf-8"))
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = out_dir / "_html"
    tmp_dir.mkdir(exist_ok=True)

    fdir = Path(payload["fonts_dir"])
    font_css = f"""
@font-face {{ font-family: 'ZKA'; src: url('{file_url(fdir / 'AlibabaPuHuiTi-3-105-Heavy.ttf')}') format('truetype'); font-weight: 900; }}
@font-face {{ font-family: 'ZKB'; src: url('{file_url(fdir / 'AlibabaPuHuiTi-3-85-Bold.ttf')}') format('truetype'); font-weight: 700; }}
@font-face {{ font-family: 'ZKR'; src: url('{file_url(fdir / 'AlibabaPuHuiTi-3-55-Regular.ttf')}') format('truetype'); font-weight: 400; }}
"""
    slides = payload["slides"]
    total = len(slides)
    s = payload["style"]
    W, H = payload["width"], payload["height"]

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--allow-file-access-from-files"])
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1.5)
        for idx, item in enumerate(slides, 1):
            doc = build_html(item, idx, total, s, payload, font_css)
            html_path = tmp_dir / f"slide_{idx:02d}.html"
            html_path.write_text(doc, encoding="utf-8")
            page.goto(html_path.resolve().as_uri(), wait_until="networkidle")
            page.evaluate("document.fonts.ready")
            page.evaluate("Promise.all(Array.from(document.images).map(img => img.complete ? true : new Promise(r => { img.onload = () => r(true); img.onerror = () => r(false); })))")
            page.wait_for_timeout(100)
            png = out_dir / f"slide_{idx:02d}.png"
            page.screenshot(path=str(png), full_page=False)
        browser.close()
    print(f"rendered {total} slides at {W}x{H} (dsf=1.5) -> {out_dir}")


if __name__ == "__main__":
    main()

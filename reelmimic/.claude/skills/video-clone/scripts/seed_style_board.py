#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文案驱动风格基线种子（无参考视频模式专用，不改动 analyze.py）。

作用：只准备「多候选风格母本视觉板 + 文案时间轴测量报告 + 文案情绪高潮候选 + 基线缓动/张力数据」，
不替智能体做最终风格决定；STYLE.md / route.json / peaks.json 仍由导演 style agent 按原提示词规格设计产出。
"""
import argparse
import json
import math
import re
import shutil
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

BOLD = "NotoSansSC-Bold.ttf"
BLACK = "NotoSansSC-Black.ttf"


def font(baselines: Path, size: int, black: bool = True) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(baselines / "fonts" / (BLACK if black else BOLD)), size)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, fnt, max_w: int) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if draw.textlength(cur + ch, font=fnt) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def draw_palette_row(draw, fonts_dir, x, y, colors, text_color="#1C2333", cell_w=170):
    fnt = ImageFont.truetype(str(fonts_dir / BOLD), 20)
    for i, hx in enumerate(colors):
        xx = x + i * cell_w
        draw.rounded_rectangle([xx, y, xx + cell_w - 14, y + 56], radius=8, fill=hx, outline=text_color, width=2)
        draw.text((xx, y + 64), hx, fill=text_color, font=fnt)


def load_tex(path: Path, size: tuple[int, int], fallback: str) -> Image.Image:
    if path.exists():
        im = Image.open(path).convert("RGB")
        im = im.resize(size, Image.Resampling.LANCZOS)
        return im
    return Image.new("RGB", size, fallback)


def render_board_a(out: Path, baselines: Path):
    W, H = 1600, 900
    im = load_tex(baselines / "textures" / "paper_cream.png", (W, H), "#FBF2D6")
    d = ImageDraw.Draw(im)
    navy, orange, cream_hi, paper, lime, teal = "#1C2333", "#F26039", "#FFF7E4", "#FFFDF4", "#D8E183", "#3D7D73"
    # corner brackets
    for (x, y, dx, dy) in [(36, 36, 1, 1), (W - 36, 36, -1, 1), (36, H - 36, 1, -1), (W - 36, H - 36, -1, -1)]:
        d.line([(x, y), (x + dx * 64, y)], fill=navy, width=6)
        d.line([(x, y), (x, y + dy * 64)], fill=navy, width=6)
    # tape label
    d.polygon([(64, 48), (520, 40), (526, 112), (60, 118)], fill=navy)
    d.ellipse([82, 76, 96, 90], fill=orange)
    d.text((110, 64), "候选母本 A · 暖米纸感信息图", fill=cream_hi, font=font(baselines, 34))
    # hero title with one accent keyword
    f_title = font(baselines, 96)
    d.text((92, 168), "一句话抛出", fill=navy, font=f_title)
    d.text((560, 168), "核心悬念?", fill=orange, font=f_title)
    d.rectangle([560, 272, 1080, 286], fill="#F6B49E")
    # giant number block (left)
    d.rounded_rectangle([92, 318, 600, 726], radius=20, fill=paper, outline=navy, width=5)
    d.rectangle([92, 318, 600, 386], fill=navy)
    d.text((120, 332), "关键数据 · 对比锚点", fill=cream_hi, font=font(baselines, 30))
    d.text((122, 390), "82", fill=orange, font=font(baselines, 200))
    d.text((360, 530), "TB", fill=navy, font=font(baselines, 76))
    d.text((126, 660), "超大数字滚动 + 点阵进度", fill="#5B5F6B", font=font(baselines, 26, False))
    # right dual cards + evidence frame
    for k, (yy, ttl, body, bg, fg) in enumerate([
        (318, "01  反常识结论", "标题深蓝粗黑体 + 关键词橙红点色", paper, navy),
        (486, "02  证据卡落锤", "新闻原图 / 官网截图套白框硬阴影", "#1C2333", cream_hi),
    ]):
        d.rounded_rectangle([640, yy, 1508, yy + 146], radius=16, fill=bg, outline=navy, width=4)
        d.text((672, yy + 20), ttl, fill=(orange if k == 0 else lime), font=font(baselines, 36))
        d.text((672, yy + 80), body, fill=fg, font=font(baselines, 28, False))
    draw_palette_row(d, baselines / "fonts", 92, 790, [navy, orange, cream_hi, paper, lime, teal, "#D8431F"], navy, 205)
    im.save(out, quality=92)


def render_board_b(out: Path, baselines: Path):
    W, H = 1600, 900
    im = Image.new("RGB", (W, H), "#0B1220")
    d = ImageDraw.Draw(im)
    for x in range(0, W, 64):
        d.line([(x, 0), (x, H)], fill="#111C33", width=1)
    for y in range(0, H, 64):
        d.line([(0, y), (W, y)], fill="#111C33", width=1)
    cyan, amber, white, card, border = "#22D3EE", "#F59E0B", "#F8FAFC", "#131C31", "#234066"
    d.rounded_rectangle([60, 44, 590, 108], radius=10, fill="#0E2A3A", outline=cyan, width=2)
    d.text((82, 58), "候选母本 B · 深空蓝科技数据风", fill=cyan, font=font(baselines, 32))
    d.text((72, 148), "硬核算力与", fill=white, font=font(baselines, 92))
    d.text((556, 148), "下一代突破", fill=cyan, font=font(baselines, 92))
    # bar chart panel
    d.rounded_rectangle([72, 300, 980, 728], radius=18, fill=card, outline=border, width=3)
    d.text((104, 324), "LIVE TELEMETRY · 性能曲线", fill="#94A3B8", font=font(baselines, 26, False))
    vals = [90, 150, 130, 240, 290, 360, 440, 500, 640, 780, 910]
    for i, h in enumerate(vals):
        x0 = 110 + i * 76
        d.rounded_rectangle([x0, 700 - int(h * 0.42), x0 + 48, 700], radius=5, fill=(amber if i == len(vals) - 1 else cyan))
    # KPI cards right
    for k, (yy, num, label, col) in enumerate([(300, "+240%", "效率提升", amber), (516, "0.8 s", "端到端延迟", cyan)]):
        d.rounded_rectangle([1016, yy, 1528, yy + 196], radius=18, fill=card, outline=border, width=3)
        d.text((1048, yy + 22), num, fill=col, font=font(baselines, 86))
        d.text((1052, yy + 132), label, fill=white, font=font(baselines, 32, False))
    draw_palette_row(d, baselines / "fonts", 72, 792, ["#0B1220", "#131C31", "#22D3EE", "#F59E0B", "#F8FAFC", "#234066"], white, 205)
    im.save(out, quality=92)


def render_board_c(out: Path, baselines: Path):
    W, H = 1600, 900
    im = Image.new("RGB", (W, H), "#F4F3EE")
    d = ImageDraw.Draw(im)
    ink, red, grey = "#111111", "#E6322B", "#C8C6BE"
    for gx in (80, 520, 960, 1400):
        d.line([(gx, 0), (gx, H)], fill=grey, width=1)
    d.text((80, 56), "候选 C · 瑞士极简编辑海报风 / EDITORIAL 01", fill=ink, font=font(baselines, 28, False))
    d.rectangle([80, 116, 1480, 122], fill=ink)
    d.text((80, 154), "大字报式", fill=ink, font=font(baselines, 134))
    d.rectangle([78, 296, 760, 436], fill=red)
    d.text((98, 304), "直给观点", fill="#F4F3EE", font=font(baselines, 112))
    d.text((800, 196), "观点锋利\n一屏一主张", fill=ink, font=font(baselines, 48, False))
    for i, (num, txt) in enumerate([("01", "纯黑白留白 + 单一朱红强调"), ("02", "无衬线巨字，左对齐严格网格"), ("03", "硬切转场 + 编号索引动画")]):
        xx = 80 + i * 470
        d.line([(xx, 520), (xx + 420, 520)], fill=ink, width=3)
        d.text((xx, 538), num, fill=red, font=font(baselines, 56))
        d.text((xx, 616), txt, fill=ink, font=font(baselines, 26, False))
    draw_palette_row(d, baselines / "fonts", 80, 786, ["#111111", "#F4F3EE", "#E6322B", "#8E8C85"], ink, 205)
    im.save(out, quality=92)


def render_motifs(out: Path, baselines: Path):
    W, H = 1920, 1080
    im = load_tex(baselines / "textures" / "paper_cream.png", (W, H), "#FBF2D6")
    d = ImageDraw.Draw(im)
    navy, orange, paper = "#1C2333", "#F26039", "#FFFDF4"
    titles = ["母题1 关键词下划线高亮", "母题2 大数字与点阵进度", "母题3 双卡对比深蓝卡头",
              "母题4 证据卡白框硬阴影", "母题5 三步流程编号脊柱", "母题6 印章斜盖强调"]
    for i, t in enumerate(titles):
        col, row = i % 3, i // 3
        x, y = 50 + col * 620, 50 + row * 500
        d.rounded_rectangle([x + 8, y + 10, x + 578, y + 450], radius=16, fill="#E2D6B5")
        d.rounded_rectangle([x, y, x + 570, y + 440], radius=16, fill=paper, outline=navy, width=4)
        d.text((x + 26, y + 24), t, fill=navy, font=font(baselines, 30))
        if i == 0:
            d.text((x + 30, y + 130), "普通的句子", fill=navy, font=font(baselines, 56))
            d.rectangle([x + 24, y + 226, x + 500, y + 240], fill=orange)
            d.text((x + 30, y + 248), "关键概念点亮", fill=orange, font=font(baselines, 62))
        elif i == 1:
            d.text((x + 36, y + 90), "100+", fill=orange, font=font(baselines, 130))
            for k in range(14):
                bx = x + 40 + (k % 7) * 70
                by = y + 280 + (k // 7) * 50
                d.rounded_rectangle([bx, by, bx + 48, by + 30], radius=6, fill=(orange if k < 11 else "#E6DCC2"))
        elif i == 2:
            for k, lab in enumerate(["方案 A", "方案 B"]):
                bx = x + 30 + k * 265
                d.rounded_rectangle([bx, y + 110, bx + 245, y + 370], radius=14, fill=(paper if k == 0 else navy), outline=navy, width=3)
                d.rectangle([bx, y + 110, bx + 245, y + 168], fill=navy)
                d.text((bx + 18, y + 120), lab, fill=paper, font=font(baselines, 28))
                d.text((bx + 18, y + 210), "要点 1\n要点 2", fill=(navy if k == 0 else paper), font=font(baselines, 28, False))
        elif i == 3:
            d.polygon([(x + 120, y + 95), (x + 470, y + 105), (x + 460, y + 355), (x + 110, y + 345)], fill="#FFFDF4", outline=navy)
            d.rectangle([x + 140, y + 130, x + 440, y + 300], fill="#C9D3E0", outline=navy, width=2)
            d.text((x + 185, y + 195), "新闻/官网\n截图位", fill=navy, font=font(baselines, 34))
            d.text((x + 150, y + 365), "来源标签 · 胶带角标", fill="#5B5F6B", font=font(baselines, 24, False))
        elif i == 4:
            d.line([(x + 95, y + 110), (x + 95, y + 370)], fill=navy, width=6)
            for k in range(3):
                yy = y + 110 + k * 115
                d.ellipse([x + 72, yy, x + 118, yy + 46], fill=orange, outline=navy, width=3)
                d.text((x + 86, yy + 4), str(k + 1), fill=paper, font=font(baselines, 26))
                d.text((x + 140, yy), f"STEP 0{k+1}  阶段要点", fill=navy, font=font(baselines, 32))
        else:
            d.polygon([(x + 280, y + 130), (x + 480, y + 180), (x + 440, y + 340), (x + 240, y + 290)], outline=orange, width=10)
            d.text((x + 288, y + 205), "核 实", fill=orange, font=font(baselines, 56))
            d.text((x + 40, y + 170), "重要事实\n强调落锤", fill=navy, font=font(baselines, 48))
    im.save(out, quality=92)


def render_tension(out: Path, baselines: Path, duration: float, tension: list, peaks: list):
    W, H = 1600, 520
    im = Image.new("RGB", (W, H), "#FBF2D6")
    d = ImageDraw.Draw(im)
    navy, orange = "#1C2333", "#F26039"
    x0, y0, pw, ph = 80, 60, 1440, 360
    d.rectangle([x0, y0, x0 + pw, y0 + ph], outline=navy, width=3)
    d.text((80, 16), "文案推导张力基线（依据信息密度与情绪词，非实拍运动曲线）", fill=navy, font=font(baselines, 28))
    pts = []
    for row in tension:
        xx = x0 + (row["t"] / max(1.0, duration)) * pw
        yy = y0 + ph - row["value"] * ph
        pts.append((xx, yy))
    if len(pts) > 1:
        d.line(pts, fill=navy, width=4)
    for i, p in enumerate(peaks):
        xx = x0 + (p["hit"] / max(1.0, duration)) * pw
        yy = y0 + 36
        d.ellipse([xx - 10, yy - 10, xx + 10, yy + 10], fill=orange)
        d.text((xx + 12, yy - 18), p["id"], fill=orange, font=font(baselines, 28))
    im.save(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    ap.add_argument("--baselines", required=True)
    args = ap.parse_args()
    job = Path(args.job)
    base = Path(args.baselines)
    ana = job / "analysis"
    ana.mkdir(parents=True, exist_ok=True)

    # 1) read locked script & timeline if present
    script = ""
    if (job / "inputs" / "script.txt").exists():
        script = (job / "inputs" / "script.txt").read_text(encoding="utf-8", errors="replace").strip()
    brief = (job / "brief.md").read_text(encoding="utf-8", errors="replace") if (job / "brief.md").exists() else ""
    tl = None
    if (job / "inputs" / "timeline.json").exists():
        tl = json.loads((job / "inputs" / "timeline.json").read_text(encoding="utf-8"))

    slides = (tl or {}).get("slides") or []
    duration = float((tl or {}).get("total") or 65.0)
    width = int((tl or {}).get("width") or 1920)
    height = int((tl or {}).get("height") or 1080)

    if slides:
        segs = [{"id": s.get("id") or f"p{i+1:03d}", "start": float(s["start"]), "end": float(s["end"]),
                 "narration": s.get("narration", "")} for i, s in enumerate(slides)]
    else:
        parts = [p.strip() for p in re.split(r"[。！？\n]", script or brief) if p.strip()]
        if not parts:
            parts = [brief[:80] or "科技资讯"]
        duration = float(duration or max(45, min(80, sum(len(p) for p in parts) / 4.2)))
        per = duration / len(parts)
        segs = [{"id": f"seg{i+1}", "start": round(i * per, 3), "end": round((i + 1) * per, 3), "narration": p} for i, p in enumerate(parts)]
    for s in segs:
        s["dur"] = round(s["end"] - s["start"], 3)

    # 2) seed candidate peaks from text semantics (director agent makes the real decision later)
    hot_words = ["最", "首次", "直接", "暴涨", "暴跌", "突破", "颠覆", "严禁", "免费", "开源", "官宣", "正式", "反超", "第一", "唯一", "发布", "砍掉", "翻倍", "秒杀", "警告"]
    scored = []
    for i, s in enumerate(segs):
        txt = s["narration"]
        sc = len(re.findall(r"\d", txt)) * 1.2 + sum(2.0 for w in hot_words if w in txt)
        if "?" in txt or "？" in txt:
            sc += 1.5
        pos = s["start"] / max(1.0, duration)
        if 0.08 <= pos <= 0.92:
            sc += 1.0
        scored.append((sc, i))
    scored.sort(reverse=True)
    chosen = []
    for sc, idx in scored:
        t_hit = round(segs[idx]["start"] + min(max(0.8, segs[idx]["dur"] * 0.65), segs[idx]["dur"] - 0.2), 2)
        if all(abs(t_hit - c["hit"]) >= max(8.0, duration * 0.18) for c in chosen):
            frm = max(0.0, round(segs[idx]["start"], 2))
            to = min(duration, round(min(duration, t_hit + 4.5), 2))
            chosen.append({"id": f"P{len(chosen)+1}", "from": frm, "hit": max(round(frm + 1.2, 2), t_hit), "to": to,
                           "segment_index": idx, "text": segs[idx]["narration"], "cue_score": round(sc, 1)})
        if len(chosen) >= 2:
            break
    if not chosen:
        chosen = [{"id": "P1", "from": round(duration * 0.4, 2), "hit": round(duration * 0.45, 2), "to": round(duration * 0.53, 2), "segment_index": 0, "text": segs[0]["narration"], "cue_score": 1}]
    chosen.sort(key=lambda x: x["hit"])
    for k, c in enumerate(chosen):
        c["id"] = f"P{k+1}"

    baselines_cfg = json.loads((base / "BASELINES.json").read_text(encoding="utf-8"))
    shot_details = []
    for i, s in enumerate(segs):
        big_num = bool(re.search(r"\d+\s*(%|倍|亿|万|TB|GB|分|美元|元)", s["narration"]))
        shot_details.append({
            "shot": i + 1, "id": s["id"], "time_range": [round(s["start"], 2), round(s["end"], 2)], "duration": round(s["dur"], 2),
            "narration": s["narration"], "seed_motif": "大数字数据卡" if big_num else "标题关键词+证据/要点卡",
            "move": {"kind": ("slow_push" if i % 3 != 1 else "card_pop"), "amount_pct": 3.2, "dur_s": round(min(1.2, s["dur"] * 0.35), 2),
                     "ease": {"named": "expo.out", "bezier": [0.16, 1.0, 0.3, 1.0]}},
            "brightness_hint": 0.80 if i < max(1, len(segs) // 3) else (0.24 if len(segs) // 3 <= i < len(segs) // 3 + 2 else 0.78),
        })

    report = {
        "analysed": "script-driven-baseline (无参考视频：文案时间轴推导基线)",
        "duration": duration, "width": width, "height": height, "fps": 30,
        "mode": "script_driven", "brief_excerpt": brief[:600],
        "shot_details": shot_details,
        "look_summary": {"note": "三套候选母本的亮度/配色参数见 candidates，最终美术方向由 style agent 依据文案选定并细化"},
        "candidates": baselines_cfg,
        "audio": {"bpm": 124, "peak_candidates": [c["hit"] for c in chosen], "quality_warning": None, "source": "文案语义与配音时间轴（非参考片音轨）"},
        "flashes": [],
        "peaks_seed": chosen,
    }
    (ana / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (ana / "script_segments.json").write_text(json.dumps({"script": script, "total": duration, "segments": segs}, ensure_ascii=False, indent=2), encoding="utf-8")
    (ana / "peaks_seed.json").write_text(json.dumps(chosen, ensure_ascii=False, indent=2), encoding="utf-8")

    tension = []
    step = max(0.25, duration / 200)
    t = 0.0
    while t <= duration + 1e-6:
        base_v = 0.28 + 0.14 * math.sin(t / max(4.0, duration) * math.pi * 4)
        bump = 0.0
        for c in chosen:
            dt = t - c["hit"]
            if -3.5 <= dt <= 3.0:
                bump += 0.58 * math.exp(-((dt) ** 2) / 2.2)
        tension.append({"t": round(t, 2), "value": round(min(0.97, base_v + bump), 3)})
        t += step

    fingerprint = {
        "source": "script-driven baseline", "duration": duration, "fps": 30, "width": width, "height": height,
        "bpm": 124,
        "cadence": {"label": "on ones", "new_frames_per_sec": 24, "hold_ratio": 0.03},
        "shots": [{"id": f"B{s['shot']}", "start": s["time_range"][0], "end": s["time_range"][1], "dur": s["duration"], "move": s["move"]} for s in shot_details],
        "peaks": [{"id": c["id"], "t": c["hit"], "hit_s": c["hit"], "build_from_s": c["from"], "hold_s": 0.35, "after_hold_s": 1.3} for c in chosen],
        "tension": tension,
    }
    (ana / "fingerprint.json").write_text(json.dumps(fingerprint, ensure_ascii=False, indent=2), encoding="utf-8")

    # copy reusable textures into job assets (not into build; setup can pick them)
    tdst = job / "assets" / "textures"
    tdst.mkdir(parents=True, exist_ok=True)
    for fn in ("paper_cream.png", "paper_dark.png", "grain.png"):
        src_t = base / "textures" / fn
        if src_t.exists():
            shutil.copy2(src_t, tdst / fn)

    # render style boards
    render_board_a(ana / "style_board_A.jpg", base)
    render_board_b(ana / "style_board_B.jpg", base)
    render_board_c(ana / "style_board_C.jpg", base)
    render_motifs(ana / "sheet_1fps.jpg", base)
    # sheet_scenes.jpg = 2x2 combined board
    canvas = Image.new("RGB", (1920, 1080), "#1C2333")
    for k, fn in enumerate(["style_board_A.jpg", "style_board_B.jpg", "style_board_C.jpg"]):
        tile = Image.open(ana / fn).resize((940, 529), Image.Resampling.LANCZOS)
        canvas.paste(tile, (10 + (k % 2) * 960, 10 + (k // 2) * 540))
    tile_m = Image.open(ana / "sheet_1fps.jpg").resize((940, 529), Image.Resampling.LANCZOS)
    canvas.paste(tile_m, (970, 550))
    canvas.save(ana / "sheet_scenes.jpg", quality=92)
    render_tension(ana / "fingerprint.png", base, duration, tension, chosen)
    print(json.dumps({"ok": True, "duration": duration, "segments": len(segs), "peaks": chosen}, ensure_ascii=False))


if __name__ == "__main__":
    main()

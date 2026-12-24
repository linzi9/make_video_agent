#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ReelMimic 流程内的五工具协同执行与组装桥（由 ReelMimic 服务端在 producing/assemble 阶段调用）。

设计原则：
- 分工由 ReelMimic 的导演 agent 决定：style 阶段写 analysis/route.json 的 tool_routing 与 peaks.json，
  plan 阶段写 plan.json 的 tool_plan 与 shots[].tools。本脚本只把这份企划用 5 个真实 MCP 执行出来，
  若 agent 漏写个别字段则做规则兜底补全并写回 plan.json。
- prepare：在 producing.setup 完成后运行，生成 Craft 资产（PhotoCraft 精修图、VectorCraft 徽章、
  EffectCraft 柔和光效序列）和 Remotion 镜头段 MP4，写入 build/collab_tool_manifest.json 供后续 builder 使用。
- assemble：幂等组装。从 HF 主基底 out/hf_base.mp4（若不存在则从 out/video.mp4 备份）按精确帧号切拼
  Remotion 段并叠合 EffectCraft 柔光序列，产出最终 out/video.mp4，时长严格对齐 inputs/timeline.json total。

纯标准库 + mcp（经 session_client）实现，可在装有 mcp 的任意 Python 下运行，不依赖 PIL / edge_tts。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ZK_ROOT = Path(os.environ.get("ZONGKONG_ROOT") or HERE.parent).resolve()
RM_ROOT = ZK_ROOT / "reelmimic"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import session_client as sc  # noqa: E402
import craft_recipes as cr  # noqa: E402


# ---------------------------------------------------------------------------
# 纯函数工具（便于单测）
# ---------------------------------------------------------------------------

def load_json(p: Path, default: Any = None) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default
    except Exception:
        return default


def write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def is_dark_hex(h: str) -> bool:
    s = (h or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return False
    try:
        r, g, b = (int(s[i:i + 2], 16) for i in (0, 2, 4))
        return (0.299 * r + 0.587 * g + 0.114 * b) < 128
    except ValueError:
        return False


def slide_ranges(slides: list[dict], fps: int, total_frames: int) -> list[tuple[int, int, int]]:
    """按页边界切分帧区间，严格首尾相接铺满 [0, total_frames)，零重帧零空帧。"""
    out: list[tuple[int, int, int]] = []
    cur = 0
    for i, s in enumerate(slides):
        if i < len(slides) - 1:
            nxt = min(total_frames, max(cur, int(round(float(s["end"]) * fps))))
        else:
            nxt = total_frames
        if nxt > cur:
            idx = s.get("index", i + 1)
            try:
                idx_num = int(idx)
            except Exception:
                idx_num = i + 1
            out.append((idx_num, cur, nxt))
            cur = nxt
    if not out:
        out.append((1, 0, total_frames))
    return out


def page_pos_to_frames(page_ranges: list[tuple[int, int, int]], pos1: int) -> tuple[int, int]:
    """pos1 为 1-based 页序号（slides 列表位置）。"""
    a, b = page_ranges[pos1 - 1][1], page_ranges[pos1 - 1][2]
    return a, b


def palette_for_slide(pdir: Path, pal: dict, slides: list[dict], pos: int) -> dict:
    """按该页 HTML 构图的根背景色判断深/浅场，让 Remotion 段嵌入 HF 镜头时不发生底色跳变。"""
    sl = slides[pos - 1] if 0 <= pos - 1 < len(slides) else {}
    sidx = sl.get("index", pos)
    cands = [pdir / "build" / "compositions" / f"S{pos}.html",
             pdir / "build" / "compositions" / f"S{sidx}.html",
             pdir / "build" / f"S{pos}.html"]
    for f in cands:
        if f.is_file():
            txt = f.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"background(?:-color)?\s*:\s*(#[0-9a-fA-F]{6})", txt)
            if m and is_dark_hex(m.group(1)):
                out = dict(pal)
                out["bg"] = m.group(1)
                out["card"] = pal.get("dk_card") or "#131C31"
                out["ink"] = "#F8FAFC"
                out["accent"] = pal.get("amber") or pal.get("accent") or "#F59E0B"
                out["accent2"] = pal.get("cyan") or pal.get("accent2") or "#22D3EE"
                return out
    return pal


_CN_DIG = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_to_num(s: str) -> int | None:
    total, cur = 0, 0
    units = {"十": 10, "百": 100, "千": 1000}
    for ch in s:
        if ch in _CN_DIG:
            cur = _CN_DIG[ch]
        elif ch in units:
            total += (cur or 1) * units[ch]
            cur = 0
        else:
            return None
    return total + cur


def fallback_specs_from_slides(slides: list[dict]) -> list[dict]:
    out = []
    for i, s in enumerate(slides):
        text = re.sub(r"\s+", "", str(s.get("narration") or ""))
        m = re.search(r"\d+(?:\.\d+)?%?", text)
        stat = m.group(0).rstrip("%") if m else ""
        unit = "%" if m and m.group(0).endswith("%") else ""
        if not stat:
            mc = re.search(r"(?<!上)([零一二两三四五六七八九十百千]{1,6})(千瓦|户|台|%|亿|万|倍|分|元)", text)
            if mc:
                val = cn_to_num(mc.group(1))
                if val is not None and val > 0:
                    stat, unit = str(val), mc.group(2)
        head = re.split(r"[，。：；！？,.!?;:]", str(s.get("narration") or ""))[0][:12] or f"核心看点{i + 1}"
        clauses = [c for c in re.split(r"[，。；！？,.!?;：:]", str(s.get("narration") or "")) if 4 <= len(c.strip()) <= 24]
        pts = clauses[:3] or [head]
        if stat and unit == "千瓦":
            head = "机柜功耗突破"
        out.append({"index": s.get("index", i + 1), "heading": head[:14], "stat": stat, "unit": unit, "points": pts})
    return out


def extract_palette(pdir: Path) -> dict:
    """优先从 ReelMimic build CSS 变量提取配色（跟导演在 setup 设计的色彩统一），其次 STYLE.md。"""
    pal = {"bg": "#F6F1E7", "card": "#FFFFFF", "ink": "#18202E", "sub": "#5A6272", "accent": "#E8523A", "accent2": "#2D6CDF"}
    hexes: list[str] = []
    bdir = pdir / "build"
    css_files = (list(bdir.glob("*.css")) + list(bdir.glob("assets/*.css")))[:10] if bdir.is_dir() else []
    if bdir.is_dir():
        for f in css_files + list(bdir.glob("*.html"))[:3]:
            try:
                txt = f.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r"--(?:accent|primary|c-accent)\s*:\s*(#[0-9a-fA-F]{6})", txt)
                if m:
                    pal["accent"] = m.group(1)
                m2 = re.search(r"--bg(?:-main|-color)?\s*:\s*(#[0-9a-fA-F]{6})", txt)
                if m2:
                    pal["bg"] = m2.group(1)
                for var, key in (("--dk-card", "dk_card"), ("--cyan", "cyan"), ("--amber", "amber"), ("--dk-bg", "dk_bg")):
                    mv = re.search(rf"{re.escape(var)}\s*:\s*(#[0-9a-fA-F]{{6}})", txt)
                    if mv:
                        pal[key] = mv.group(1)
            except OSError:
                pass
    style_md = pdir / "analysis" / "STYLE.md"
    if style_md.exists():
        txt = style_md.read_text(encoding="utf-8", errors="ignore")
        hexes = re.findall(r"#[0-9a-fA-F]{6}\b", txt)
    if hexes:
        if not any("--accent" in f.read_text(encoding="utf-8", errors="ignore") for f in css_files):
            cand = [h for h in hexes if not is_dark_hex(h) and h.lower() not in ("#ffffff", "#f6f1e7", "#fafafa")]
            if cand:
                pal["accent"] = cand[0]
    if is_dark_hex(pal["bg"]):
        pal["card"] = "#1B2233"
        pal["ink"] = "#F4F6FB"
    else:
        pal["card"] = "#FFFFFF"
        pal["ink"] = "#18202E"
    return pal


def _page_map_from_manifest(pdir: Path) -> dict[int, str]:
    m = load_json(pdir / "inputs" / "media_manifest.json", {}) or {}
    items = m.get("items") if isinstance(m, dict) else None
    out: dict[int, str] = {}
    if isinstance(items, list):
        for it in items:
            rel = it.get("path") or (f"inputs/{it['file']}" if it.get("file") else "")
            fp = (pdir / rel).resolve() if rel and not Path(rel).is_absolute() else Path(rel)
            if fp.is_file() and fp.stat().st_size > 1000 and it.get("slide_index") is not None:
                try:
                    out.setdefault(int(it["slide_index"]), str(fp))
                except (TypeError, ValueError):
                    pass
    # 兜底：若 manifest 缺页但 inputs/ 下有 media_pXX_* 命名文件
    for f in sorted((pdir / "inputs").glob("media_p*.*")):
        mm = re.match(r"media_p(\d+)_", f.name)
        if mm:
            out.setdefault(int(mm.group(1)), str(f.resolve()))
    return out


def normalize_tool_plan(plan: dict | None, route: dict | None, peaks: list | None, timeline: dict,
                        page_map: dict[int, str], specs: list[dict], fps: int, max_blocks: int = 2,
                        max_remotion_share: float = 0.60) -> dict:
    """读取 agent 写的 tool_plan，补全缺失字段并规范化成可执行结构（不覆盖 agent 的有效决策）。"""
    plan = plan if isinstance(plan, dict) else {}
    route = route if isinstance(route, dict) else {}
    tp = dict(plan.get("tool_plan") or {})
    slides = timeline.get("slides") or []
    n_pages = len(slides)
    total_frames = max(1, int(round(float(timeline.get("total") or (slides[-1]["end"] if slides else 10))) * fps))
    ranges = slide_ranges(slides, fps, total_frames)

    # 1) Remotion 窗口：优先 agent 指定的 start_page/end_page（1-based 页序号）或 start_sec/end_sec
    rem_cfg = dict(tp.get("remotion") or {})
    raw_wins = rem_cfg.get("windows") if isinstance(rem_cfg.get("windows"), list) else []
    valid_wins: list[dict] = []
    budget_frames = max(round(fps * 3), int(total_frames * max_remotion_share))
    used_frames = 0

    def _push_win(s_idx: int, e_idx: int, reason: str) -> bool:
        nonlocal used_frames
        if len(valid_wins) >= max(1, max_blocks) or not (1 <= s_idx <= e_idx <= n_pages):
            return False
        a = page_pos_to_frames(ranges, s_idx)[0]
        b = page_pos_to_frames(ranges, e_idx)[1]
        nfr = b - a
        # 单片窗最短 1.5s 最长 15s；超 15s 截到最后一个能容纳的页边界（至少 1 页）
        if nfr < int(1.2 * fps):
            return False
        if nfr > int(15 * fps):
            acc = 0
            for p in range(s_idx, e_idx + 1):
                pa, pb = page_pos_to_frames(ranges, p)
                if pb - a > 15 * fps:
                    break
                acc = pb
            b = max(page_pos_to_frames(ranges, s_idx)[1], acc) if acc else page_pos_to_frames(ranges, s_idx)[1]
            nfr = b - a
        # 不与已有窗口重叠
        for w in valid_wins:
            if not (b <= w["start_frame"] or a >= w["end_frame"]):
                return False
        if used_frames + nfr > max(budget_frames, min(int(4 * fps), total_frames // 4)) and used_frames > 0:
            return False
        wid = f"rm_{len(valid_wins) + 1}"
        page_idxs = [int(slides[p]["index"]) if str(slides[p].get("index", "")).lstrip("-").isdigit() else p + 1
                     for p in range(s_idx - 1, e_idx)]
        valid_wins.append({
            "id": wid, "start_pos": s_idx, "end_pos": e_idx,
            "start_frame": a, "end_frame": b, "start_sec": round(a / fps, 4), "end_sec": round(b / fps, 4),
            "page_indices": page_idxs, "reason": reason[:160],
        })
        used_frames += nfr
        return True

    for w in raw_wins:
        if not isinstance(w, dict):
            continue
        sp = w.get("start_page", w.get("page_start"))
        ep = w.get("end_page", w.get("page_end"))
        try:
            if sp is not None and ep is not None:
                _push_win(int(sp), int(ep), str(w.get("reason") or w.get("why") or "导演企划指定 Remotion 段"))
            elif w.get("start_sec") is not None and w.get("end_sec") is not None:
                sa, sb = float(w["start_sec"]), float(w["end_sec"])
                idxs = [i + 1 for i, sl in enumerate(slides) if float(sl["end"]) > sa and float(sl["start"]) < sb]
                if idxs:
                    _push_win(idxs[0], idxs[-1], str(w.get("reason") or "按秒数区间规划 Remotion 段"))
        except (TypeError, ValueError):
            continue

    # 若企划 shots[].tools 标了 remotion 但没给 windows，按 shots 起止时间推断页区间
    if not valid_wins:
        shots = plan.get("shots") if isinstance(plan.get("shots"), list) else []
        for sh in shots:
            if not isinstance(sh, dict):
                continue
            tools = [str(t).lower() for t in (sh.get("tools") or [])]
            if not any("remotion" in t for t in tools):
                continue
            s0 = sh.get("start", sh.get("start_s"))
            e0 = sh.get("end", sh.get("end_s"))
            if s0 is None or e0 is None:
                continue
            idxs = [i + 1 for i, sl in enumerate(slides) if float(sl["end"]) > float(s0) + 0.01 and float(sl["start"]) < float(e0) - 0.01]
            if idxs and _push_win(idxs[0], idxs[-1], f"企划镜头 {sh.get('id', '')} 标注使用 Remotion"):
                break

    # 规则兜底：挑有核心数字的页段（避开第 1 页，优先中段冲击点）
    if not valid_wins and n_pages >= 1:
        cand = [i for i, sp in enumerate(specs[:n_pages]) if sp.get("stat")]
        order = sorted(cand, key=lambda i: (0 if i >= n_pages // 3 else 1, i)) or [min(1, n_pages - 1)]
        s0 = order[0]
        e0 = min(n_pages - 1, s0 + (1 if n_pages >= 4 else 0))
        _push_win(s0 + 1, e0 + 1, "规则兜底：选择数据冲击最强的连续页段交给 Remotion")

    # 2) PhotoCraft 页码：选 page_map 中真实存在的页
    pc_cfg = dict(tp.get("photocraft") or {})
    raw_pc = pc_cfg.get("slides") if isinstance(pc_cfg.get("slides"), list) else []
    slide_idx_to_pos: dict[int, int] = {}
    for i, sl in enumerate(slides):
        try:
            slide_idx_to_pos.setdefault(int(sl.get("index", i + 1)), i + 1)
        except Exception:
            slide_idx_to_pos.setdefault(i + 1, i + 1)
    pc_positions: list[int] = []
    for x in raw_pc:
        try:
            p = int(x)
        except (TypeError, ValueError):
            continue
        # 兼容 agent 写的是 slide.index 或 1-based 位置
        pos = p if 1 <= p <= n_pages else slide_idx_to_pos.get(p, 0)
        if 1 <= pos <= n_pages and pos not in pc_positions:
            sl = slides[pos - 1]
            sidx = int(sl.get("index", pos)) if str(sl.get("index", pos)).lstrip("-").isdigit() else pos
            # page_map 键可能对应 slide.index 或位置序号
            if sidx in page_map or pos in page_map:
                pc_positions.append(pos)
    for w in valid_wins:
        for pos in range(w["start_pos"], w["end_pos"] + 1):
            if pos not in pc_positions:
                pc_positions.append(pos)
    for pos in range(1, min(n_pages, 8) + 1):
        if pos not in pc_positions:
            sl = slides[pos - 1]
            sidx = int(sl.get("index", pos)) if str(sl.get("index", pos)).lstrip("-").isdigit() else pos
            if (sidx in page_map or pos in page_map) and len(pc_positions) < 8:
                pc_positions.append(pos)
    pc_positions = sorted(set(pc_positions))[:8]

    # 3) VectorCraft 徽章：默认 2-3 个 2-5 字中文/英文标签
    vc_cfg = dict(tp.get("vectorcraft") or {})
    raw_b = vc_cfg.get("badges") if isinstance(vc_cfg.get("badges"), list) else []
    badges: list[dict] = []
    for b in raw_b:
        if isinstance(b, str):
            t = b.strip()[:6]
            kind = "pill"
        elif isinstance(b, dict):
            t = str(b.get("text") or b.get("label") or "").strip()[:6]
            kind = str(b.get("kind") or "pill")
            if kind not in ("pill", "stamp"):
                kind = "pill"
        else:
            continue
        if t and all(t != x["text"] for x in badges):
            badges.append({"id": f"badge_{len(badges) + 1}", "text": t, "kind": kind})
        if len(badges) >= 3:
            break
    if len(badges) < 2:
        for sp in specs[:n_pages]:
            cand = re.sub(r"[^A-Za-z0-9一-鿿]", "", str(sp.get("heading") or ""))[:4]
            if len(cand) >= 2 and all(cand != x["text"] for x in badges):
                badges.append({"id": f"badge_{len(badges) + 1}", "text": cand, "kind": "pill" if len(badges) % 2 == 0 else "stamp"})
            if len(badges) >= 3:
                break
    badges = badges[:3]

    # 4) EffectCraft 柔光位置：优先 tool_plan.effectcraft.page，其次 peaks.json hit 秒数所在页
    fx_cfg = dict(tp.get("effectcraft") or {})
    fx_enabled = fx_cfg.get("enabled", True) is not False
    fx_pos = 0
    offset_sec = 0.35
    dur_s = min(1.8, max(1.0, float(fx_cfg.get("duration_s") or 1.4)))
    if fx_enabled:
        try:
            raw_p = fx_cfg.get("page", fx_cfg.get("at_page"))
            if raw_p is not None and 1 <= int(raw_p) <= n_pages:
                fx_pos = int(raw_p)
        except (TypeError, ValueError):
            pass
        if not fx_pos and peaks and isinstance(peaks, list):
            try:
                hit_t = float(peaks[0].get("hit"))
                for i, sl in enumerate(slides):
                    if float(sl["start"]) <= hit_t < float(sl["end"]):
                        fx_pos = i + 1
                        offset_sec = max(0.15, min(float(sl.get("dur") or (sl["end"] - sl["start"])) - dur_s, hit_t - float(sl["start"]) - 0.25))
                        break
            except Exception:
                pass
        if not fx_pos:
            # 默认挑中段带数字的高潮页，且不是第 1 页（避开片头切点）
            cands = [i for i, sp in enumerate(specs[:n_pages]) if sp.get("stat") and i > 0] or [max(0, n_pages // 2)]
            fx_pos = cands[0] + 1
        sl = slides[fx_pos - 1]
        sl_dur = float(sl.get("dur") or (float(sl["end"]) - float(sl["start"])))
        # 若导演未显式指定片内偏移，则对齐 peaks.json 中落在该页的高潮时刻，让光效恰好出现在导演选定的爆发点
        if fx_cfg.get("offset_sec") is None and fx_cfg.get("start_sec") is None and peaks and isinstance(peaks, list):
            for pk in peaks:
                try:
                    ht = float(pk.get("hit"))
                except Exception:
                    continue
                if float(sl["start"]) <= ht < float(sl["end"]):
                    offset_sec = ht - float(sl["start"]) - dur_s * 0.4
                    break
        offset_sec = max(0.12, min(offset_sec, max(0.12, sl_dur - dur_s - 0.12)))
        if sl_dur - offset_sec < dur_s:
            dur_s = max(0.8, sl_dur - offset_sec - 0.05)
        if offset_sec + dur_s > sl_dur:
            offset_sec = max(0.1, sl_dur - dur_s - 0.05)

    return {
        "photocraft": {"slides": pc_positions, "recipe": pc_cfg.get("recipe") or "brightness_contrast_sharpen"},
        "vectorcraft": {"badges": badges},
        "effectcraft": {"enabled": fx_enabled, "pos": fx_pos, "offset_sec": round(offset_sec, 3), "duration_s": round(dur_s, 3)},
        "remotion": {"windows": valid_wins},
    }


def build_remotion_props(win: dict, timeline: dict, specs: list[dict], fps: int, W: int, H: int,
                         rel_img_by_pos: dict[int, str], badge_file: str, pal: dict, tag: str) -> dict:
    """构造 ZKCollab props：frame 帧数之和严格等于 end_frame - start_frame。"""
    a, b = int(win["start_frame"]), int(win["end_frame"])
    span = b - a
    slides = timeline["slides"]
    total_frames = max(1, round(float(timeline["total"]) * fps))
    ranges = slide_ranges(slides, fps, total_frames)
    pages: list[dict] = []
    for pos in range(int(win["start_pos"]), int(win["end_pos"]) + 1):
        ra, rb = ranges[pos - 1][1], ranges[pos - 1][2]
        lo, hi = max(a, ra), min(b, rb)
        if hi <= lo:
            continue
        sl_idx = slides[pos - 1].get("index", pos)
        sp = specs[pos - 1] if 0 <= pos - 1 < len(specs) else (specs[0] if specs else {})
        pages.append({
            "_pos": pos,
            "index": int(sl_idx) if str(sl_idx).lstrip("-").isdigit() else pos,
            "heading": str(sp.get("heading") or f"第{pos}页")[:16],
            "stat": str(sp.get("stat") or ""), "unit": str(sp.get("unit") or ""),
            "points": [str(x) for x in (sp.get("points") or [])[:3]],
            "frames": hi - lo,
        })
    if not pages:
        sp = specs[0] if specs else {}
        pages = [{"_pos": int(win["start_pos"]), "index": 1, "heading": str(sp.get("heading") or "核心数据")[:16],
                  "stat": str(sp.get("stat") or ""), "unit": str(sp.get("unit") or ""),
                  "points": [str(x) for x in (sp.get("points") or [])[:3]], "frames": span}]
    # 若因裁剪存在极个别 1 帧残页，把零头合并到相邻页，保证总和严格等于 span 且每页 >= 1 帧
    diff = span - sum(x["frames"] for x in pages)
    pages[-1]["frames"] = max(1, pages[-1]["frames"] + diff)
    if sum(x["frames"] for x in pages) != span:
        base_share = max(1, span // len(pages))
        for x in pages[:-1]:
            x["frames"] = base_share
        pages[-1]["frames"] = span - sum(x["frames"] for x in pages[:-1])

    out_pages = []
    for item in pages:
        pos = item.pop("_pos")
        d = dict(item)
        img = rel_img_by_pos.get(pos, "")
        if not img and rel_img_by_pos:
            img = next(iter(rel_img_by_pos.values()))
        if img:
            d["imageFile"] = img
        if badge_file:
            d["badgeFile"] = badge_file
        out_pages.append(d)
    return {
        "pages": out_pages, "fps": fps, "width": W, "height": H,
        "tag": tag, "bg": pal["bg"], "cardBg": pal["card"], "ink": pal["ink"],
        "accent": pal["accent"], "accent2": pal["accent2"],
    }


def build_assembly_cmd(ffmpeg: str, hf_master: str, rem_segments: list[dict], overlays: list[dict],
                       out_path: str, fps: int, width: int, height: int, total_frames: int) -> list[str]:
    norm_rm = []
    for s in rem_segments:
        win = s.get("window") if isinstance(s.get("window"), dict) else {}
        a0 = int(s.get("start_frame", win.get("start_frame", 0)))
        b0 = int(s.get("end_frame", win.get("end_frame", 0)))
        if b0 > a0 and s.get("video_path"):
            norm_rm.append({**s, "start_frame": a0, "end_frame": b0})
    rm = sorted(norm_rm, key=lambda s: s["start_frame"])
    clean_rm: list[dict] = []
    cursor = 0
    for seg in rm:
        a, b = max(0, seg["start_frame"]), min(total_frames, seg["end_frame"])
        a = max(a, cursor)
        if b > a:
            clean_rm.append({**seg, "start_frame": a, "end_frame": b})
            cursor = b

    parts: list[tuple[str, int, int, str]] = []
    cur = 0
    for seg in clean_rm:
        a, b = seg["start_frame"], seg["end_frame"]
        if a > cur:
            parts.append(("hf", cur, a, hf_master))
        parts.append(("rm", a, b, seg["video_path"]))
        cur = b
    if cur < total_frames:
        parts.append(("hf", cur, total_frames, hf_master))
    if not parts:
        parts.append(("hf", 0, total_frames, hf_master))

    cmd = [ffmpeg, "-y", "-v", "error", "-i", hf_master]
    path_to_input = {hf_master: 0}
    for _, _, _, vp in parts:
        if vp not in path_to_input:
            path_to_input[vp] = len(path_to_input)
            cmd += ["-i", vp]
    ov_base = len(path_to_input)
    for ov in overlays:
        cmd += ["-framerate", str(fps), "-start_number", "0", "-i", str(Path(ov["seq_dir"]) / "frame_%04d.png")]

    lines: list[str] = []
    labels: list[str] = []
    scale_s = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
    for k, (kind, a, b, vp) in enumerate(parts):
        nfr = b - a
        if kind == "hf":
            lines.append(f"[{path_to_input[hf_master]}:v]{scale_s},trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS[v{k}]")
        else:
            lines.append(f"[{path_to_input[vp]}:v]{scale_s},trim=start_frame=0:end_frame={nfr},setpts=PTS-STARTPTS[v{k}]")
        labels.append(f"[v{k}]")
    if len(labels) == 1:
        lines.append(f"{labels[0]}null[base0]")
    else:
        lines.append("".join(labels) + f"concat=n={len(labels)}:v=1:a=0[base0]")

    cur_l = "base0"
    valid_ov = [o for o in overlays if int(o["start_frame"]) + int(o["frames"]) <= total_frames + fps][:2]
    for j, ov in enumerate(valid_ov):
        inp = ov_base + j
        s_fr = int(ov["start_frame"])
        e_fr = s_fr + int(ov["frames"])
        nl = f"fx{j}"
        # 用首帧（alpha=0 全透明）tpad 补齐片头 s_fr 帧，让叠层与主时间轴从 PTS=0 逐帧对齐；
        # 配合 repeatlast=1 防止 framesync 在个别帧因时间戳舍入丢叠层造成“一亮一灭”微频闪
        lines.append(f"[{inp}:v]format=rgba,tpad=start={s_fr}:start_mode=clone:stop=90:stop_mode=clone,setpts=PTS-STARTPTS[ov{j}]")
        lines.append(f"[{cur_l}][ov{j}]overlay=x=0:y=0:format=auto:repeatlast=1:eof_action=repeat:enable='between(n,{s_fr},{e_fr - 1})'[{nl}]")
        cur_l = nl

    lines.append(f"[{cur_l}]format=yuv420p,trim=end_frame={total_frames},setpts=PTS-STARTPTS[vout]")
    cmd += ["-filter_complex", ";".join(lines), "-map", "[vout]", "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-r", str(fps),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path)]
    return cmd


# ---------------------------------------------------------------------------
# 运行时辅助
# ---------------------------------------------------------------------------

def runtime_paths() -> tuple[str, str, Path, int]:
    cfg = load_json(ZK_ROOT / "config.json", {}) or {}
    pcfg = cfg.get("paths") or {}
    vcfg = cfg.get("video") or {}
    ffmpeg = os.environ.get("FFMPEG") or str(pcfg.get("ffmpeg") or "ffmpeg")
    ffprobe = os.environ.get("FFPROBE") or str(pcfg.get("ffprobe") or "ffprobe")
    rem_base = Path(cfg.get("visuals", {}).get("remotion_project") or ZK_ROOT.parent / "remotion-project")
    if not (rem_base / "src" / "index.ts").exists():
        rem_base = ZK_ROOT.parent / "remotion-project"
    return ffmpeg, ffprobe, rem_base, int(vcfg.get("width") or 1920)


def probe_duration(ffprobe: str, fp: Path) -> float:
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(fp)],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr[-200:]}")
    return float(json.loads(r.stdout)["format"]["duration"])


def mcp_common_env(ffmpeg: str, ffprobe: str) -> dict:
    return {
        "ZONGKONG_ROOT": str(ZK_ROOT),
        "FFMPEG": ffmpeg,
        "FFPROBE": ffprobe,
        "PATH": str(Path(ffmpeg).parent) + os.pathsep + os.environ.get("PATH", ""),
        "PRODUCER_HEADLESS_SHELL_PATH": os.environ.get("PRODUCER_HEADLESS_SHELL_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    }


def resolve_pdir(arg: str) -> Path:
    p = Path(arg)
    if p.is_absolute():
        return p.resolve()
    cand1 = (Path.cwd() / p).resolve()
    if cand1.exists():
        return cand1
    return (RM_ROOT / p).resolve()


async def _render_remotion_windows(pdir: Path, wins: list[dict], manifest_assets: dict, timeline: dict, specs: list[dict],
                             fps: int, W: int, H: int, pal: dict, tag: str, entry_point: str,
                             out_dir: Path, common: dict, ffprobe: str) -> tuple[list[dict], dict]:
    if not wins:
        return [], {"calls": 0, "failed": 0}
    results: list[dict] = []
    total_calls = 0
    total_failed = 0
    for w in wins:
        win_pal = palette_for_slide(pdir, pal, timeline.get("slides") or [], int(w["start_pos"]))
        pub = out_dir / "public" / w["id"]
        pub.mkdir(parents=True, exist_ok=True)
        out_mp4 = out_dir / f"{w['id']}.mp4"
        # 收集该窗口用到的精修图与一枚徽章到独立 public_dir
        img_by_pos: dict[int, str] = {}
        for pos in range(int(w["start_pos"]), int(w["end_pos"]) + 1):
            rec = next((g for g in manifest_assets["photocraft"] if g.get("pos") == pos and g.get("ok")), None)
            src_p = Path(rec["dst"]) if rec else None
            if not (src_p and src_p.exists()):
                sidx = int(timeline["slides"][pos - 1].get("index", pos))
                raw_p = manifest_assets["page_map"].get(sidx) or manifest_assets["page_map"].get(pos)
                src_p = Path(raw_p) if raw_p else None
            if src_p and src_p.exists():
                dst_img = pub / f"img_p{pos}{src_p.suffix.lower() or '.png'}"
                shutil.copy2(src_p, dst_img)
                img_by_pos[pos] = dst_img.name
        badge_file = ""
        ok_badges = [b for b in manifest_assets["vectorcraft"] if b.get("ok") and Path(b["png"]).exists()]
        # 按窗口起始页码对应徽章（第 2 页优先第 2 枚、第 3 页优先第 3 枚），避免所有窗口都贴同一枚标签
        chosen_b = None
        if ok_badges:
            bp = int(w.get("start_pos") or 1) - 1
            chosen_b = ok_badges[bp] if bp < len(ok_badges) else ok_badges[0]
        if chosen_b:
            bp_path = Path(chosen_b["png"])
            bp = pub / bp_path.name
            if not bp.exists():
                shutil.copy2(bp_path, bp)
            badge_file = bp.name

        props = build_remotion_props(w, timeline, specs, fps, W, H, img_by_pos, badge_file, win_pal, tag)

        async def wf(session, rec, _args=None, _out=str(out_mp4), _pub=str(pub), _props=props):
            ok, payload = await sc.call_mcp_tool(session, "remotion", "remotion_render", {
                "composition_id": "ZKCollab", "output_path": sc.posix(_out),
                "entry_point": sc.posix(entry_point), "props": _props,
                "codec": "h264", "crf": 18, "concurrency": 4, "public_dir": sc.posix(_pub),
            }, recorder=rec, timeout=2400)
            return {"ok": ok, "payload": payload}

        rec = sc.CallRecorder()
        try:
            r, _ = await sc.run_in_session("remotion", wf, recorder=rec, extra_env=common, read_timeout=3600)
        except Exception as e:
            r = {"ok": False, "error": cr.unwrap_err(e)[:240]}
        summ = rec.summary_by_server().get("remotion", {"calls": 1, "failed": 0})
        total_calls += summ.get("calls", 0)
        total_failed += summ.get("failed", 0)
        exp_sec = (w["end_frame"] - w["start_frame"]) / fps
        ok_final = False
        dur = 0.0
        if out_mp4.exists() and out_mp4.stat().st_size > 10000 and r.get("ok"):
            try:
                dur = probe_duration(ffprobe, out_mp4)
                ok_final = abs(dur - exp_sec) <= 0.4
            except Exception:
                pass
        item = {**w, "video_path": str(out_mp4), "duration_probe": round(dur, 4), "expected_sec": round(exp_sec, 4), "ok": ok_final}
        if not ok_final:
            item["error"] = (r.get("error") or r.get("summary") or f"dur {dur} != {exp_sec}")[:220]
        results.append(item)
        print(f"[reelmimic-collab] Remotion {w['id']} ok={ok_final} dur={dur:.3f}s exp={exp_sec:.3f}s", flush=True)
    return results, {"calls": total_calls, "failed": total_failed}


def run_prepare(pdir: Path) -> dict:
    t_start = __import__("time").time()
    fps = int((load_json(pdir / "inputs" / "timeline.json", {}) or {}).get("fps") or 30)
    timeline = load_json(pdir / "inputs" / "timeline.json", {}) or {}
    slides = timeline.get("slides") or []
    if not slides:
        raise RuntimeError(f"缺少或为空：{pdir / 'inputs' / 'timeline.json'}")
    total_frames = max(1, int(round(float(timeline["total"]) * fps)))
    W = int(timeline.get("width") or 1920)
    H = int(timeline.get("height") or 1080)

    route = load_json(pdir / "analysis" / "route.json", {}) or {}
    plan_path = pdir / "plan.json"
    plan = load_json(plan_path, {}) or {}
    peaks = load_json(pdir / "analysis" / "peaks.json", []) or []

    specs_raw = load_json(pdir / "inputs" / "card_specs.json", None)
    specs = specs_raw if isinstance(specs_raw, list) and len(specs_raw) >= len(slides) else fallback_specs_from_slides(slides)
    page_map = _page_map_from_manifest(pdir)

    tp = normalize_tool_plan(plan, route, peaks if isinstance(peaks, list) else None, timeline, page_map, specs, fps)
    plan["tool_plan"] = tp
    # 同步补充 shots[].tools 中的工具标注（若 agent 未写则按窗口补齐）
    write_json(plan_path, plan)

    pal = extract_palette(pdir)
    ffmpeg, ffprobe, rem_base, _ = runtime_paths()
    entry_point = str(rem_base / "src" / "index.ts")
    common = mcp_common_env(ffmpeg, ffprobe)

    assets_dir = pdir / "build" / "assets" / "collab"
    shots_rm_dir = pdir / "build" / "shots_remotion"
    assets_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "version": 1, "tool_plan": tp, "palette": pal, "page_map": page_map,
        "tools": {}, "remotion_windows": [], "effectcraft_overlays": [],
    }

    # 1) PhotoCraft 精修
    pc_jobs = []
    for pos in tp["photocraft"]["slides"]:
        sl = slides[pos - 1]
        sidx = int(sl.get("index", pos)) if str(sl.get("index", pos)).lstrip("-").isdigit() else pos
        src = page_map.get(sidx) or page_map.get(pos)
        if src:
            pc_jobs.append({"pos": pos, "slide_index": sidx, "src": src, "dst": str(assets_dir / f"graded_p{pos:02d}.png")})
    pc_results: list[dict] = []
    pc_mcp: dict = {"calls": 0, "failed": 0}
    if pc_jobs:
        try:
            pc_results, pc_mcp = asyncio.run(cr.photocraft_workflow(sc, pc_jobs, recorder=None, common=common))
        except Exception as e:
            print(f"[reelmimic-collab] PhotoCraft 工作流异常：{cr.unwrap_err(e)[:200]}", flush=True)
    for j in pc_jobs:
        r = next((x for x in pc_results if x.get("dst") == j["dst"]), {"ok": False, "dst": j["dst"]})
        manifest.setdefault("photocraft_items", []).append({
            **j, "pos": j["pos"], "ok": bool(r.get("ok")),
            "rel_to_build": f"assets/collab/{Path(j['dst']).name}",
        })
    manifest.setdefault("photocraft_items", [])
    manifest["tools"]["photocraft"] = {"ok": any(x["ok"] for x in manifest["photocraft_items"]), "mcp_calls": pc_mcp,
                                      "graded_count": sum(1 for x in manifest["photocraft_items"] if x["ok"])}

    # 2) VectorCraft 徽章（并行独立会话）
    from concurrent.futures import ThreadPoolExecutor
    badge_specs = tp["vectorcraft"]["badges"]
    vc_dir = assets_dir / "badges"

    def _one_badge(bs: dict):
        return asyncio.run(cr.vector_badge_workflow(
            sc, bs, vc_dir / f"{bs['id']}.png", vc_dir / f"{bs['id']}.svg", pal["accent"], pal["accent2"], common=common))

    vc_results: list[dict] = []
    if badge_specs:
        with ThreadPoolExecutor(max_workers=min(3, len(badge_specs))) as ex:
            vc_results = list(ex.map(_one_badge, badge_specs))
    for r in vc_results:
        r["rel_to_build"] = f"assets/collab/badges/{Path(r['png']).name}"
    manifest.setdefault("vector_badges", vc_results)
    manifest["vector_badges"] = vc_results
    vc_merged = {"calls": sum((b.get("mcp_calls") or {}).get("vectorcraft", {}).get("calls", 0) for b in vc_results),
                 "failed": sum((b.get("mcp_calls") or {}).get("vectorcraft", {}).get("failed", 0) for b in vc_results)}
    manifest["tools"]["vectorcraft"] = {"ok": any(b.get("ok") for b in vc_results), "mcp_calls": vc_merged,
                                       "badge_count": sum(1 for b in vc_results if b.get("ok"))}

    # 3) EffectCraft 柔光序列（单段、首尾 alpha=0）
    fx_tp = tp["effectcraft"]
    fx_items: list[dict] = []
    fx_mcp = {"calls": 0, "failed": 0}
    if fx_tp.get("enabled") and fx_tp.get("pos"):
        pos = int(fx_tp["pos"])
        ra, rb = page_pos_to_frames(slide_ranges(slides, fps, total_frames), pos)
        start_f = min(rb - 4, ra + int(round(float(fx_tp["offset_sec"]) * fps)))
        n_f = max(12, min(rb - start_f, int(round(float(fx_tp["duration_s"]) * fps))))
        if n_f >= 10 and rb - start_f >= 10:
            jobs = [{"id": "fx_glow_1", "start_frame": start_f, "frames": n_f, "page": pos}]
            try:
                fx_items, fx_mcp = asyncio.run(cr.effectcraft_glow_workflow(sc, jobs, fps, assets_dir / "fx_glow",
                                                                           pal["accent"], pal["accent2"], common=common))
            except Exception as e:
                print(f"[reelmimic-collab] EffectCraft 工作流异常：{cr.unwrap_err(e)[:200]}", flush=True)
    manifest["effectcraft_overlays"] = fx_items
    manifest["tools"]["effectcraft"] = {"ok": any(x["ok"] for x in fx_items), "mcp_calls": fx_mcp}

    # 4) Remotion 窗口渲染（通过 remotion MCP）
    wins = tp["remotion"]["windows"]
    rem_results: list[dict] = []
    rem_mcp = {"calls": 0, "failed": 0}
    if wins:
        asset_bundle = {"photocraft": manifest["photocraft_items"], "vectorcraft": vc_results, "page_map": page_map}
        try:
            rem_results, rem_mcp = asyncio.run(_render_remotion_windows(
                pdir, wins, asset_bundle, timeline, specs, fps, W, H, pal, "核心看点",
                entry_point, shots_rm_dir, common, ffprobe))
        except Exception as e:
            print(f"[reelmimic-collab] Remotion 工作流异常：{cr.unwrap_err(e)[:200]}", flush=True)
    manifest["remotion_windows"] = rem_results
    manifest["tools"]["remotion"] = {"ok": any(w.get("ok") for w in rem_results), "mcp_calls": rem_mcp}
    # HyperFrames 由 ReelMimic 原生 assemble 流程负责（HF CLI/MCP 渲染主时间轴）
    manifest["tools"]["hyperframes"] = {"role": "native_reelmimic_assemble_master"}

    manifest["elapsed_prepare_sec"] = round(__import__("time").time() - t_start, 1)
    write_json(pdir / "build" / "collab_tool_manifest.json", manifest)

    # 给后续 builder 看的精简说明
    summary_md = [
        "# 五工具协同建置素材清单（由 ReelMimic 企划 tool_plan 自动执行生成）",
        "- 详细清单见 `build/collab_tool_manifest.json`，不要手改这些文件。",
        "- **PhotoCraft 精修图**（镜头配图优先用这些路径，相对 build/ 目录）：",
    ]
    for it in manifest["photocraft_items"]:
        if it["ok"]:
            summary_md.append(f"  - 第 {it['pos']} 页对应配图：`{it['rel_to_build']}`")
    summary_md.append("- **VectorCraft 矢量徽章**（角标/标签优先使用，首帧 opacity:1 完整显示）：")
    for b in vc_results:
        if b.get("ok"):
            summary_md.append(f"  - 「{b['text']}」：`{b['rel_to_build']}`")
    summary_md.append("- **Remotion 镜头段**（下列时间区间最终成片会使用 Remotion MP4 段，HTML 照常建置同风格版式作基底与审查）：")
    for w in rem_results:
        if w.get("ok"):
            summary_md.append(f"  - `{w['id']}`: {w['start_sec']}s–{w['end_sec']}s（第 {w['start_pos']}–{w['end_pos']} 页），文件 `{w['video_path']}`")
    summary_md.append(f"- **EffectCraft 柔光叠加**：放在高潮页时间窗内单次平滑进出（首尾 alpha=0），不由 builder 叠加。")
    summary_md.append("- **防频闪铁律**：切镜首帧标题/卡片/要点/配图/徽章 opacity 必须为 1，禁止整组从透明慢淡入、禁止数字从 0 滚动。")
    (pdir / "build" / "COLLAB_ASSETS.md").write_text("\n".join(summary_md), encoding="utf-8")
    print(f"[reelmimic-collab] prepare done in {manifest['elapsed_prepare_sec']}s -> build/collab_tool_manifest.json", flush=True)
    return manifest


def run_assemble(pdir: Path, force: bool = False) -> dict:
    timeline = load_json(pdir / "inputs" / "timeline.json", {}) or {}
    fps = int(timeline.get("fps") or 30)
    total = float(timeline.get("total") or 0)
    total_frames = max(1, int(round(total * fps)))
    W = int(timeline.get("width") or 1920)
    H = int(timeline.get("height") or 1080)

    out_mp4 = pdir / "out" / "video.mp4"
    marker_path = pdir / "build" / ".collab_assembled.json"
    old_marker = load_json(marker_path, {}) or {}
    if not force and out_mp4.exists() and old_marker:
        st = out_mp4.stat()
        if st.st_mtime_ns == old_marker.get("video_mtime_ns") and st.st_size == old_marker.get("video_size"):
            print("[reelmimic-collab] assemble 幂等命中：out/video.mp4 已是拼装后版本，跳过重编码", flush=True)
            return {"ok": True, "skipped": True, "video": str(out_mp4)}

    hf_base = pdir / "out" / "hf_base.mp4"
    if not hf_base.exists() or hf_base.stat().st_size < 10000:
        if out_mp4.exists() and out_mp4.stat().st_size > 10000:
            shutil.copy2(out_mp4, hf_base)
        else:
            raise RuntimeError(f"找不到 HF 基底 {hf_base} 或 {out_mp4}，无法组装")

    manifest = load_json(pdir / "build" / "collab_tool_manifest.json", {}) or {}
    ffmpeg, ffprobe, _, _ = runtime_paths()

    valid_rem = []
    for w in manifest.get("remotion_windows") or []:
        vp = Path(w.get("video_path") or "")
        if w.get("ok") and vp.exists() and vp.stat().st_size > 10000:
            try:
                dur = probe_duration(ffprobe, vp)
                exp = (int(w["end_frame"]) - int(w["start_frame"])) / fps
                if abs(dur - exp) <= 0.45:
                    valid_rem.append(w)
            except Exception:
                pass
    valid_fx = [o for o in (manifest.get("effectcraft_overlays") or []) if o.get("ok") and Path(o.get("seq_dir", "")).is_dir()][:1]

    tmp_out = pdir / "out" / "_collab_video_tmp.mp4"
    cmd = build_assembly_cmd(ffmpeg, str(hf_base), valid_rem, valid_fx, str(tmp_out), fps, W, H, total_frames)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not tmp_out.exists():
        raise RuntimeError(f"FFmpeg 五工具拼装失败：{(r.stderr or '')[-500:]}")
    try:
        os.replace(tmp_out, out_mp4)
    except OSError:
        shutil.move(str(tmp_out), str(out_mp4))

    dur = probe_duration(ffprobe, out_mp4)
    st = out_mp4.stat()
    write_json(marker_path, {"video_mtime_ns": st.st_mtime_ns, "video_size": st.st_size, "duration": dur,
                             "remotion_segments": len(valid_rem), "effectcraft_overlays": len(valid_fx)})
    report = {
        "ok": True, "pipeline": "reelmimic_native_five_tool_collab", "video": str(out_mp4),
        "duration": round(dur, 4), "expected_total": total, "fps": fps,
        "remotion_segments_in_final": len(valid_rem), "effectcraft_overlays_in_final": len(valid_fx),
        "tools_in_manifest": manifest.get("tools", {}),
    }
    write_json(pdir / "out" / "collab_report.json", report)
    print(f"[reelmimic-collab] assemble ok: dur={dur:.3f}s (target {total:.3f}s), rem={len(valid_rem)}, fx={len(valid_fx)}", flush=True)
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "assemble"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    pdir = resolve_pdir(args.project)
    if not pdir.is_dir():
        print(json.dumps({"ok": False, "error": f"项目目录不存在：{pdir}"}, ensure_ascii=False))
        return 2
    try:
        res = run_prepare(pdir) if args.cmd == "prepare" else run_assemble(pdir, force=args.force)
        print(json.dumps({"ok": True, "result_summary": str(res.get("ok", True)), "video": res.get("video")}, ensure_ascii=False))
        return 0
    except Exception as e:
        print(f"[reelmimic-collab] ERROR: {cr.unwrap_err(e)}", file=sys.stderr, flush=True)
        print(json.dumps({"ok": False, "error": cr.unwrap_err(e)[:600]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())

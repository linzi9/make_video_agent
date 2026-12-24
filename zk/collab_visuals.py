"""C 线：多 MCP + 技能协同的画面生产（破除单一 HyperFrames 硬编码路由）。

分工与协同方式（五个 MCP 全部真实产出并进入最终画面，技能 SKILL.md 参与规划提示词与工具配方）：
1. PhotoCraft MCP：对 AI 插画 / 新闻原图做亮度对比调色 + 锐化精修，导出精修 PNG，供 HyperFrames 卡片与 Remotion 合成共用；
2. VectorCraft MCP：绘制矢量徽章 / 印章 / 星标，fitToArt 紧边后导出透明 PNG（同时保留轮廓化 SVG），嵌入 HF 与 Remotion 画面；
3. EffectCraft MCP：用 AE 式关键帧合成透明背景几何动效叠加层（动感色条、扫光带、漂浮方块），按时间点透明叠在成片上；
4. Remotion MCP：渲染指定重点数据镜头段为 1080p/30fps MP4（独立 public_dir 避免拷贝 450MB 默认目录、--props 走 JSON 文件避免 Windows 引号问题）；
5. HyperFrames MCP：渲染覆盖完整时间轴的主信息图工程（嵌入 PhotoCraft 精修图与 VectorCraft 徽章），作为基底画面；
最后用 FFmpeg 按精确帧号切片拼接 Remotion 段并叠合 EffectCraft RGBA 序列，输出与 timeline.total 严格对齐的无声画面成片，
交给现有 s6_render（B 线分支）混合锁定配音、原创 BGM 与 ASS 硬字幕。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .util import StageError, extract_json, llm_complete, run_cmd

MAIN_SKILLS = ("photocraft", "vectorcraft", "effectcraft", "remotion-local-mcp", "hyperframes-mcp")
SUPPORT_SKILLS = ("remotion-best-practices", "hyperframes-core", "hyperframes")
TOOL_NAMES = ("photocraft", "vectorcraft", "effectcraft", "remotion", "hyperframes")


def _load_session_client():
    zk_root = Path(__file__).resolve().parents[1]
    sc_path = zk_root / "mcp_servers" / "session_client.py"
    spec = importlib.util.spec_from_file_location("zk_session_client", str(sc_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zk_session_client"] = mod
    spec.loader.exec_module(mod)
    return mod


def _hex_rgb01(h: str, default: tuple[float, float, float] = (0.95, 0.38, 0.2)) -> list[float]:
    try:
        s = h.strip().lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        return [round(int(s[i:i + 2], 16) / 255.0, 4) for i in (0, 2, 4)]
    except Exception:
        return list(default)


# ---------------------------------------------------------------------------
# 纯函数：技能加载、计划生成、模板生成、FFmpeg 拼装命令（便于单元测试）
# ---------------------------------------------------------------------------

def load_skills_info(skills_dir: Path) -> tuple[str, list[dict]]:
    """读取 5 个工具技能 + 关键上游技能的 SKILL.md，产出规划提示词摘要与可核验的哈希记录。"""
    records: list[dict] = []
    digest_parts: list[str] = []
    for name in MAIN_SKILLS + SUPPORT_SKILLS:
        p = Path(skills_dir) / name / "SKILL.md"
        if p.is_file():
            txt = p.read_text(encoding="utf-8", errors="replace")
            rec = {"skill": name, "path": str(p), "loaded": True, "chars": len(txt),
                   "sha256": hashlib.sha256(txt.encode("utf-8")).hexdigest()}
            if name in MAIN_SKILLS:
                # 提取标题、工具清单、流程要点（去重压缩）
                lines = [ln.strip() for ln in txt.splitlines() if ln.strip().startswith(("#", "- `", "1.", "2.", "3.", "4."))]
                brief = "\n".join(lines)[:1600] if lines else txt[:1200]
                digest_parts.append(f"### 技能 {name}\n{brief}")
        else:
            rec = {"skill": name, "path": str(p), "loaded": False, "chars": 0}
            if name in MAIN_SKILLS:
                digest_parts.append(f"### 技能 {name}（未找到 SKILL.md，按通用 MCP 工具规范调用）")
        records.append(rec)
    return "\n\n".join(digest_parts), records


def _page_frame_ranges(slides: list[dict], fps: int, total_frames: int) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for i, s in enumerate(slides):
        a = max(0, round(float(s.get("start", 0)) * fps))
        b = min(total_frames, round(float(s.get("end", float(s.get("start", 0)) + float(s.get("dur", 1)))) * fps))
        b = max(a, b)
        ranges.append((a, b))
    if ranges:
        ranges[-1] = (ranges[-1][0], total_frames)
    return ranges


def _clean_groups(raw_groups: Any, n: int, fps: int, total_frames: int) -> list[tuple[int, int]]:
    """把 1-based 闭区间页码组 [s, e] 规范化：非空、不重叠、页数占比合理，返回有序 (s_idx0, e_idx0) 半开区间。"""
    if not isinstance(raw_groups, list) or not raw_groups:
        return []
    spans: list[tuple[int, int]] = []
    for item in raw_groups:
        if isinstance(item, (list, tuple)) and len(item) == 2 and all(isinstance(x, (int, float)) for x in item):
            s, e = int(item[0]), int(item[1])
        elif isinstance(item, dict) and "start" in item and "end" in item:
            s, e = int(item["start"]), int(item["end"])
        else:
            continue
        if s > e:
            s, e = e, s
        s0, e0 = max(0, s - 1), min(n, e)
        if s0 < e0:
            spans.append((s0, e0))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for s0, e0 in spans:
        if not merged or s0 >= merged[-1][1]:
            merged.append((s0, e0))
    max_pages = max(1, int(n * 0.6))
    out: list[tuple[int, int]] = []
    used = 0
    for s0, e0 in merged:
        if used + (e0 - s0) > max_pages:
            continue
        out.append((s0, e0))
        used += (e0 - s0)
    return out


def choose_remotion_windows(slides: list[dict], specs: list[dict], fps: int,
                            max_blocks: int = 1, share: float = 0.28,
                            llm_groups: Any = None) -> list[dict]:
    """选出 Remotion 负责的时间窗口（帧区间）。即使 LLM 不给建议也有确定性兜底，保证 Remotion 一定分到画面。"""
    n = len(slides)
    if n == 0:
        return []
    total_frames = max(1, round(float(slides[-1].get("end", 1)) * fps))
    ranges = _page_frame_ranges(slides, fps, total_frames)

    groups = _clean_groups(llm_groups, n, fps, total_frames)[:max(1, max_blocks)]
    if not groups:
        # 兜底：选有 stat 或数字密度最高的页作为锚点，扩展为连续页块
        target_pages = max(1, round(n * share))
        if n > 1:
            target_pages = min(target_pages, max(1, n - 1))
        scores = []
        for i, sp in enumerate(specs):
            st = str(sp.get("stat") or "")
            narr = str(slides[i].get("narration") or "")
            digits = len(re.findall(r"\d", narr))
            scores.append((3 if st else 0) + digits + (0.3 if 0 < i < n - 1 else 0))
        anchor = max(range(n), key=lambda i: scores[i])
        start = max(0, min(anchor - (target_pages // 2), n - target_pages))
        groups = [(start, start + target_pages)]

    windows: list[dict] = []
    for k, (s0, e0) in enumerate(groups[:max(1, max_blocks)]):
        if s0 == 0 and e0 == n and n > 1:
            # 极端兜底组不要把全部页面都拿走，缩成中间一块
            e0 = max(1, min(n - 1, s0 + target_len(n, share)))
        a, _ = ranges[s0]
        _, b = ranges[e0 - 1]
        if a >= b and n > 1:
            a, b = ranges[s0]
            b = ranges[min(n - 1, e0 - 1)][1]
        if b > a:
            windows.append({"id": f"rm{k}", "start_frame": int(a), "end_frame": int(b),
                            "page_start_index": s0 + 1, "page_end_index": e0})
    if not windows and n >= 1:
        # 单页时仍给 Remotion 中间一段连续画面窗口
        a, b = ranges[0]
        span = b - a
        a2 = a + int(span * 0.2)
        b2 = a + int(span * 0.75)
        if b2 > a2:
            windows.append({"id": "rm0", "start_frame": int(a2), "end_frame": int(b2),
                            "page_start_index": 1, "page_end_index": n})
    return windows


def target_len(n: int, share: float) -> int:
    return max(1, min(max(1, n - 1), round(n * share)))


def build_remotion_props(window: dict, timeline: dict, specs: list[dict], fps: int,
                         page_images: dict[int, str], badge_file: str, style: dict, tag: str) -> dict:
    """为 Remotion 窗口构造 props：pages 的 frames 之和严格等于 end_frame - start_frame。"""
    a, b = int(window["start_frame"]), int(window["end_frame"])
    span = b - a
    slides = timeline["slides"]
    ranges = _page_frame_ranges(slides, fps, round(float(timeline["total"]) * fps))
    pages: list[dict] = []
    overlaps: list[tuple[int, int, int]] = []
    for idx0 in range(len(slides)):
        ra, rb = ranges[idx0]
        lo, hi = max(a, ra), min(b, rb)
        if hi > lo:
            overlaps.append((idx0 + 1, lo - a, hi - a))
    # 若窗口恰好落在单页内部（单页兜底），用该页做一次展示
    if not overlaps:
        overlaps = [(int(window.get("page_start_index") or 1), 0, span)]

    used = 0
    for k, (sidx, rel_a, rel_b) in enumerate(overlaps):
        end_rel = rel_b if k < len(overlaps) - 1 else span
        start_rel = rel_a if k == 0 else used
        if end_rel <= start_rel:
            end_rel = min(span, start_rel + 1)
        fcount = max(1, end_rel - start_rel)
        used += fcount
        pages.append({"index": sidx, "heading": specs[sidx - 1]["heading"],
                      "stat": specs[sidx - 1].get("stat") or "", "unit": specs[sidx - 1].get("unit") or "",
                      "points": specs[sidx - 1].get("points") or [], "frames": fcount})
    # 修正最后一页 frames 使总和严格等于 span（防止 rounding 累计偏差导致成片超帧/少帧）
    diff = span - sum(p["frames"] for p in pages)
    pages[-1]["frames"] = max(1, pages[-1]["frames"] + diff)
    # 若最后一页因最小 1 帧限制仍差值，平摊修正前面页
    diff2 = span - sum(p["frames"] for p in pages)
    j = 0
    while diff2 != 0 and j < 200:
        for p in pages:
            if diff2 == 0:
                break
            if diff2 > 0:
                p["frames"] += 1
                diff2 -= 1
            elif p["frames"] > 1:
                p["frames"] -= 1
                diff2 += 1
        j += 1

    out_pages = []
    for p in pages:
        img = page_images.get(int(p["index"]), "")
        item = dict(p)
        if img:
            item["imageFile"] = Path(img).name
        if badge_file:
            item["badgeFile"] = Path(badge_file).name
        out_pages.append(item)
    return {
        "pages": out_pages,
        "fps": fps,
        "width": 1920,
        "height": 1080,
        "tag": tag,
        "bg": style.get("bg", "#141824"),
        "cardBg": style.get("card", "#1F2638"),
        "ink": style.get("ink", "#F5F7FA"),
        "accent": style.get("accent", "#F26039"),
        "accent2": style.get("accent2", "#2CD9EC"),
    }


def plan_collaboration(ctx, timeline: dict, specs: list[dict], fps: int, settings: dict,
                       skill_digest: str) -> dict:
    """融合技能摘要的 LLM 分工建议与确定性兜底，保证五个工具都有非空任务。"""
    slides = timeline["slides"]
    n = len(slides)
    total_frames = max(1, round(float(timeline["total"]) * fps))
    max_blocks = max(1, int(settings.get("remotion_blocks", 1)))
    share = float(settings.get("remotion_share", 0.28))
    overlay_count = max(1, int(settings.get("overlay_count", 3)))
    badge_count = max(3, min(4, int(settings.get("badge_count", 3))))

    llm_groups = None
    overlay_pages: list[int] = []
    badge_labels: list[str] = []
    planner = "rule_fallback"

    if settings.get("llm_plan", True):
        compact = "\n".join(
            f"[{i + 1}] stat={specs[i].get('stat') or '-'} heading={specs[i].get('heading')} narration={slides[i].get('narration', '')[:40]}"
            for i in range(n)
        )
        prompt = (
            "你是短视频多引擎协同导演。下面 5 个工具技能将同时参与本片画面生产，请按它们各自擅长领域分工：\n"
            "- PhotoCraft：精修图片调色锐化（所有引擎共用其精修结果）\n"
            "- VectorCraft：绘制徽章/印章矢量图嵌入卡片\n"
            "- EffectCraft：几何动效叠加层（动感色条/扫光）\n"
            "- Remotion：重点数据/数字页整屏 React 动效段\n"
            "- HyperFrames：其余信息图卡片主时间轴\n\n"
            f"工具技能要点摘要：\n{skill_digest[:4500]}\n\n"
            f"全片共 {n} 页，时长 {timeline['total']} 秒。台词与卡片标题：\n{compact}\n\n"
            "只输出 JSON（不要解释）："
            f"{{\"remotion_groups\": [[起始页码,结束页码]]（1-based 闭区间，最多 {max_blocks} 组、总页数不超过 {max(1, int(n * 0.55))} 页，选数据/冲击最强的页）, "
            f"\"overlay_pages\": [页码...]（选 {overlay_count} 个高潮/转折页叠加动效层）, "
            f"\"badge_labels\": [\"短标签\",...]（{badge_count} 个 2-5 字徽章短词，如 核心、焦点、趋势）}}"
        )
        try:
            raw = llm_complete(ctx.cfg, [{"role": "user", "content": prompt}], max_tokens=1200, timeout=60, temperature=0.2)
            data = extract_json(raw)
            if isinstance(data, dict):
                llm_groups = data.get("remotion_groups")
                op = data.get("overlay_pages")
                if isinstance(op, list):
                    overlay_pages = [int(x) for x in op if isinstance(x, (int, float)) and 1 <= int(x) <= n]
                bl = data.get("badge_labels")
                if isinstance(bl, list):
                    badge_labels = [str(x).strip()[:6] for x in bl if str(x).strip()][:badge_count]
                if llm_groups or overlay_pages or badge_labels:
                    planner = "llm_with_skills"
        except Exception as e:
            print(f"[collab] LLM 分工规划未成功，走规则兜底：{str(e)[:160]}", flush=True)

    windows = choose_remotion_windows(slides, specs, fps, max_blocks=max_blocks, share=share, llm_groups=llm_groups)

    # EffectCraft 叠加时间点（帧号）：默认挑有 stat 的页或均匀分布的页
    if not overlay_pages:
        scored = sorted(range(n), key=lambda i: (0 if specs[i].get("stat") else 1, i % max(1, n // max(1, overlay_count)), i))
        chosen: list[int] = []
        for i in scored:
            if all(abs(i - c) >= max(1, n // (overlay_count + 1)) for c in chosen) or len(scored) <= overlay_count:
                chosen.append(i)
            if len(chosen) >= min(overlay_count, n):
                break
        overlay_pages = sorted(chosen)[:overlay_count] if chosen else [1]
    overlay_pages = sorted(set(p for p in overlay_pages if 1 <= p <= n))[:max(overlay_count, 1)]
    overlays = []
    dur_f = max(15, round(1.8 * fps))
    for k, pno in enumerate(overlay_pages):
        st = float(slides[pno - 1].get("start", 0))
        sf = min(max(0, total_frames - dur_f), max(0, round((st + 0.35) * fps)))
        overlays.append({"id": f"fx{k}", "page": pno, "start_frame": int(sf), "frames": int(dur_f)})

    defaults = [("pill", str(ctx.job["params"].get("title_tag") or ctx.cfg["visuals"].get("title_tag", "科技前沿"))[:6]),
                ("stamp", "重点"), ("pill", "趋势"), ("pill", "关键")]
    badge_specs = []
    for k in range(badge_count):
        kind, text = defaults[k % len(defaults)]
        if k < len(badge_labels) and badge_labels[k]:
            text = badge_labels[k]
        badge_specs.append({"id": f"badge{k}", "kind": kind, "text": text})

    return {"planner": planner, "remotion_windows": windows, "overlays": overlays,
            "badges": badge_specs, "overlay_pages": overlay_pages}


def find_gsap_js(zk_root: Path) -> Path | None:
    candidates = [
        zk_root / "reelmimic" / "node_modules" / "gsap" / "dist" / "gsap.min.js",
    ]
    projects_dir = zk_root / "reelmimic" / "projects"
    if projects_dir.is_dir():
        candidates.extend(sorted(projects_dir.glob("*/build/assets/gsap.min.js"), key=lambda p: p.stat().st_mtime, reverse=True)[:10])
    for parent in [zk_root.parent, zk_root]:
        if parent.is_dir():
            for rt in parent.glob("hyperframes-runtime*/node_modules/gsap/dist/gsap.min.js"):
                candidates.append(rt)
    for c in candidates:
        if c and c.is_file() and c.stat().st_size > 10000:
            return c
    return None


def write_hf_project(hf_dir: Path, timeline: dict, specs: list[dict], style: dict, fps: int,
                     width: int, height: int, title_tag: str, page_images: dict[int, str],
                     badge_pngs: list[str], gsap_src: Path) -> None:
    """按官方 HF 技能契约生成完整时间轴工程（data-* 时长属性 + 本地 gsap + window.__timelines 注册）。"""
    comp_dir = hf_dir / "compositions"
    assets_dir = hf_dir / "assets" / "collab"
    comp_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(gsap_src, hf_dir / "assets" / "gsap.min.js")

    bg = html.escape(str(style.get("bg", "#141824")))
    card = html.escape(str(style.get("card", "#1F2638")))
    ink = html.escape(str(style.get("ink", "#F5F7FA")))
    sub = html.escape(str(style.get("sub", "#9AA5B8")))
    accent = html.escape(str(style.get("accent", "#F26039")))
    accent2 = html.escape(str(style.get("accent2", "#2CD9EC")))
    safe_tag = html.escape(str(title_tag)[:10])

    # 把本地图片复制到 HF 工程内部（避免跨目录 src 失效）
    local_img: dict[int, str] = {}
    for idx, src in page_images.items():
        if src and Path(src).is_file():
            dst = assets_dir / f"pc_{idx}.png"
            shutil.copy2(src, dst)
            local_img[int(idx)] = f"assets/collab/{dst.name}"

    local_badges: list[str] = []
    for k, src in enumerate(badge_pngs):
        if src and Path(src).is_file():
            dst = assets_dir / f"badge_{k}.png"
            shutil.copy2(src, dst)
            local_badges.append(f"assets/collab/{dst.name}")

    slots = []
    total = float(timeline["total"])
    slides = timeline["slides"]
    for i, s in enumerate(slides, 1):
        st = float(s.get("start", 0))
        dur = max(0.2, float(s.get("end", st + s.get("dur", 1))) - st)
        sid = f"S{i}"
        slots.append(
            f'<div id="slot-{sid}" data-composition-id="{sid}" data-composition-src="compositions/{sid}.html" '
            f'data-start="{st:.4f}" data-duration="{dur:.4f}" data-track-index="{i}" data-width="{width}" data-height="{height}"></div>'
        )

        spec = specs[i - 1]
        heading = html.escape(spec.get("heading") or "核心要点")
        chars_html = "".join(f'<span class="ch">{html.escape(ch)}</span>' for ch in heading)
        stat = html.escape(spec.get("stat") or "")
        unit = html.escape(spec.get("unit") or "")
        stat_html = (
            f'<div class="stat"><span class="num" data-target="{html.escape(stat)}">{stat}</span>'
            f'<span class="unit">{unit}</span></div>' if stat else ""
        )
        pts_html = "".join(
            f'<div class="pt"><span class="pn">0{k}</span><span class="ptx">{html.escape(str(p))}</span></div>'
            for k, p in enumerate((spec.get("points") or [])[:3], 1)
        )
        badge_rel = local_badges[(i - 1) % len(local_badges)] if local_badges else ""
        badge_html = f'<img class="badge" src="{badge_rel}" />' if badge_rel else ""
        img_rel = local_img.get(i)
        img_html = (
            f'<div class="imgcard"><img src="{img_rel}" /></div>' if img_rel else ""
        )
        has_img_cls = " with-img" if img_html else ""

        hf_html = f'''<!doctype html>
<html><head><meta charset="UTF-8"></head><body>
<template>
<style>
  @font-face {{ font-family: 'Noto Sans SC'; src: local('Noto Sans SC'), local('Noto Sans SC Regular'); }}
  @font-face {{ font-family: 'Microsoft YaHei'; src: local('Microsoft YaHei'); }}
  #{sid}-root {{ position: absolute; left: 0; top: 0; width: {width}px; height: {height}px; overflow: hidden; background: {bg}; color: {ink}; font-family: 'Noto Sans SC', 'Microsoft YaHei', sans-serif; font-weight: 900; }}
  #{sid}-root .grid {{ position: absolute; left: 0; top: 0; width: 100%; height: 100%; background-image: linear-gradient(rgba(128,128,128,0.08) 1px, transparent 1px), linear-gradient(90deg, rgba(128,128,128,0.08) 1px, transparent 1px); background-size: 80px 80px; }}
  #{sid}-root .glow {{ position: absolute; right: -120px; top: -180px; width: 760px; height: 760px; border-radius: 50%; background: radial-gradient(circle, {accent}22 0%, transparent 68%); }}
  #{sid}-root .kicker {{ position: absolute; left: 96px; top: 70px; font-size: 32px; color: {accent}; letter-spacing: 2px; border-left: 10px solid {accent}; padding-left: 20px; }}
  #{sid}-root .badge {{ position: absolute; right: 100px; top: 52px; height: 96px; object-fit: contain; }}
  #{sid}-root .rule {{ position: absolute; left: 96px; top: 138px; width: 1728px; height: 4px; background: rgba(128,128,128,0.2); }}
  #{sid}-root .rulefill {{ width: 100%; height: 100%; background: {accent}; transform-origin: left center; }}
  #{sid}-root .main {{ position: absolute; left: 104px; top: 186px; width: {1020 if img_html else 1680}px; }}
  #{sid}-root .h1 {{ font-size: {76 if len(heading) <= 12 else 64}px; line-height: 1.2; letter-spacing: 1px; }}
  #{sid}-root .h1 .ch {{ display: inline-block; }}
  #{sid}-root .stat {{ margin-top: 28px; display: inline-flex; align-items: baseline; background: {card}; border-left: 12px solid {accent}; border-radius: 22px; padding: 22px 42px; }}
  #{sid}-root .stat .num {{ font-size: 136px; line-height: 1; color: {accent}; font-variant-numeric: tabular-nums; }}
  #{sid}-root .stat .unit {{ font-size: 48px; margin-left: 18px; color: {ink}; }}
  #{sid}-root .pts {{ margin-top: {28 if stat else 48}px; display: flex; flex-direction: column; gap: 20px; }}
  #{sid}-root .pt {{ display: flex; align-items: center; background: {card}; border-radius: 18px; padding: 20px 30px; box-shadow: 0 14px 34px rgba(0,0,0,0.12); }}
  #{sid}-root .pn {{ font-size: 28px; color: {accent2}; margin-right: 24px; min-width: 48px; }}
  #{sid}-root .ptx {{ font-size: 38px; font-weight: 700; line-height: 1.3; }}
  #{sid}-root .imgcard {{ position: absolute; right: 104px; top: 206px; width: 620px; height: 480px; border-radius: 26px; overflow: hidden; border: 4px solid {accent}; box-shadow: 0 28px 70px rgba(0,0,0,0.35); }}
  #{sid}-root .imgcard img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
  #{sid}-root .bottomline {{ position: absolute; left: 96px; top: 822px; height: 4px; width: 400px; background: linear-gradient(90deg, {accent}, {accent2}); opacity: 0.65; }}
</style>
<div id="{sid}-root" data-composition-id="{sid}" data-width="{width}" data-height="{height}">
  <div class="grid"></div><div class="glow"></div>
  <div class="kicker">{safe_tag}</div>
  {badge_html}
  <div class="rule"><div class="rulefill"></div></div>
  <div class="main{has_img_cls}">
    <div class="h1">{chars_html}</div>
    {stat_html}
    <div class="pts">{pts_html}</div>
  </div>
  {img_html}
  <div class="bottomline"></div>
</div>
<script>
(function () {{
  var DUR = {dur:.4f}, R = '#{sid}-root ';
  var tl = gsap.timeline({{ paused: true }});
  tl.to({{}}, {{ duration: DUR }}, 0);
  tl.fromTo(R + '.kicker', {{ x: -60, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.4, ease: 'power3.out' }}, 0);
  tl.fromTo(R + '.badge', {{ y: -24, opacity: 0, scale: 0.8 }}, {{ y: 0, opacity: 1, scale: 1, duration: 0.45, ease: 'back.out(1.6)' }}, 0.08);
  tl.fromTo(R + '.h1 .ch', {{ y: 44, opacity: 0 }}, {{ y: 0, opacity: 1, duration: 0.42, stagger: 0.025, ease: 'power3.out' }}, 0.12);
  if (document.querySelector('{sid}-root .stat')) {{
    tl.fromTo(R + '.stat', {{ scale: 0.85, opacity: 0 }}, {{ scale: 1, opacity: 1, duration: 0.45, ease: 'back.out(1.5)' }}, 0.5);
  }}
  tl.fromTo(R + '.pt', {{ x: -60, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.4, stagger: 0.14, ease: 'power3.out' }}, 0.65);
  if (document.querySelector('{sid}-root .imgcard')) {{
    tl.fromTo(R + '.imgcard', {{ x: 90, opacity: 0 }}, {{ x: 0, opacity: 1, duration: 0.5, ease: 'power3.out' }}, 0.25);
    tl.to(R + '.imgcard img', {{ scale: 1.05, duration: Math.max(1, DUR - 0.6), ease: 'sine.inOut' }}, 0.5);
  }}
  tl.fromTo(R + '.rulefill', {{ scaleX: 0 }}, {{ scaleX: 1, duration: Math.max(0.5, DUR - 0.2), ease: 'none' }}, 0.1);
  window.__timelines = window.__timelines || {{}};
  window.__timelines['{sid}'] = tl;
}})();
</script>
</template>
</body></html>
'''
        (comp_dir / f"{sid}.html").write_text(hf_html, encoding="utf-8")

    index_html = f'''<!doctype html>
<html><head><meta charset="UTF-8"><style>@font-face {{ font-family: 'Noto Sans SC'; src: local('Noto Sans SC'), local('Noto Sans SC Regular'); }} @font-face {{ font-family: 'Microsoft YaHei'; src: local('Microsoft YaHei'); }}</style></head>
<body style="margin:0;background:{bg}">
<div id="main-root" data-composition-id="main" data-width="{width}" data-height="{height}" data-duration="{total:.4f}" style="position:relative;width:{width}px;height:{height}px;overflow:hidden">
{chr(10).join(slots)}
</div>
<script src="assets/gsap.min.js"></script>
<script>
window.__timelines = window.__timelines || {{}};
var mainTl = gsap.timeline({{ paused: true }});
mainTl.to({{}}, {{ duration: {total:.4f} }}, 0);
window.__timelines["main"] = mainTl;
</script>
</body></html>
'''
    (hf_dir / "index.html").write_text(index_html, encoding="utf-8")


def _seg_bounds(seg: dict) -> tuple[int, int]:
    """兼容扁平段结构或 do_rem 返回的 {window: {...}, video_path: ...} 嵌套结构。"""
    win = seg.get("window") if isinstance(seg.get("window"), dict) else {}
    a = seg.get("start_frame", win.get("start_frame"))
    b = seg.get("end_frame", win.get("end_frame"))
    if a is None or b is None:
        raise KeyError(f"Remotion 段缺少 start_frame/end_frame：keys={list(seg.keys())}")
    return int(a), int(b)


def build_ffmpeg_assembly_command(ffmpeg: str, hf_master: str, rem_segments: list[dict],
                                  overlays: list[dict], out_path: str, fps: int, width: int,
                                  height: int, total_frames: int, preset: str = "fast", crf: int = 18) -> list[str]:
    """按精确帧号拼接 HF 段与 Remotion 段，并叠加 EffectCraft RGBA 帧序列（帧号 enable 避免秒数舍入跳帧）。"""
    norm_rm = []
    for s in rem_segments:
        a0, b0 = _seg_bounds(s)
        if b0 > a0:
            norm_rm.append({**s, "start_frame": a0, "end_frame": b0})
    rm = sorted(norm_rm, key=lambda s: int(s["start_frame"]))
    # 去重重叠
    clean_rm: list[dict] = []
    cursor = 0
    for seg in rm:
        a, b = max(0, int(seg["start_frame"])), min(total_frames, int(seg["end_frame"]))
        if a < cursor:
            a = cursor
        if b > a:
            clean_rm.append({**seg, "start_frame": a, "end_frame": b})
            cursor = b

    parts: list[tuple[str, int, int, str]] = []
    cur = 0
    for seg in clean_rm:
        if seg["start_frame"] > cur:
            parts.append(("hf", cur, seg["start_frame"], ""))
        parts.append(("rm", seg["start_frame"], seg["end_frame"], seg["video_path"]))
        cur = seg["end_frame"]
    if cur < total_frames:
        parts.append(("hf", cur, total_frames, ""))
    if not parts:
        parts = [("hf", 0, total_frames, "")]

    cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", hf_master]
    hf_in = 0
    # 为每个不同 Remotion 视频路径分配独立 input，避免同路径被重复 -i
    path_to_input: dict[str, int] = {}
    next_in = 1
    for p in parts:
        if p[0] == "rm" and p[3] not in path_to_input:
            path_to_input[p[3]] = next_in
            next_in += 1
    for vp, idx in sorted(path_to_input.items(), key=lambda kv: kv[1]):
        cmd += ["-i", vp]

    # EffectCraft 图像序列输入
    ov_input_base = next_in
    for ov in sorted(overlays, key=lambda o: int(o["start_frame"])):
        cmd += ["-framerate", str(fps), "-start_number", "0", "-i", str(Path(ov["seq_dir"]) / "frame_%04d.png")]

    lines: list[str] = []
    seg_labels: list[str] = []
    scale_s = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}"
    for k, (kind, a, b, vp) in enumerate(parts):
        nfr = b - a
        if kind == "hf":
            lines.append(f"[{hf_in}:v]{scale_s},trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS[v{k}]")
        else:
            idx = path_to_input[vp]
            lines.append(f"[{idx}:v]{scale_s},trim=start_frame=0:end_frame={nfr},setpts=PTS-STARTPTS[v{k}]")
        seg_labels.append(f"[v{k}]")

    if len(seg_labels) == 1:
        lines.append(f"{seg_labels[0]}null[base0]")
    else:
        lines.append("".join(seg_labels) + f"concat=n={len(seg_labels)}:v=1:a=0[base0]")

    cur_label = "base0"
    valid_ov = [o for o in sorted(overlays, key=lambda o: int(o["start_frame"]))
                if int(o["start_frame"]) + int(o["frames"]) <= total_frames + fps]
    for j, ov in enumerate(valid_ov):
        inp = ov_input_base + j
        s_frame = int(ov["start_frame"])
        e_frame = s_frame + int(ov["frames"])
        next_l = f"fx{j}"
        lines.append(f"[{inp}:v]format=rgba,setpts=PTS-STARTPTS+{s_frame}/{fps}/TB[ov{j}]")
        lines.append(f"[{cur_label}][ov{j}]overlay=x=0:y=0:format=auto:eof_action=pass:repeatlast=0:enable='between(n,{s_frame},{e_frame - 1})'[{next_l}]")
        cur_label = next_l

    lines.append(f"[{cur_label}]format=yuv420p,trim=end_frame={total_frames},setpts=PTS-STARTPTS[vout]")
    fc = ";".join(lines)
    cmd += [
        "-filter_complex", fc, "-map", "[vout]", "-an",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-r", str(fps), "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_path),
    ]
    return cmd


# ---------------------------------------------------------------------------
# MCP 工作流（在各自持久 stdio 会话内运行）
# ---------------------------------------------------------------------------

def _mcp_env(ctx, sc) -> dict:
    ffmpeg = str(ctx.cfg["paths"]["ffmpeg"])
    ffprobe = str(ctx.cfg["paths"]["ffprobe"])
    ff_dir = str(Path(ffmpeg).parent)
    return {
        "ZONGKONG_ROOT": str(ctx.cfg["zk_root"]),
        "FFPROBE": ffprobe,
        "FFMPEG": ffmpeg,
        "PATH": ff_dir + os.pathsep + os.environ.get("PATH", ""),
        "PRODUCER_HEADLESS_SHELL_PATH": os.environ.get("PRODUCER_HEADLESS_SHELL_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    }


async def _photocraft_workflow(sc, jobs: list[dict], recorder, common):
    async def wf(session, rec):
        results = []
        for job in jobs:
            dst = Path(job["dst"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            entry = {"slide_index": job["slide_index"], "src": job["src"], "dst": str(dst), "ok": False}
            try:
                ok1, p1 = await sc.call_mcp_tool(session, "photocraft", "doc_open", {"path": sc.posix(job["src"])}, recorder=rec)
                idx = p1.get("index") if isinstance(p1, dict) and isinstance(p1.get("index"), int) else None
                ok2, _ = await sc.call_mcp_tool(session, "photocraft", "command_batch", {
                    "steps": [
                        {"id": "image.adjustments.brightnessContrast", "params": {"brightness": 10, "contrast": 14}},
                        {"id": "filter.sharpen.sharpen", "params": {}},
                    ], "stop_on_error": False,
                }, recorder=rec)
                dargs = {"path": sc.posix(dst), "format": "png"}
                if idx is not None:
                    dargs["index"] = idx
                ok3, _ = await sc.call_mcp_tool(session, "photocraft", "doc_export", dargs, recorder=rec)
                if dst.exists() and dst.stat().st_size > 0:
                    entry.update({"ok": True, "open_ok": ok1, "batch_ok": ok2, "export_ok": ok3})
            except Exception as e:
                entry["error"] = f"{type(e).__name__}: {e}"[:200]
            results.append(entry)
        return results

    rec_use = recorder or sc.CallRecorder()
    out, _ = await sc.run_in_session("photocraft", wf, recorder=rec_use, extra_env=common)
    return out, rec_use.summary_by_server()


async def _vector_badge_workflow(sc, spec: dict, out_png: Path, out_svg: Path, accent: str, accent2: str, common) -> dict:
    async def wf(session, rec):
        label = spec.get("text") or "重点"
        kind = spec.get("kind") or "pill"
        if kind == "stamp":
            await sc.call_mcp_tool(session, "vectorcraft", "draw_shape", {
                "shape": "star", "cx": 56, "cy": 56, "radius1": 50, "radius2": 23, "points": 5,
                "fill": accent2, "stroke": "none",
            }, recorder=rec)
            w = max(240, len(label) * 62 + 70)
            await sc.call_mcp_tool(session, "vectorcraft", "draw_shape", {
                "shape": "rectangle", "x": 118, "y": 12, "width": w, "height": 90, "radius": 18,
                "fill": "#1C2333", "stroke": accent, "strokeWidth": 3,
            }, recorder=rec)
            await sc.call_mcp_tool(session, "vectorcraft", "add_text", {
                "text": label, "x": 150, "y": 74, "size": 46, "font": "Noto Sans SC", "color": "#FFFFFF",
            }, recorder=rec)
        else:
            w = max(240, len(label) * 64 + 76)
            await sc.call_mcp_tool(session, "vectorcraft", "draw_shape", {
                "shape": "rectangle", "x": 8, "y": 10, "width": w, "height": 94, "radius": 20,
                "fill": accent, "stroke": "none",
            }, recorder=rec)
            await sc.call_mcp_tool(session, "vectorcraft", "add_text", {
                "text": label, "x": 40, "y": 76, "size": 48, "font": "Noto Sans SC", "color": "#FFFFFF",
            }, recorder=rec)

        ok_fit, _ = await sc.call_mcp_tool(session, "vectorcraft", "command_run", {
            "id": "artboard.fitToArt", "params": {},
        }, recorder=rec)
        ok_png, _ = await sc.call_mcp_tool(session, "vectorcraft", "export", {
            "path": sc.posix(out_png), "format": "png", "scale": 2, "options": {"useArtboards": True},
        }, recorder=rec)
        ok_svg, _ = await sc.call_mcp_tool(session, "vectorcraft", "export", {
            "path": sc.posix(out_svg), "format": "svg", "outlineText": True,
        }, recorder=rec)
        exists = out_png.exists() and out_png.stat().st_size > 0
        return {"id": spec["id"], "text": label, "kind": kind, "ok": bool(exists and ok_png),
                "png": str(out_png), "svg": str(out_svg) if out_svg.exists() else "",
                "fit_ok": ok_fit, "svg_ok": ok_svg, "file_ok": exists}

    rec = sc.CallRecorder()
    res, _ = await sc.run_in_session("vectorcraft", wf, recorder=rec, extra_env=common)
    return res, rec.summary_by_server()


async def _effectcraft_workflow(sc, overlays: list[dict], fps: int, work_dir: Path, accent: str, accent2: str, common) -> list[dict]:
    a_rgb = _hex_rgb01(accent)
    b_rgb = _hex_rgb01(accent2, (0.17, 0.85, 0.92))
    jobs = []
    for ov in overlays:
        seq_dir = work_dir / ov["id"]
        seq_dir.mkdir(parents=True, exist_ok=True)
        for old in seq_dir.glob("frame_*.png"):
            try:
                old.unlink()
            except OSError:
                pass
        jobs.append({**ov, "seq_dir": seq_dir})

    async def wf(session, rec):
        results = []
        for k, job in enumerate(jobs):
            n_frames = int(job["frames"])
            dur = max(0.5, n_frames / fps)
            comp_name = f"ZKFX_{k}_{int(time.time() * 1000)}"
            err_msg = ""
            try:
                ok_c, _ = await sc.call_mcp_tool(session, "effectcraft", "execute_command", {
                    "command": "comp.new",
                    "params": {"name": comp_name, "width": 1920, "height": 1080, "frameRate": fps, "duration": round(dur, 4), "open": True},
                }, recorder=rec, timeout=120)
            except Exception as ce:
                ok_c, err_msg = False, _unwrap_err(ce)[:200]
            # 纯几何动效层（不用中文字体，规避 EffectCraft 字形重叠；中文字交给 VectorCraft/HF/Remotion）
            code = f"""
var c = app.project.activeItem;
function hexA(a) {{ return a; }}
var bar1 = c.layers.addSolid({a_rgb!r}, 'fx_bar1', 960, 20, 1, {dur:.4f});
bar1.position.setValueAtTime(0, [-120, 88]);
bar1.position.setValueAtTime(0.42, [600, 88]);
bar1.opacity.setValueAtTime(0, 0); bar1.opacity.setValueAtTime(0.22, 95);
bar1.opacity.setValueAtTime({max(0.3, dur - 0.32):.4f}, 95); bar1.opacity.setValueAtTime({dur:.4f}, 0);

var bar2 = c.layers.addSolid({b_rgb!r}, 'fx_bar2', 640, 8, 1, {dur:.4f});
bar2.position.setValueAtTime(0.08, [40, 120]);
bar2.position.setValueAtTime(0.52, [420, 120]);
bar2.opacity.setValueAtTime(0.08, 0); bar2.opacity.setValueAtTime(0.3, 95);
bar2.opacity.setValueAtTime({max(0.3, dur - 0.3):.4f}, 95); bar2.opacity.setValueAtTime({dur:.4f}, 0);

var sweep = c.layers.addSolid([1, 1, 1], 'fx_sweep', 240, 660, 1, {dur:.4f});
sweep.rotation.value = 22;
sweep.opacity.setValueAtTime(0, 0); sweep.opacity.setValueAtTime(0.3, 14); sweep.opacity.setValueAtTime({max(0.4, dur - 0.3):.4f}, 14); sweep.opacity.setValueAtTime({dur:.4f}, 0);
sweep.position.setValueAtTime(0, [-260, 420]);
sweep.position.setValueAtTime({dur:.4f}, [2220, 420]);

for (var i = 0; i < 5; i++) {{
  var sq = c.layers.addSolid(i % 2 === 0 ? {a_rgb!r} : {b_rgb!r}, 'fx_sq_' + i, 30, 30, 1, {dur:.4f});
  var x0 = 1380 + i * 86;
  sq.position.setValueAtTime(0, [x0, 250 + (i % 2) * 26]);
  sq.position.setValueAtTime({dur:.4f}, [x0 + 40, 180 + (i % 2) * 26]);
  sq.opacity.setValueAtTime(0, 0); sq.opacity.setValueAtTime(0.3 + i * 0.04, 78);
  sq.opacity.setValueAtTime({max(0.3, dur - 0.3):.4f}, 78); sq.opacity.setValueAtTime({dur:.4f}, 0);
}}
c.numLayers
"""
            ok_s = False
            if ok_c:
                try:
                    ok_s, sp = await sc.call_mcp_tool(session, "effectcraft", "run_script", {"code": code, "name": f"fx_{k}"}, recorder=rec, timeout=120)
                    if not ok_s:
                        err_msg = (str(sp)[:180] if not isinstance(sp, dict) else str(sp.get("error") or sp.get("result") or sp))[:180]
                except Exception as se:
                    err_msg = _unwrap_err(se)[:200]
            ok_frames = 0
            if ok_c and ok_s:
                for f in range(n_frames):
                    fpath = job["seq_dir"] / f"frame_{f:04d}.png"
                    try:
                        ok_f, _ = await sc.call_mcp_tool(session, "effectcraft", "render_frame", {
                            "path": sc.posix(fpath), "time": round(f / fps, 6), "max_side": 0,
                            "transparent": True, "inline": False,
                        }, recorder=rec, timeout=120)
                        if ok_f and fpath.exists() and fpath.stat().st_size > 0:
                            ok_frames += 1
                    except Exception:
                        continue
            item = {
                "id": job["id"], "page": job.get("page"), "start_frame": job["start_frame"], "frames": n_frames,
                "seq_dir": str(job["seq_dir"]), "rendered_frames": ok_frames,
                "comp_ok": ok_c, "script_ok": ok_s,
                "ok": bool(ok_c and ok_s and ok_frames == n_frames and n_frames > 0),
            }
            if not item["ok"]:
                item["error"] = err_msg or f"rendered_frames={ok_frames}/{n_frames}"
            results.append(item)
        return results

    out, rec = await sc.run_in_session("effectcraft", wf, recorder=sc.CallRecorder(), extra_env=common)
    return out, rec.summary_by_server()


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def _unwrap_err(e: BaseException) -> str:
    """展开 anyio/MCP 的 ExceptionGroup 嵌套，返回具体底层异常信息。"""
    leaves: list[str] = []

    def walk(x: BaseException):
        subs = getattr(x, "exceptions", None)
        if subs:
            for s in subs:
                walk(s)
        else:
            leaves.append(f"{type(x).__name__}: {x}")

    walk(e)
    return "; ".join(leaves) or str(e)


def _run_one_shot_mcp(tool_server: str, tool_name: str, args: dict, extra_env: dict, timeout: float = 3600) -> tuple[bool, Any, dict]:
    sc = _load_session_client()

    async def go():
        async def wf(session, rec):
            return await sc.call_mcp_tool(session, tool_server, tool_name, args, recorder=rec, timeout=timeout)
        (ok, payload), rec = await sc.run_in_session(tool_server, wf, extra_env=extra_env, recorder=sc.CallRecorder())
        return ok, payload, {"server": tool_server, "tool": tool_name, "ok": ok,
                             "mcp_calls": len(rec.calls), "mcp_failed": sum(1 for c in rec.calls if not c.get("ok"))}

    return asyncio.run(go())


def _ffprobe_video(ffprobe_bin: str, video_path: Path) -> dict:
    import subprocess
    pr = subprocess.run([ffprobe_bin, "-v", "error", "-show_entries", "format=duration:stream=width,height,r_frame_rate,codec_name",
                         "-of", "json", str(video_path)], capture_output=True, text=True, timeout=60)
    data = json.loads(pr.stdout or "{}")
    st = (data.get("streams") or [{}])[0]
    dur = float((data.get("format") or {}).get("duration", 0) or 0)
    return {"width": st.get("width"), "height": st.get("height"), "r_frame_rate": st.get("r_frame_rate"),
            "codec_name": st.get("codec_name"), "duration_s": round(dur, 3)}


def run_collab_visuals(ctx, d: Path) -> dict:
    from .s5_visuals import build_asset_manifest, build_slide_specs, collect_slide_media, extract_style_profile

    sc = _load_session_client()
    vcfg = ctx.cfg["visuals"]
    cfg_paths = ctx.cfg["paths"]
    fps = int(ctx.cfg["video"]["fps"])
    W, H = int(ctx.cfg["video"]["width"]), int(ctx.cfg["video"]["height"])

    s4 = ctx.job["artifacts"]["s4_tts"]
    timeline = json.loads(Path(s4["timeline_json"]).read_text(encoding="utf-8"))
    req_info = ctx.job["params"].get("_resolved") or {}
    ref_local = req_info.get("reference_local") or ""
    total = float(timeline["total"])
    total_frames = max(1, round(total * fps))

    work = d / "collab"
    work.mkdir(parents=True, exist_ok=True)

    style = extract_style_profile(ctx, ref_local, d)
    (d / "style_profile.json").write_text(json.dumps(style, ensure_ascii=False, indent=2), encoding="utf-8")
    retry_round = int(ctx.job.get("retries") or 0)
    specs = build_slide_specs(ctx, timeline, retry_round)
    (work / "slide_specs.json").write_text(json.dumps(specs, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1) 读取技能 SKILL.md（作为 LLM 规划器的领域指引，并留存哈希证据）
    skills_dir = Path(vcfg.get("skills_dir") or (Path(ctx.cfg["zk_root"]) / "reelmimic" / ".claude" / "skills"))
    skill_digest, skill_records = load_skills_info(skills_dir)
    settings = {
        "remotion_blocks": int(vcfg.get("collab_remotion_blocks", 1)),
        "remotion_share": float(vcfg.get("collab_remotion_share", 0.28)),
        "overlay_count": int(vcfg.get("collab_overlay_count", 3)),
        "badge_count": int(vcfg.get("collab_badge_count", 3)),
        "llm_plan": bool(vcfg.get("collab_llm_plan", True)),
    }
    plan = plan_collaboration(ctx, timeline, specs, fps, settings, skill_digest)
    (work / "collab_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2) 收集配图素材
    media_list, media_stats, media_extra = collect_slide_media(ctx, timeline["slides"], len(specs), work / "media")
    (d / "media_report.json").write_text(json.dumps(media_stats, ensure_ascii=False, indent=2), encoding="utf-8")
    src_images: dict[int, str] = {}
    for i in range(len(specs)):
        m = media_list[i] if i < len(media_list) else None
        if m and m.get("image_path") and Path(m["image_path"]).exists():
            src_images[i + 1] = m["image_path"]

    # 3) PhotoCraft：批量精修最多 N 张配图（优先 Remotion 窗口内 + 全片均匀抽样）
    max_imgs = max(2, int(vcfg.get("collab_max_images", 8)))
    priority_pages = []
    for w in plan["remotion_windows"]:
        priority_pages.extend(range(int(w["page_start_index"]), int(w["page_end_index"]) + 1))
    for i in range(1, len(specs) + 1):
        if i not in priority_pages:
            priority_pages.append(i)
    chosen_pages = [p for p in priority_pages if p in src_images][:max_imgs]

    pc_jobs = [{"slide_index": p, "src": src_images[p], "dst": str(work / "photocraft" / f"graded_{p:02d}.png")} for p in chosen_pages]
    print(f"[collab] PhotoCraft 开始精修 {len(pc_jobs)} 张配图...", flush=True)
    pc_results, pc_call_stats = (asyncio.run(_photocraft_workflow(sc, pc_jobs, sc.CallRecorder(), _mcp_env(ctx, sc))) if pc_jobs else ([], {}))
    pc_map = {r["slide_index"]: r["dst"] for r in pc_results if r.get("ok")}
    # HF 中未被精修或无精修的页面用原图补齐，保证素材混合观感
    page_images = {p: src_images[p] for p in src_images}
    page_images.update(pc_map)

    # 4) VectorCraft：并行绘制独立徽章（每个徽章独立会话，避免同画板残留）
    accent = str(style.get("accent") or "#F26039")
    accent2 = str(style.get("accent2") or "#2CD9EC")
    vc_dir = work / "vectorcraft"
    vc_dir.mkdir(exist_ok=True)
    vc_results: list[dict] = []
    vc_call_stats: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(plan["badges"])))) as pool:
        futs = [
            pool.submit(
                lambda b: asyncio.run(_vector_badge_workflow(
                    sc, b, vc_dir / f"{b['id']}.png", vc_dir / f"{b['id']}.svg", accent, accent2, _mcp_env(ctx, sc)
                )),
                b,
            )
            for b in plan["badges"]
        ]
        for f in futs:
            try:
                item, cstats = f.result()
                vc_results.append(item)
                for sv, st in cstats.items():
                    agg = vc_call_stats.setdefault(sv, {"calls": 0, "failed": 0})
                    agg["calls"] += st.get("calls", 0)
                    agg["failed"] += st.get("failed", 0)
            except Exception as e:
                print(f"[collab] VectorCraft 徽章生成异常：{str(e)[:160]}", flush=True)
    vc_ok = [r for r in vc_results if r.get("ok")]
    vc_pngs = [r["png"] for r in vc_ok]

    # 5) EffectCraft：渲染透明背景几何动效叠加层序列
    print(f"[collab] EffectCraft 开始渲染 {len(plan['overlays'])} 段动效叠加层...", flush=True)
    try:
        fx_results, fx_call_stats = asyncio.run(_effectcraft_workflow(sc, plan["overlays"], fps, work / "effectcraft", accent, accent2, _mcp_env(ctx, sc)))
    except Exception as e:
        print(f"[collab] EffectCraft 工作流异常：{_unwrap_err(e)[:240]}", flush=True)
        fx_results, fx_call_stats = [], {}
    fx_ok = [r for r in fx_results if r.get("ok")]

    # 6) 并行渲染 HyperFrames 主时间轴与 Remotion 重点窗口
    hf_dir = work / "hf_project"
    gsap_src = find_gsap_js(Path(ctx.cfg["zk_root"]))
    if not gsap_src:
        raise StageError("未找到本地 gsap.min.js，无法生成 HyperFrames 时间轴")
    title_tag = ctx.job["params"].get("title_tag") or vcfg.get("title_tag", "科技前沿")
    write_hf_project(hf_dir, timeline, specs, style, fps, W, H, title_tag, page_images, vc_pngs, gsap_src)

    hf_master = work / "hyperframes_master.mp4"
    common_env = _mcp_env(ctx, sc)

    def do_hf() -> dict:
        lint_ok, lint_p, lstat = _run_one_shot_mcp("hyperframes", "hf_lint", {"project_dir": sc.posix(hf_dir)}, common_env)
        lint_inner_ok = bool(isinstance(lint_p, dict) and lint_p.get("ok"))
        print(f"[collab] HyperFrames lint: transport_ok={lint_ok}, inner_ok={lint_inner_ok}", flush=True)
        r_ok, r_p, rstat = _run_one_shot_mcp("hyperframes", "hf_render", {
            "project_dir": sc.posix(hf_dir), "output_path": sc.posix(hf_master),
            "fps": fps, "quality": "delivery", "workers": int(vcfg.get("collab_workers", 4)),
        }, common_env, timeout=3600)
        inner_ok = bool(isinstance(r_p, dict) and r_p.get("ok") and r_p.get("output_exists"))
        return {"ok": bool(r_ok and inner_ok and hf_master.exists() and hf_master.stat().st_size > 0),
                "mcp_calls": lstat.get("mcp_calls", 1) + rstat.get("mcp_calls", 1),
                "lint_ok": lint_inner_ok, "render_ok": inner_ok, "path": str(hf_master),
                "stdout_tail": (r_p.get("stdout") if isinstance(r_p, dict) else "")[-400:] if not inner_ok else ""}

    # 为 Remotion 每个窗口准备隔离的 public_dir（只含本窗口用到的素材，几 MB 而非 450MB）
    rem_jobs: list[dict] = []
    for w in plan["remotion_windows"]:
        pub_dir = work / "remotion_public" / w["id"]
        pub_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(int(w["page_start_index"]), int(w["page_end_index"]) + 1):
            im = page_images.get(idx)
            if im and Path(im).is_file():
                shutil.copy2(im, pub_dir / Path(im).name)
        # 兜底复制原图（page_images 未覆盖到的窗口页）
        for idx in range(int(w["page_start_index"]), int(w["page_end_index"]) + 1):
            if idx in src_images and not (pub_dir / Path(src_images[idx]).name).exists():
                shutil.copy2(src_images[idx], pub_dir / Path(src_images[idx]).name)
        badge_file = ""
        if vc_ok:
            bpath = vc_ok[0]["png"]
            shutil.copy2(bpath, pub_dir / Path(bpath).name)
            badge_file = str(pub_dir / Path(bpath).name)

        props = build_remotion_props(w, timeline, specs, fps, page_images, badge_file, style, title_tag)
        # 把 public_dir 中不存在的图片引用清掉，避免 Remotion staticFile 报错
        existing_names = {p.name for p in pub_dir.iterdir() if p.is_file()}
        for pg in props["pages"]:
            if pg.get("imageFile") and pg["imageFile"] not in existing_names:
                pg.pop("imageFile", None)
        out_mp4 = work / "remotion" / f"{w['id']}.mp4"
        rem_jobs.append({"window": w, "props": props, "public_dir": str(pub_dir), "output": str(out_mp4)})

    entry_point = str(Path(cfg_paths.get("remotion_base") or (Path(ctx.cfg["zk_root"]).parent / "remotion-project")) / "src" / "index.ts")

    def do_rem(job: dict) -> dict:
        ok, payload, mstat = _run_one_shot_mcp("remotion", "remotion_render", {
            "composition_id": "ZKCollab", "output_path": sc.posix(job["output"]),
            "entry_point": sc.posix(entry_point), "props": job["props"],
            "codec": "h264", "crf": 18, "concurrency": int(vcfg.get("collab_remotion_concurrency", 4)),
            "public_dir": sc.posix(job["public_dir"]),
        }, common_env, timeout=2400)
        outp = Path(job["output"])
        exists = outp.exists() and outp.stat().st_size > 0
        inner_ok = bool(isinstance(payload, dict) and payload.get("ok") and payload.get("output_exists"))
        info = {"window": job["window"], "video_path": str(outp), "ok": bool(ok and inner_ok and exists),
                "mcp_calls": mstat.get("mcp_calls", 1), "mcp_ok": ok, "cli_ok": inner_ok, "file_ok": exists}
        if exists:
            try:
                info["probe"] = _ffprobe_video(cfg_paths["ffprobe"], outp)
            except Exception as e:
                info["probe_error"] = str(e)[:120]
        else:
            info["stdout_tail"] = (payload.get("stdout") if isinstance(payload, dict) else "")[-500:]
        return info

    print(f"[collab] 并行渲染 HyperFrames 主时间轴 + {len(rem_jobs)} 个 Remotion 窗口...", flush=True)
    with ThreadPoolExecutor(max_workers=min(3, len(rem_jobs) + 1)) as pool:
        hf_fut = pool.submit(do_hf)
        rem_futs = [pool.submit(do_rem, j) for j in rem_jobs]
        hf_res = hf_fut.result()
        rem_results = [f.result() for f in rem_futs]

    if not hf_res["ok"]:
        raise StageError(f"HyperFrames 主时间轴渲染失败：{hf_res.get('stdout_tail') or '未知原因'}")

    rem_segments = [r for r in rem_results if r.get("ok")]
    # 验证 Remotion 输出时长与窗口期望接近（防止帧率不一致导致错位）
    valid_rem_segments = []
    for r in rem_segments:
        want = (r["window"]["end_frame"] - r["window"]["start_frame"]) / fps
        got = (r.get("probe") or {}).get("duration_s", 0)
        if got and abs(got - want) <= 0.35:
            valid_rem_segments.append(r)
        else:
            print(f"[collab] Remotion 段 {r['window']['id']} 时长 {got}s 与期望 {want:.2f}s 偏差大，回退该段使用 HF 基底", flush=True)

    # 7) FFmpeg 帧精确拼接与叠加
    out_video = d / "collab_video.mp4"
    cmd = build_ffmpeg_assembly_command(
        cfg_paths["ffmpeg"], str(hf_master), valid_rem_segments, fx_ok, str(out_video),
        fps, W, H, total_frames, preset=str(ctx.cfg["video"].get("preset", "veryfast")),
        crf=int(ctx.cfg["video"].get("crf", 20)),
    )
    run_cmd(cmd, cwd=str(d), timeout=3600)
    probe = _ffprobe_video(cfg_paths["ffprobe"], out_video)

    tool_status = {
        "photocraft": {"ok": len(pc_map) > 0, "mcp_calls": pc_call_stats, "processed_images": len(pc_map), "results": pc_results},
        "vectorcraft": {"ok": len(vc_ok) > 0, "mcp_calls": vc_call_stats, "badges": vc_results},
        "effectcraft": {"ok": len(fx_ok) > 0, "mcp_calls": fx_call_stats, "overlays_used": len(fx_ok), "results": fx_results},
        "remotion": {"ok": len(valid_rem_segments) > 0, "mcp_calls": sum(r.get("mcp_calls", 0) for r in rem_results), "windows_used": len(valid_rem_segments), "windows": rem_results},
        "hyperframes": {"ok": hf_res["ok"], "mcp_calls": hf_res.get("mcp_calls", 0), "lint_ok": hf_res.get("lint_ok"), "render_ok": hf_res.get("render_ok"), "video": str(hf_master)},
    }
    report = {
        "job_id": ctx.job["id"], "mode": "multi_tool_collab_C", "planner": plan["planner"],
        "skills_dir": str(skills_dir), "skills": skill_records,
        "tools": tool_status, "all_five_tools_contributed": all(v["ok"] for v in tool_status.values()),
        "page_images_from_photocraft": len(pc_map),
        "timeline_total_s": total, "output": str(out_video), "ffprobe": probe,
        "asset_attribution": {"media_extra": media_extra, "image_credits": [
            {"slide_index": i + 1, "credit": m.get("credit_label", "")} for i, m in enumerate(media_list) if m
        ]},
    }
    report_path = work / "tool_collab_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    extra_sources = list(media_extra)
    for m in media_list:
        if m and m.get("credit_label"):
            extra_sources.append({"asset": "精修/引用配图来源", "source": m["credit_label"], "license": "原图版权归原作者所有，详见画面素材署名要求"})
    for label, desc in [
        ("PhotoCraft MCP 图像精修", f"精修 {len(pc_map)} 张配图（调色+锐化）"),
        ("VectorCraft MCP 矢量绘制", f"生成 {len(vc_ok)} 枚矢量徽章/印章（SVG 轮廓化 + 透明 PNG）"),
        ("EffectCraft MCP 动效合成", f"生成 {len(fx_ok)} 段 AE 式透明几何动效叠加层"),
        ("Remotion MCP 数据动效渲染", f"渲染 {len(valid_rem_segments)} 段 React 数据动效窗口（本地 ZKCollab 组件）"),
        ("HyperFrames MCP 主时间轴渲染", "渲染完整 HTML/GSAP 主信息图时间轴基底"),
        ("协同技能来源", "zongkong/reelmimic/.claude/skills 下 photocraft / vectorcraft / effectcraft / remotion-local-mcp / hyperframes-mcp 技能文档"),
    ]:
        extra_sources.append({"asset": label, "source": desc, "license": "本地 MCP 工具原创生成；版式代码为项目自研"})
    manifest_path = build_asset_manifest(ctx, d, ref_local, style, extra_sources)

    print(f"[collab] 五工具协同画面完成：tools_ok={[k for k, v in tool_status.items() if v['ok']]}，输出 {out_video}", flush=True)
    return {
        "external_video": str(out_video),
        "mode": "B",
        "visual_line": "C",
        "collab": True,
        "reelmimic_job_id": None,
        "asset_manifest": str(manifest_path),
        "tool_collab_report": str(report_path),
        "all_five_tools_contributed": report["all_five_tools_contributed"],
        "tools_contributed": [k for k, v in tool_status.items() if v["ok"]],
        "media_manifest": [{"path": m["image_path"]} for m in media_list if m],
        "duration": probe.get("duration_s") or total,
    }

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已实测验证的 Craft 持久会话工作流（纯标准库 + session_client，供总控与 ReelMimic 桥共用）。

包含：
- photocraft_workflow：同一 MCP 会话内 doc_open -> command_batch -> doc_export 精修配图；
- vector_badge_workflow：独立会话绘制矢量徽章，artboard.fitToArt 紧边后导出 PNG(scale=2)+SVG；
- effectcraft_glow_workflow：防频闪柔和光效叠加序列（只在高潮窗口内单次平滑进出，首尾 alpha=0）。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any


def unwrap_err(e: BaseException) -> str:
    leaves: list[str] = []

    def walk(x: BaseException) -> None:
        subs = getattr(x, "exceptions", None)
        if subs:
            for s in subs:
                walk(s)
        else:
            leaves.append(f"{type(x).__name__}: {x}")

    walk(e)
    return "; ".join(leaves) or str(e)


def _hex_to_rgb01(h: str, default: tuple[float, float, float]) -> list[float]:
    s = (h or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return [round(int(s[i:i + 2], 16) / 255.0, 4) for i in (0, 2, 4)]
        except ValueError:
            pass
    return [round(default[i] / 255.0, 4) for i in range(3)]


async def photocraft_workflow(sc, jobs: list[dict], recorder=None, common: dict | None = None):
    """jobs: [{slide_index, src, dst}]，输出 PNG 精修图。"""
    async def wf(session, rec):
        results = []
        for job in jobs:
            dst = Path(job["dst"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            entry = {"slide_index": int(job["slide_index"]), "src": str(job["src"]), "dst": str(dst), "ok": False}
            try:
                ok1, p1 = await sc.call_mcp_tool(session, "photocraft", "doc_open", {"path": sc.posix(job["src"])}, recorder=rec)
                idx = p1.get("index") if isinstance(p1, dict) and isinstance(p1.get("index"), int) else None
                ok2, _ = await sc.call_mcp_tool(session, "photocraft", "command_batch", {
                    "steps": [
                        {"id": "image.adjustments.brightnessContrast", "params": {"brightness": 8, "contrast": 14}},
                        {"id": "filter.sharpen.sharpen", "params": {}},
                    ], "stop_on_error": False,
                }, recorder=rec)
                dargs: dict[str, Any] = {"path": sc.posix(dst), "format": "png"}
                if idx is not None:
                    dargs["index"] = idx
                ok3, _ = await sc.call_mcp_tool(session, "photocraft", "doc_export", dargs, recorder=rec)
                if dst.exists() and dst.stat().st_size > 0:
                    entry.update({"ok": True, "open_ok": ok1, "batch_ok": ok2, "export_ok": ok3})
                else:
                    entry["error"] = "export 未生成非空文件"
            except Exception as e:
                entry["error"] = unwrap_err(e)[:200]
            results.append(entry)
        return results

    rec_use = recorder or sc.CallRecorder()
    out, rec = await sc.run_in_session("photocraft", wf, recorder=rec_use, extra_env=common)
    return out, rec.summary_by_server()


async def vector_badge_workflow(sc, spec: dict, out_png: Path, out_svg: Path, accent: str, accent2: str,
                               common: dict | None = None) -> dict:
    """单徽章独立会话，避免同画板多徽章互相混入。"""
    async def wf(session, rec):
        label = str(spec.get("text") or "重点")[:8]
        kind = spec.get("kind") or "pill"
        try:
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
            out_png.parent.mkdir(parents=True, exist_ok=True)
            ok_png, _ = await sc.call_mcp_tool(session, "vectorcraft", "export", {
                "path": sc.posix(out_png), "format": "png", "scale": 2, "options": {"useArtboards": True},
            }, recorder=rec)
            ok_svg, _ = await sc.call_mcp_tool(session, "vectorcraft", "export", {
                "path": sc.posix(out_svg), "format": "svg", "options": {"outlineText": True, "useArtboards": True},
            }, recorder=rec)
            ok = bool(out_png.exists() and out_png.stat().st_size > 0)
            return {"id": spec.get("id") or "", "text": label, "kind": kind, "png": str(out_png), "svg": str(out_svg),
                    "ok": ok, "fit_ok": ok_fit, "png_ok": ok_png, "svg_ok": ok_svg}
        except Exception as e:
            return {"id": spec.get("id") or "", "text": label, "png": str(out_png), "svg": str(out_svg),
                    "ok": False, "error": unwrap_err(e)[:200]}

    rec = sc.CallRecorder()
    res, _ = await sc.run_in_session("vectorcraft", wf, recorder=rec, extra_env=common)
    res["mcp_calls"] = rec.summary_by_server()
    return res


async def effectcraft_glow_workflow(sc, glow_jobs: list[dict], fps: int, work_dir: Path,
                                   accent: str, accent2: str, common: dict | None = None) -> list[dict]:
    """防频闪光效：每段仅一条斜向柔光扫带（opacity 峰值 22%，首尾 0）+ 一颗低透明光晕（峰值 12%，首尾 0）。

    每个 job: {id, start_frame, frames, page?}；所有图层严格首尾透明，杜绝突兀闪现。
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for ov in glow_jobs:
        seq_dir = work_dir / ov["id"]
        seq_dir.mkdir(parents=True, exist_ok=True)
        for old in seq_dir.glob("frame_*.png"):
            try:
                old.unlink()
            except OSError:
                pass
        jobs.append({**ov, "seq_dir": seq_dir})

    a_rgb = _hex_to_rgb01(accent, (232, 82, 58))
    b_rgb = _hex_to_rgb01(accent2, (45, 108, 223))

    async def wf(session, rec):
        results = []
        for k, job in enumerate(jobs):
            n_frames = int(job["frames"])
            dur = max(0.8, n_frames / fps)
            comp_name = f"ZKGlow_{k}_{int(time.time() * 1000)}"
            err_msg = ""
            ok_c, ok_s = False, False
            try:
                ok_c, _ = await sc.call_mcp_tool(session, "effectcraft", "execute_command", {
                    "command": "comp.new",
                    "params": {"name": comp_name, "width": 1920, "height": 1080, "frameRate": fps,
                               "duration": round(dur, 4), "open": True},
                }, recorder=rec, timeout=120)
            except Exception as ce:
                err_msg = unwrap_err(ce)[:200]

            # 首尾不透明度均为 0，峰值也很低（22% / 12%），避开字幕安全区（光束中心 y<=480）
            code = f"""
var c = app.project.activeItem;
var beam = c.layers.addSolid({a_rgb!r}, 'soft_beam', 260, 1300, 1, {dur:.4f});
beam.rotation.value = -28;
beam.opacity.setValueAtTime(0, 0);
beam.opacity.setValueAtTime({round(dur * 0.42, 4)}, 22);
beam.opacity.setValueAtTime({round(dur * 0.65, 4)}, 22);
beam.opacity.setValueAtTime({round(dur, 4)}, 0);
beam.position.setValueAtTime(0, [-180, 400]);
beam.position.setValueAtTime({round(dur, 4)}, [2100, 400]);

var glow = c.layers.addSolid({b_rgb!r}, 'soft_streak2', 110, 1300, 1, {dur:.4f});
glow.rotation.value = -28;
glow.opacity.setValueAtTime(0, 0);
glow.opacity.setValueAtTime({round(dur * 0.38, 4)}, 16);
glow.opacity.setValueAtTime({round(dur * 0.6, 4)}, 16);
glow.opacity.setValueAtTime({round(dur, 4)}, 0);
glow.position.setValueAtTime(0, [-420, 430]);
glow.position.setValueAtTime({round(dur, 4)}, [1760, 410]);
"""
            if ok_c:
                try:
                    ok_s, sp = await sc.call_mcp_tool(session, "effectcraft", "run_script",
                                                     {"code": code, "name": f"glow_{k}"}, recorder=rec, timeout=120)
                    if not ok_s:
                        err_msg = str(sp)[:180]
                except Exception as se:
                    err_msg = unwrap_err(se)[:200]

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
                "id": job["id"], "page": job.get("page"), "start_frame": int(job["start_frame"]), "frames": n_frames,
                "seq_dir": str(job["seq_dir"]), "rendered_frames": ok_frames,
                "comp_ok": ok_c, "script_ok": ok_s,
                "ok": bool(ok_c and ok_s and ok_frames == n_frames and n_frames > 0),
            }
            if not item["ok"]:
                item["error"] = err_msg or f"rendered_frames={ok_frames}/{n_frames}"
            results.append(item)
        return results

    rec_use = sc.CallRecorder()
    out, rec = await sc.run_in_session("effectcraft", wf, recorder=rec_use, extra_env=common)
    return out, rec.summary_by_server()

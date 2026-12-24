# -*- coding: utf-8 -*-
"""ReelMimic 流程内五工具协同桥（mcp_servers/reelmimic_collab.py）纯函数单测。"""
import sys
from pathlib import Path

ZK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ZK_ROOT / "mcp_servers"))

import reelmimic_collab as rc  # noqa: E402


def _timeline(n=4):
    slides = []
    cur = 0.0
    for i in range(n):
        d = 7.0 + i * 0.5
        slides.append({"index": i + 1, "start": round(cur, 3), "end": round(cur + d, 3), "dur": d, "narration": f"第{i+1}页有{600+i}千瓦测试"})
        cur += d
    return {"total": round(cur, 3), "fps": 30, "width": 1920, "height": 1080, "slides": slides}


def test_slide_ranges_contiguous_and_exact():
    tl = _timeline(4)
    tf = int(round(tl["total"] * 30))
    rr = rc.slide_ranges(tl["slides"], 30, tf)
    assert rr[0][1] == 0 and rr[-1][2] == tf
    for k in range(len(rr) - 1):
        assert rr[k][2] == rr[k + 1][1]


def test_normalize_tool_plan_keeps_agent_decisions_and_caps_budget():
    tl = _timeline(4)
    plan = {
        "tool_plan": {
            "photocraft": {"slides": [1, 3]},
            "vectorcraft": {"badges": [{"text": "算力", "kind": "stamp"}, "300户"]},
            "effectcraft": {"enabled": True, "page": 2, "duration_s": 1.2},
            "remotion": {"windows": [{"start_page": 1, "end_page": 2}, {"start_page": 2, "end_page": 4}]},
        }
    }
    page_map = {1: "/tmp/a.jpg", 3: "/tmp/c.jpg"}
    specs = rc.fallback_specs_from_slides(tl["slides"])
    tp = rc.normalize_tool_plan(plan, {"tool_routing": {}}, [], tl, page_map, specs, 30)
    # 第一个窗口 1-2 页保留，第二个与第一个重叠被拒绝
    assert len(tp["remotion"]["windows"]) == 1
    assert tp["remotion"]["windows"][0]["start_pos"] == 1 and tp["remotion"]["windows"][0]["end_pos"] == 2
    # Remotion 窗口内页自动进入 PhotoCraft 精修计划
    assert 2 in tp["photocraft"]["slides"]
    assert [b["text"] for b in tp["vectorcraft"]["badges"][:2]] == ["算力", "300户"]
    assert tp["effectcraft"]["pos"] == 2 and abs(tp["effectcraft"]["duration_s"] - 1.2) < 1e-6


def test_build_remotion_props_frames_and_images_exact():
    tl = _timeline(4)
    fps = 30
    tf = int(round(tl["total"] * fps))
    rr = rc.slide_ranges(tl["slides"], fps, tf)
    win = {"id": "rm_1", "start_pos": 1, "end_pos": 2, "start_frame": rr[0][1], "end_frame": rr[1][2]}
    specs = [{"heading": f"标题{i}", "stat": "600", "unit": "千瓦", "points": ["要点一", "要点二"]} for i in range(1, 5)]
    pal = {"bg": "#112233", "card": "#1B2233", "ink": "#F4F6FB", "accent": "#E8523A", "accent2": "#2D6CDF"}
    props = rc.build_remotion_props(win, tl, specs, fps, 1920, 1080, {1: "a.png", 2: "b.png"}, "badge.png", pal, "核心看点")
    assert sum(p["frames"] for p in props["pages"]) == win["end_frame"] - win["start_frame"]
    assert [p["imageFile"] for p in props["pages"]] == ["a.png", "b.png"]
    assert all(p["badgeFile"] == "badge.png" for p in props["pages"])
    assert props["cardBg"] == "#1B2233" and props["ink"] == "#F4F6FB"


def test_build_assembly_cmd_non_overlapping_segments_and_overlay_pts():
    ov = [{"start_frame": 120, "frames": 42, "seq_dir": "D:/seq"}]
    segs = [{"video_path": "D:/rm1.mp4", "start_frame": 60, "end_frame": 180},
            {"video_path": "D:/rm2.mp4", "start_frame": 100, "end_frame": 260}]  # 重叠部分应被裁掉
    cmd = rc.build_assembly_cmd("ffmpeg", "D:/hf.mp4", segs, ov, "D:/out.mp4", 30, 1920, 1080, 852)
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "trim=start_frame=0:end_frame=60" in fc and "trim=start_frame=0:end_frame=120" in fc
    assert "trim=start_frame=260:end_frame=852" in fc and "concat=n=4" in fc
    assert "tpad=start=120:start_mode=clone" in fc and "enable='between(n,120,161)'" in fc and "repeatlast=1" in fc
    assert cmd[-1] == "D:/out.mp4"


def test_extract_palette_dark_and_light(tmp_path: Path):
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "style.css").write_text(":root{--bg:#0E1524;--accent:#38BDF8}", encoding="utf-8")
    pal = rc.extract_palette(tmp_path)
    assert pal["bg"] == "#0E1524" and pal["accent"] == "#38BDF8" and pal["ink"] == "#F4F6FB"

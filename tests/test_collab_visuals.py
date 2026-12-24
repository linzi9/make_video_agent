"""C 线（五 MCP + 技能协同画面生产）单元测试与 FFmpeg 帧精确拼装集成测试。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import zk.collab_visuals as cv
import zk.s5_visuals as s5
from zk.config import validate_config
from zk.util import run_cmd


def _timeline(n: int = 6, total: float = 24.0) -> dict:
    slides = []
    per = total / n
    for i in range(n):
        a = round(i * per, 4)
        b = round((i + 1) * per, 4)
        slides.append({"index": i + 1, "start": a, "end": b, "dur": round(b - a, 4),
                       "narration": f"第{i + 1}页核心数字 {20 + i * 15}% 增长很快。"})
    return {"total": total, "fps": 30, "width": 1920, "height": 1080, "slides": slides}


def _specs(tl: dict) -> list[dict]:
    return [{"index": s["index"], "heading": f"核心标题{s['index']}", "stat": str(20 + s["index"] * 15) if s["index"] % 2 else "",
             "unit": "%", "points": ["要点一很清晰", "要点二有数据", "要点三看趋势"]} for s in tl["slides"]]


def _ctx_stub() -> SimpleNamespace:
    return SimpleNamespace(
        cfg={"visuals": {"title_tag": "AI快报"}},
        job={"params": {}},
    )


def test_config_accepts_line_c_and_normalizes_case():
    assert validate_config({"visuals": {"line": "c"}})["visuals"]["line"] == "C"
    assert validate_config({})["visuals"]["line"] == "B"  # 默认走 ReelMimic 原生工作流（内嵌五工具协同）


def test_s5_routes_c_line_to_collab_not_hyperframes_outsource(tmp_path, monkeypatch):
    called = []

    def fake_run(ctx, d):
        called.append(str(d))
        return {"mode": "B", "visual_line": "C", "collab": True, "external_video": "x.mp4"}

    monkeypatch.setattr("zk.collab_visuals.run_collab_visuals", fake_run)
    # 确保旧 B 线外包不会被调用
    monkeypatch.setattr(s5, "run_reelmimic_outsource", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应走 B 外包")))

    tl_p = tmp_path / "timeline.json"
    tl_p.write_text(json.dumps(_timeline()), encoding="utf-8")
    d = tmp_path / "05_visuals"
    d.mkdir()
    ctx = SimpleNamespace(
        cfg={"visuals": {"line": "C"}},
        job={"params": {"visual_line": "C"}, "artifacts": {"s4_tts": {"timeline_json": str(tl_p)}}},
        stage_dir=lambda name: d,
    )
    out = s5.s5_visuals(ctx)
    assert out["collab"] is True and out["visual_line"] == "C"
    assert called == [str(d)]


def test_load_skills_info_reads_skill_files_and_hashes(tmp_path):
    sk = tmp_path / "skills"
    for name in cv.MAIN_SKILLS:
        d = sk / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"# {name}\n- `tool_a` 用法说明\n", encoding="utf-8")
    digest, recs = cv.load_skills_info(sk)
    assert digest.count("### 技能") == len(cv.MAIN_SKILLS)
    main_recs = [r for r in recs if r["skill"] in cv.MAIN_SKILLS]
    assert all(r["loaded"] and len(r["sha256"]) == 64 for r in main_recs)
    # 缺失技能目录也不崩，记录 loaded=False
    _, recs_missing = cv.load_skills_info(tmp_path / "empty")
    assert all(not r["loaded"] for r in recs_missing)


def test_choose_remotion_windows_and_props_frame_sums():
    fps = 30
    tl = _timeline(7, total=23.3)
    sp = _specs(tl)
    wins = cv.choose_remotion_windows(tl["slides"], sp, fps, max_blocks=1, share=0.3, llm_groups=[[99, 200], [-5, 2]])
    assert wins, "必须至少给 Remotion 分配一个窗口"
    total_frames = round(tl["total"] * fps)
    for w in wins:
        assert 0 <= w["start_frame"] < w["end_frame"] <= total_frames
    # LLM 非法组被过滤后兜底非空
    all_imgs = {i: f"C:/tmp/img{i}.png" for i in range(1, 9)}
    props = cv.build_remotion_props(wins[0], tl, sp, fps, all_imgs, "C:/tmp/b.png",
                                    {"bg": "#141824"}, "测试标签")
    assert sum(p["frames"] for p in props["pages"]) == wins[0]["end_frame"] - wins[0]["start_frame"]
    assert props["pages"][0]["imageFile"] == f"img{props['pages'][0]['index']}.png"
    assert props["pages"][0]["badgeFile"] == "b.png"


def test_single_slide_still_assigns_remotion_window():
    tl = _timeline(1, total=8.0)
    wins = cv.choose_remotion_windows(tl["slides"], _specs(tl), 30)
    assert len(wins) == 1 and wins[0]["end_frame"] > wins[0]["start_frame"]


def test_plan_collaboration_fallback_assigns_all_five_tools(monkeypatch):
    tl = _timeline(8, total=30.0)
    sp = _specs(tl)

    def raise_llm(*a, **k):
        raise RuntimeError("no network")

    monkeypatch.setattr(cv, "llm_complete", raise_llm)
    plan = cv.plan_collaboration(_ctx_stub(), tl, sp, 30, {"llm_plan": True}, "digest")
    assert plan["remotion_windows"] and plan["overlays"] and len(plan["badges"]) >= 3
    assert plan["planner"] == "rule_fallback"

    monkeypatch.setattr(cv, "llm_complete", lambda *a, **k: '{"remotion_groups": [[2,3]], "overlay_pages": [1,4,7], "badge_labels": ["芯片","算力","能耗"]}')
    plan2 = cv.plan_collaboration(_ctx_stub(), tl, sp, 30, {"llm_plan": True}, "digest")
    assert plan2["planner"] == "llm_with_skills"
    assert plan2["remotion_windows"][0]["page_start_index"] == 2
    assert [b["text"] for b in plan2["badges"]] == ["芯片", "算力", "能耗"]


def test_write_hf_project_emits_valid_contract_and_uses_craft_assets(tmp_path):
    tl = _timeline(2, total=6.0)
    specs = _specs(tl)
    pc_img = tmp_path / "graded.png"
    pc_img.write_bytes(b"fakepng")
    badge = tmp_path / "badge.png"
    badge.write_bytes(b"fakebadge")
    gsap = tmp_path / "gsap.min.js"
    gsap.write_text("/*gsap*/" + "x" * 20000, encoding="utf-8")
    style = {"bg": "#141824", "card": "#1F2638", "ink": "#FFFFFF", "sub": "#AAA", "accent": "#F26039", "accent2": "#2CD9EC"}

    hf_dir = tmp_path / "hf"
    cv.write_hf_project(hf_dir, tl, specs, style, 30, 1920, 1080, "AI快报", {1: str(pc_img)}, [str(badge)], gsap)

    idx = (hf_dir / "index.html").read_text(encoding="utf-8")
    assert 'src="assets/gsap.min.js"' in idx and 'window.__timelines["main"]' in idx
    assert (hf_dir / "assets" / "gsap.min.js").exists()
    for i in (1, 2):
        sub = (hf_dir / "compositions" / f"S{i}.html").read_text(encoding="utf-8")
        assert f'data-composition-id="S{i}" data-width="1920" data-height="1080"' in sub
        assert f"window.__timelines['S{i}']" in sub
        assert 'src="assets/collab/badge_0.png"' in sub
    s1 = (hf_dir / "compositions" / "S1.html").read_text(encoding="utf-8")
    assert 'src="assets/collab/pc_1.png"' in s1  # PhotoCraft 精修图嵌入 HF


def test_ffmpeg_assembly_real_encode_exact_frames_and_overlays(tmp_path):
    """用真实 FFmpeg lavfi 生成两段不同颜色视频和 RGBA PNG 序列，验证帧精确拼接与透明叠加可执行。"""
    ff = r"C:\Users\MECHREVO\Desktop\jiaoyu\runtime\ffmpeg\bin\ffmpeg.exe"
    fp = r"C:\Users\MECHREVO\Desktop\jiaoyu\runtime\ffmpeg\bin\ffprobe.exe"
    assert Path(ff).is_file()

    # 造一张 16x16 RGBA PNG 序列（30 帧半透明红块）
    from PIL import Image
    seq = tmp_path / "seq"
    seq.mkdir()
    for k in range(15):
        im = Image.new("RGBA", (16, 16), (255, 0, 0, 128))
        im.save(seq / f"frame_{k:04d}.png")

    # 用 ffmpeg lavfi 生成 3s 纯色 HF 假基底（红）和 1s Remotion 假片段（蓝）
    hf_mp4 = tmp_path / "hf.mp4"
    rm_mp4 = tmp_path / "rm.mp4"
    run_cmd([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=64x36:r=30:d=3", "-pix_fmt", "yuv420p", str(hf_mp4)])
    run_cmd([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x36:r=30:d=1", "-pix_fmt", "yuv420p", str(rm_mp4)])

    out = tmp_path / "assembled.mp4"
    cmd = cv.build_ffmpeg_assembly_command(
        ff, str(hf_mp4),
        [{"start_frame": 30, "end_frame": 60, "video_path": str(rm_mp4)}],
        [{"start_frame": 10, "frames": 15, "seq_dir": str(seq)}],
        str(out), fps=30, width=64, height=36, total_frames=90,
    )
    run_cmd(cmd, timeout=120)
    assert out.exists() and out.stat().st_size > 0
    info = cv._ffprobe_video(fp, out)
    assert info["width"] == 64 and info["height"] == 36
    assert abs(info["duration_s"] - 3.0) < 0.05, f"时长应为 3s，实际 {info}"


def test_load_call_mcp_and_servers_have_five_tools():
    sc = cv._load_session_client()
    servers = sc.load_call_mcp().load_servers()
    for name in cv.TOOL_NAMES:
        assert name in servers
    spec = sc.prepare_spec("photocraft", {"command": r"C:\Tools\photocraft-cli.exe", "args": ["mcp"]})
    assert "--headless" in spec["args"] and "--automation-read-root" in spec["args"]


def test_assembly_accepts_nested_remotion_window_segments():
    """回归：do_rem 返回 {window:{start_frame,end_frame}, video_path} 嵌套结构时不得报 KeyError。"""
    cmd = cv.build_ffmpeg_assembly_command(
        "ffmpeg", "C:/hf.mp4",
        [{"window": {"id": "rm0", "start_frame": 60, "end_frame": 150}, "video_path": "C:/rm0.mp4", "ok": True}],
        [], "C:/out.mp4", 30, 1920, 1080, 300,
    )
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "trim=start_frame=0:end_frame=60" in fc
    assert "trim=start_frame=150:end_frame=300" in fc
    assert "trim=start_frame=0:end_frame=90" in fc
    assert "concat=n=3" in fc


def test_effectcraft_workflow_isolates_single_job_failure(tmp_path):
    """回归：某一段 EffectCraft 新建合成抛异常时，其余段仍继续执行且不向 TaskGroup 外抛异常。"""
    import asyncio
    from mcp_servers import session_client as real_sc

    class FakeRec:
        def summary_by_server(self):
            return {"effectcraft": {"calls": 10, "failed": 1}}

    class FakeSC:
        CallRecorder = FakeRec
        posix = staticmethod(real_sc.posix)

        async def run_in_session(self, server, wf, recorder=None, extra_env=None):
            import anyio
            async with anyio.create_task_group() as tg:
                # 在任务组上下文中执行 wf，确保 anyio 不会额外包装异常
                res = await wf(None, FakeRec())
            return res, recorder

        async def call_mcp_tool(self, session, server, tool, args, recorder=None, timeout=None):
            from pathlib import Path as P
            if tool == "execute_command" and "ZKFX_0_" in args["params"]["name"]:
                raise RuntimeError("simulated comp.new failure")
            if tool == "render_frame":
                p = P(args["path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"png")
            return True, {"ok": True}

    overlays = [{"id": "ov0", "start_frame": 0, "frames": 2, "page": 0},
                {"id": "ov1", "start_frame": 10, "frames": 2, "page": 1}]
    out, stats = asyncio.run(cv._effectcraft_workflow(
        FakeSC(), overlays, 30, tmp_path, "#F26039", "#2CD9EC", {}
    ))
    assert len(out) == 2
    assert out[0]["ok"] is False and "simulated comp.new failure" in out[0]["error"]
    assert out[1]["ok"] is True and out[1]["rendered_frames"] == 2
    assert "simulated comp.new failure" in cv._unwrap_err(ExceptionGroup("g", [RuntimeError("simulated comp.new failure")]))

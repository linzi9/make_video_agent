"""色板/语义要点纯函数测试与 s5_visuals A 线回归测试（验证 retry_round 修复与模块拆分）。"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

import zk.card_text as ct
import zk.s5_visuals as s5
import zk.media_search as ms


def test_hex_rgb_roundtrip_and_saturation():
    assert ct._rgb_hex((234, 80, 52)) == "#EA5034"
    assert ct._hex_to_rgb("#EA5034") == (234, 80, 52)
    assert ct._saturation((128, 128, 128)) == 0.0
    assert ct._saturation((255, 0, 0)) == 1.0


def test_palette_from_images_extracts_reddish_accent(tmp_path):
    img_path = tmp_path / "red.jpg"
    Image.new("RGB", (160, 160), (220, 30, 20)).save(img_path)
    accents = ct.palette_from_images([img_path])
    assert len(accents) >= 1
    r, g, b = ct._hex_to_rgb(accents[0])
    assert r > g and r > b


def test_norm_and_near_dup():
    assert ct._norm_point("说白了，国产模型！") == "说白了国产模型"
    assert ct._near_dup("芯片性能提升", "芯片性能提升明显") is True
    assert ct._near_dup("芯片性能提升", "完全不同的话题内容") is False


def test_is_clean_point_rules():
    assert ct.is_clean_point("短") is False
    assert ct.is_clean_point("持续在") is False  # 介词/动词悬空结尾
    assert ct.is_clean_point("条消息") is False  # 量词开头残句
    assert ct.is_clean_point("国产大模型加速落地") is True


def test_extract_semantic_points_strips_filler_and_dedups():
    narr = "说白了国产芯片性能正在快速提升，国产芯片性能正在快速提升。第二个独立要点也很关键。"
    pts = ct.extract_semantic_points(narr, max_chars=26, max_pts=3)
    assert 1 <= len(pts) <= 3
    assert not any(p.startswith("说白了") for p in pts)
    assert any("国产芯片性能" in p for p in pts)


def test_safe_truncate_protects_english_token():
    out = ct._safe_truncate("新一代模型Claude-4.5正式发布", 10)
    assert out == "新一代模型"
    assert ct._safe_truncate("短文本", 20) == "短文本"


def test_number_cn_conversion_and_matching():
    assert ct._int_to_cn(0) == "零"
    assert ct._int_to_cn(15) == "十五"
    assert ct._int_to_cn(65) == "六十五"
    assert ct._number_in_text("65", "评分达到了六十五分") is True
    assert ct._number_in_text("88", "评分达到了六十五分") is False


def test_fallback_slide_specs_shape():
    slides = [{"narration": "国产模型推理成本下降四成，行业应用加速普及。"}, {"narration": "另一条新闻的核心信息分句说明。"}]
    specs = ct.fallback_slide_specs(slides)
    assert len(specs) == 2
    for i, sp in enumerate(specs, 1):
        assert sp["index"] == i and len(sp["heading"]) <= 14 and len(sp["points"]) >= 2


def test_s5_visuals_reexports_pure_functions_and_client():
    assert s5.is_clean_point is ct.is_clean_point
    assert callable(s5.run_reelmimic_outsource)
    assert callable(s5.s5_visuals)


def test_s5_visuals_line_a_retry_compact_regression(make_ctx, monkeypatch, tmp_path):
    """回归测试：此前 s5_visuals 使用未定义的 retry_round 会在 A 线直接抛 NameError。"""
    slides = [
        {"index": 1, "start": 0.0, "end": 5.0, "narration": "第一句完整口播文案。"},
        {"index": 2, "start": 5.0, "end": 10.0, "narration": "第二句完整口播文案。"},
    ]
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps({"total": 10.0, "slides": slides}, ensure_ascii=False), encoding="utf-8")
    ctx = make_ctx(
        job_overrides={
            "retries": 1,
            "artifacts": {"s4_tts": {"timeline_json": str(tl_path)}, "s3_script": {"title": "测试"}},
        },
        visuals={"line": "A"},
        video={"width": 1080, "height": 1920},
        motion={"enabled": False},
    )

    monkeypatch.setattr(s5, "extract_style_profile", lambda c, r, d: {"preset": "paper_tech"})
    monkeypatch.setattr(s5, "build_slide_specs", lambda c, t, r=0: [
        {"index": 1, "heading": "标题1", "stat": "", "unit": "", "points": ["要点1", "要点2"]},
        {"index": 2, "heading": "标题2", "stat": "", "unit": "", "points": ["要点3", "要点4"]},
    ])
    monkeypatch.setattr(ms, "fetch_slide_media", lambda *a, **k: ([None, None], {"mock": True}, []))

    def fake_run_cmd(cmd, **kwargs):
        out_dir = Path(cmd[cmd.index("--out-dir") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        for i in (1, 2):
            Image.new("RGB", (64, 64), (255, 255, 255)).save(out_dir / f"slide_{i}.png")
        return 0, "mock render ok", ""

    monkeypatch.setattr(s5, "run_cmd", fake_run_cmd)
    res = s5.s5_visuals(ctx)
    assert res["mode"] == "A"
    assert res["pages_count"] == 2
    assert Path(res["asset_manifest"]).is_file()
    payload = json.loads(Path(res["slide_payload"]).read_text(encoding="utf-8"))
    assert payload["compact"] is True  # retries=1 -> retry_round=1 正确传递

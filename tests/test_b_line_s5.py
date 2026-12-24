"""B 线 s5/s6 路由测试（A 线代码删除后）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import zk.s5_visuals as s5
import zk.s6_render as s6
from zk.util import StageError


def test_s5_routes_to_reelmimic_and_writes_manifest(make_ctx, monkeypatch):
    monkeypatch.setattr(s5, "run_reelmimic_outsource", lambda ctx, d: {
        "mode": "B", "external_video": str(d / "rm.mp4"), "media_manifest": [],
    })
    ctx = make_ctx(job_overrides={"params": {"visual_line": "B"}, "artifacts": {}})
    res = s5.s5_visuals(ctx)
    assert res["mode"] == "B"
    assert Path(res["asset_manifest"]).is_file()


def test_s5_rejects_line_a(make_ctx):
    ctx = make_ctx(job_overrides={"params": {"visual_line": "A"}, "artifacts": {}})
    with pytest.raises(StageError, match="A"):
        s5.s5_visuals(ctx)


def test_s6_rejects_non_b_artifacts(make_ctx):
    ctx = make_ctx(job_overrides={"artifacts": {"s5_visuals": {"mode": "A", "page_images": ["x.png"]}}})
    with pytest.raises(StageError, match="external_video"):
        s6.s6_render(ctx)

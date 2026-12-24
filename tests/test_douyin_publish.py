"""抖音发布阶段（s9_publish）与 sau CLI 适配层测试：全部使用 mock runner，不访问真实抖音、不启动浏览器。"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from zk.db import JobDB
from zk.pipeline import StageContext, VIDEO_STAGES, _run_video_stages
from zk.s9_publish import (
    build_publish_metadata,
    check_cookie,
    execute_douyin_upload,
    s9_publish,
)


import pytest  # noqa: E402


@pytest.fixture
def db(tmp_path):
    return JobDB(str(tmp_path / "jobs.db"))


def _fake_sau(cfg, tmp_path: Path) -> Path:
    fake = tmp_path / "sau_fake.exe"
    fake.write_bytes(b"fake")
    cfg["douyin"]["sau_exe"] = str(fake)
    cfg["douyin"]["min_interval_sec"] = 0
    cfg["douyin"]["retry_backoff_sec"] = 0
    return fake


def _make_video(tmp_path: Path, content: bytes = b"mp4-bytes-1") -> Path:
    out_dir = tmp_path / "deliver"
    out_dir.mkdir(parents=True, exist_ok=True)
    mp4 = out_dir / "video.mp4"
    mp4.write_bytes(content)
    (out_dir / "发布简介署名.txt").write_text("BGM: Example Track (CC BY 4.0)", encoding="utf-8")
    return mp4


def test_metadata_title_tags_and_credit_desc(make_cfg, tmp_path):
    cfg = make_cfg(douyin={"default_tags": ["AI", "科技"], "title_max_chars": 30, "desc_max_chars": 200})
    mp4 = _make_video(tmp_path)
    job = {
        "id": "j-meta",
        "params": {"douyin_tags": "#芯片,AI, 人工智能 "},
        "artifacts": {"s3_script": {"title": "#这是一个非常非常长的作品标题，用来验证抖音三十字限制不会把钩子完全丢掉", "hook": "芯片速度翻倍！#"} },
    }
    meta = build_publish_metadata(cfg, job, mp4)
    assert len(meta["title"]) <= 30 and not meta["title"].startswith("#")
    assert meta["tags"] == ["芯片", "AI", "人工智能", "科技"]
    assert "BGM: Example Track" in meta["desc"]
    assert len(meta["desc"]) <= 200


def test_check_cookie_parses_exact_valid_line(make_cfg, tmp_path):
    cfg = make_cfg()
    _fake_sau(cfg, tmp_path)

    def ok_runner(cmd, timeout, log_path):
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text("loguru info\nvalid\n", encoding="utf-8")
        return {"returncode": 0, "timed_out": False, "output": "loguru info\nvalid\n", "log_file": str(log_path)}

    assert check_cookie(cfg, "main", runner=ok_runner)["valid"] is True

    def bad_runner(cmd, timeout, log_path):
        return {"returncode": 1, "timed_out": False, "output": "invalid\n", "log_file": str(log_path)}

    assert check_cookie(cfg, "main", runner=bad_runner)["valid"] is False


def test_upload_success_and_cross_job_dedup(make_cfg, db, tmp_path):
    cfg = make_cfg(douyin={"declaration": "内容由AI生成", "max_attempts": 2})
    _fake_sau(cfg, tmp_path)
    mp4 = _make_video(tmp_path)
    calls: list[list[str]] = []

    def runner(cmd, timeout, log_path):
        calls.append(cmd)
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text("", encoding="utf-8")
        if cmd[1:3] == ["douyin", "check"]:
            return {"returncode": 0, "timed_out": False, "output": "valid\n", "log_file": str(log_path)}
        assert "--headless" in cmd and "--declaration" in cmd
        assert "内容由AI生成" in cmd and cmd[cmd.index("--tags") + 1] == "AI,科技"
        return {"returncode": 0, "timed_out": False, "output": "Douyin video upload submitted\n", "log_file": str(log_path)}

    r1 = execute_douyin_upload(cfg, video_mp4=mp4, title="标题一", desc="简介", tags=["AI", "科技"],
                               job_id="job-1", runner=runner, db=db)
    assert r1["ok"] and r1["status"] == "submitted" and r1["attempts"] == 1
    assert db.get_douyin_publish(r1["video_sha256"], r1["account"])["status"] == "submitted"

    # 不同任务但成片字节完全相同 -> 命中台账去重，不再启动上传命令
    r2 = execute_douyin_upload(cfg, video_mp4=mp4, title="标题二", desc="简介", tags=["AI"],
                               job_id="job-2", runner=runner, db=db)
    assert r2["ok"] and r2["status"] == "already_submitted" and r2["deduplicated"] is True
    assert r2["original_job_id"] == "job-1"
    assert len([c for c in calls if c[1:3] == ["douyin", "upload-video"]]) == 1


def test_auth_invalid_does_not_call_upload(make_cfg, db, tmp_path):
    cfg = make_cfg()
    _fake_sau(cfg, tmp_path)
    mp4 = _make_video(tmp_path)
    calls = []

    def runner(cmd, timeout, log_path):
        calls.append(cmd)
        return {"returncode": 1, "timed_out": False, "output": "invalid\n", "log_file": str(log_path)}

    res = execute_douyin_upload(cfg, video_mp4=mp4, title="t", runner=runner, db=db)
    assert not res["ok"] and res["status"] == "auth_required"
    assert "douyin-login" in res["login_command"]
    assert len(calls) == 1 and calls[0][1:3] == ["douyin", "check"]


def test_timeout_marks_uncertain_and_blocks_blind_retry(make_cfg, db, tmp_path):
    cfg = make_cfg(douyin={"max_attempts": 3})
    _fake_sau(cfg, tmp_path)
    mp4 = _make_video(tmp_path)
    calls = []

    def runner(cmd, timeout, log_path):
        calls.append(cmd)
        if cmd[1:3] == ["douyin", "check"]:
            return {"returncode": 0, "timed_out": False, "output": "valid\n", "log_file": str(log_path)}
        return {"returncode": -1, "timed_out": True, "output": "", "log_file": str(log_path)}

    r1 = execute_douyin_upload(cfg, video_mp4=mp4, title="t", runner=runner, db=db)
    assert not r1["ok"] and r1["status"] == "uncertain"
    upload_calls_before = len([c for c in calls if c[1:3] == ["douyin", "upload-video"]])
    assert upload_calls_before == 1  # 超时绝不自动重试

    r2 = execute_douyin_upload(cfg, video_mp4=mp4, title="t", runner=runner, db=db)
    assert not r2["ok"] and r2["status"] == "uncertain"
    assert len([c for c in calls if c[1:3] == ["douyin", "upload-video"]]) == upload_calls_before  # 未发起新上传

    # 只有人工确认未发布后 force=True 才允许重发
    def good_runner(cmd, timeout, log_path):
        if cmd[1:3] == ["douyin", "check"]:
            return {"returncode": 0, "timed_out": False, "output": "valid\n", "log_file": str(log_path)}
        return {"returncode": 0, "timed_out": False, "output": "Douyin video upload submitted", "log_file": str(log_path)}

    r3 = execute_douyin_upload(cfg, video_mp4=mp4, title="t", force=True, runner=good_runner, db=db)
    assert r3["ok"] and r3["status"] == "submitted"


def test_nonzero_failure_bounded_retry(make_cfg, db, tmp_path):
    cfg = make_cfg(douyin={"max_attempts": 3})
    _fake_sau(cfg, tmp_path)
    mp4 = _make_video(tmp_path)
    calls = []

    def runner(cmd, timeout, log_path):
        calls.append(cmd)
        if cmd[1:3] == ["douyin", "check"]:
            return {"returncode": 0, "timed_out": False, "output": "valid\n", "log_file": str(log_path)}
        return {"returncode": 1, "timed_out": False, "output": "selector timeout before publish", "log_file": str(log_path)}

    res = execute_douyin_upload(cfg, video_mp4=mp4, title="t", runner=runner, db=db)
    assert not res["ok"] and res["status"] == "failed" and res["attempts"] == 3
    assert len([c for c in calls if c[1:3] == ["douyin", "upload-video"]]) == 3


def test_pipeline_s9_failure_does_not_fail_or_rerender_video(make_cfg, db, tmp_path, monkeypatch):
    import zk.pipeline as pipe_mod
    import zk.s9_publish as s9_mod

    cfg = make_cfg(douyin={"enabled": True})
    ctx_job = db.create_job("j-s9-safe", {"publish_douyin": True}, job_type="topic")
    ctx = StageContext(cfg, db, ctx_job)

    def fake_s8(c):
        out_dir = tmp_path / "s8_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        mp4 = out_dir / "video.mp4"
        mp4.write_bytes(b"delivered")
        return {"ok": True, "video_mp4": str(mp4), "out_dir": str(out_dir)}

    monkeypatch.setitem(pipe_mod.STAGE_FUNCS, "s8_deliver", fake_s8)
    monkeypatch.setattr(s9_mod, "execute_douyin_upload", lambda *a, **kw: {"ok": False, "status": "auth_required", "error": "cookie expired"})

    hist = tmp_path / "hist.json"
    job = _run_video_stages(ctx, hist, [], start_idx=VIDEO_STAGES.index("s8_deliver"))
    assert job["status"] == "succeeded"
    assert job["retries"] == 0
    assert job["artifacts"]["s8_deliver"]["video_mp4"].endswith("video.mp4")
    assert job["artifacts"]["s9_publish"]["status"] == "auth_required"
    assert Path(job["artifacts"]["s9_publish"] and ctx.job_dir and Path(ctx.job_dir) / "09_publish" / "publish_result.json").exists()

    # 断点续跑 s9 会保留 s8_deliver 产物
    from zk.pipeline import resume_job
    ctx_job2 = resume_job(cfg, db, "j-s9-safe", from_stage="s9_publish")
    assert ctx_job2["status"] == "succeeded"
    assert ctx_job2["artifacts"]["s8_deliver"]["video_mp4"].endswith("video.mp4")


def test_s9_stage_skips_when_disabled(make_ctx):
    ctx = make_ctx(job_overrides={"params": {}})
    res = s9_publish(ctx)
    assert res["ok"] and res["skipped"] and res["status"] == "skipped"


def test_http_post_publish_flag_passthrough(make_cfg, tmp_path):
    from run import build_http_server
    import threading

    cfg = make_cfg()
    db = JobDB(str(tmp_path / "http.db"))
    httpd = build_http_server(cfg, db, host="127.0.0.1", port=0, token="")
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        port = httpd.server_address[1]
        for body in ({"material": "测试材料A", "publish_douyin": True}, {"source": "horizon", "top_n": 1, "publish_douyin": False}):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/jobs",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            saved = db.get_job(data["job_id"])
            expected = body["publish_douyin"]
            assert saved["params"]["publish_douyin"] is expected
    finally:
        httpd.shutdown()
        httpd.server_close()

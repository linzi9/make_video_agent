from __future__ import annotations

import os
from pathlib import Path

import pytest

from zk.db import JobDB
from zk.serial_horizon import run_horizon_crawl, run_serial_horizon
from zk.util import StageError


def _item(idx: int, score: float = 8.0) -> dict:
    return {
        "title": f"新闻标题{idx}",
        "url": f"https://example.com/news/{idx}",
        "score": score,
        "section": "科技",
        "summary": f"第 {idx} 条新闻的事实摘要",
        "background": "",
        "source_line": "rss · test",
        "ref_urls": [f"https://example.com/news/{idx}"],
    }


def _cfg(tmp_path: Path) -> dict:
    return {
        "zk_root": str(tmp_path),
        "log_root": str(tmp_path / "logs"),
        "paths": {
            "horizon_dir": str(tmp_path / "xinwenhuoqu"),
            "horizon_summaries_dir": str(tmp_path / "xinwenhuoqu" / "data" / "summaries"),
        },
        "horizon": {"hours": 24, "top_n": 5, "crawl_timeout_sec": 60},
        "visuals": {"line": "B", "title_tag": "科技前沿"},
    }


def test_serial_one_item_per_cycle_and_qc_deliver_blocks_next_crawl(tmp_path):
    cfg = _cfg(tmp_path)
    db = JobDB(str(tmp_path / "queue.db"))
    events: list[str] = []
    crawl_calls = 0
    created_jobs: list[str] = []

    def fake_crawl(_cfg):
        nonlocal crawl_calls
        crawl_calls += 1
        events.append(f"crawl_{crawl_calls}")
        # 每次候选池里故意放 5 条，验证程序只挑 1 条
        return {"items": [_item(10, 8.0), _item(11, 7.5), _item(12, 7.2), _item(13, 7.1), _item(14, 7.0)]}

    def fake_exec(_cfg, _db, job):
        jid = job["id"]
        created_jobs.append(jid)
        assert job["type"] == "topic"
        assert job["params"]["publish_douyin"] is False  # 强制不走 sau
        # 模拟生产 + 审核质检 + 交付同步阻塞：返回前才落 QC 通过与交付结果
        events.append(f"produce_start:{jid}")
        events.append(f"qc_deliver_done:{jid}")
        job["status"] = "succeeded"
        job["stage"] = "s8_deliver"
        job["artifacts"] = {
            "s7_qc": {"passed": True, "issues": []},
            "s8_deliver": {"video_mp4": str(tmp_path / f"{jid}.mp4"), "out_dir": str(tmp_path / "out" / jid)},
            "s9_publish": {"ok": True, "skipped": True, "status": "skipped"},
        }
        _db.save_job(job)
        return job

    res = run_serial_horizon(
        cfg, db, cycles=2, crawl_fresh=True,
        crawl_fn=fake_crawl, execute_fn=fake_exec,
    )
    assert len(res) == 2 and all(r["status"] == "succeeded" and r["qc_passed"] for r in res)
    assert all(r["sau_uploaded"] is False for r in res)
    # 两轮总共只建 2 个 topic 任务，没有 horizon_batch 扇出
    assert len(db.list_jobs(limit=50)) == 2
    assert db.list_jobs(limit=50)[0]["type"] == "topic"
    assert len(created_jobs) == 2
    j1, j2 = created_jobs
    assert events == [
        "crawl_1",
        f"produce_start:{j1}",
        f"qc_deliver_done:{j1}",
        "crawl_2",
        f"produce_start:{j2}",
        f"qc_deliver_done:{j2}",
    ]


def test_second_cycle_never_repeats_already_used_news(tmp_path):
    cfg = _cfg(tmp_path)
    db = JobDB(str(tmp_path / "queue.db"))
    pool = [_item(1, 8.0), _item(2, 7.5)]
    seen_topics: list[str] = []

    def fake_crawl(_cfg):
        return {"items": list(pool)}

    def fake_exec(_cfg, _db, job):
        seen_topics.append(job["params"]["topic"])
        job["status"] = "succeeded"
        job["artifacts"] = {"s7_qc": {"passed": True}, "s8_deliver": {"video_mp4": "a.mp4"}}
        return job

    run_serial_horizon(
        cfg, db, cycles=3, crawl_fresh=True,
        crawl_fn=fake_crawl, execute_fn=fake_exec,
    )
    assert seen_topics == ["新闻标题1", "新闻标题2"]  # 第 3 轮没有未用新闻，不再重复选
    # 跨进程重启（新建 JobDB 连接同一库）也不能重复
    db2 = JobDB(str(tmp_path / "queue.db"))
    res4 = run_serial_horizon(
        cfg, db2, cycles=1, crawl_fresh=True,
        crawl_fn=fake_crawl, execute_fn=fake_exec,
    )
    assert res4[0]["status"] == "no_fresh_topic"
    assert len(seen_topics) == 2


def test_same_story_reworded_title_or_tracking_url_is_deduped(tmp_path):
    cfg = _cfg(tmp_path)
    db = JobDB(str(tmp_path / "queue.db"))
    chosen: list[str] = []

    def fake_exec(_cfg, _db, job):
        chosen.append(job["params"]["topic"])
        job["status"] = "succeeded"
        job["artifacts"] = {"s7_qc": {"passed": True}, "s8_deliver": {"video_mp4": "c.mp4"}}
        return job

    # 第 1 轮做了一条 OpenAI GPT-5.4 新闻
    run1 = [
        _item(99, 9.0),
        {**_item(1, 9.0), "title": "OpenAI 正式发布 GPT-5.4 推理模型", "url": "https://www.openai.com/blog/gpt-5-4?utm_source=google"},
    ]
    run1[0] = {**run1[1]}
    run_serial_horizon(cfg, db, cycles=1, crawl_fn=lambda _c: {"items": run1}, execute_fn=fake_exec)
    assert len(chosen) == 1

    # 第 2 轮日报里：同一新闻换了标题措辞 + 带了 utm 追踪参数 / www 前缀，外加一条真正的新新闻
    run2 = [
        {**_item(2, 9.2), "title": "OpenAI 推出 GPT-5.4 全新推理模型", "url": "https://openai.com/blog/gpt-5-4/"},
        {**_item(3, 8.1), "title": "Anthropic 发布 Claude 企业安全白皮书"},
    ]
    res2 = run_serial_horizon(cfg, db, cycles=1, crawl_fn=lambda _c: {"items": run2}, execute_fn=fake_exec)
    assert res2[0]["status"] == "succeeded"
    assert len(chosen) == 2 and chosen[1] == "Anthropic 发布 Claude 企业安全白皮书"

    # 第 3 轮只剩同题换链接（追踪参数+尾斜杠）与已做过的标题，全部拦截，绝不再做重复视频
    run3 = [
        {**_item(4, 9.5), "title": "OpenAI 正式发布 GPT-5.4 推理模型！", "url": "https://www.openai.com/blog/gpt-5-4/?utm_campaign=daily"},
    ]
    res3 = run_serial_horizon(cfg, db, cycles=1, crawl_fn=lambda _c: {"items": run3}, execute_fn=fake_exec)
    assert res3[0]["status"] == "no_fresh_topic"
    assert len(chosen) == 2


def test_qc_failure_recorded_and_next_crawl_only_after_round_end(tmp_path):
    cfg = _cfg(tmp_path)
    db = JobDB(str(tmp_path / "queue.db"))
    events: list[str] = []
    idx = 0

    def fake_crawl(_cfg):
        nonlocal idx
        idx += 1
        events.append(f"crawl_{idx}")
        return {"items": [_item(idx * 100)]}

    def fake_exec(_cfg, _db, job):
        ok = job["params"]["topic"] != "新闻标题100"
        job["status"] = "succeeded" if ok else "failed"
        job["error"] = "" if ok else "自动质检未通过：字幕遮挡"
        job["artifacts"] = {"s7_qc": {"passed": ok, "issues": [] if ok else ["字幕遮挡"]}}
        events.append(f"round_end:{job['id']}")
        return job

    res = run_serial_horizon(
        cfg, db, cycles=2, crawl_fresh=True,
        crawl_fn=fake_crawl, execute_fn=fake_exec,
    )
    assert res[0]["status"] == "failed" and res[0]["qc_passed"] is False and res[0]["qc_issues"] == ["字幕遮挡"]
    assert res[1]["status"] == "succeeded"
    j1 = res[0]["job_id"]
    assert events.index("crawl_2") > events.index(f"round_end:{j1}")


def test_run_horizon_crawl_never_silently_reuses_stale_report(tmp_path):
    cfg = _cfg(tmp_path)
    sdir = Path(cfg["paths"]["horizon_summaries_dir"])
    hdir = Path(cfg["paths"]["horizon_dir"])
    sdir.mkdir(parents=True)
    hdir.mkdir(parents=True, exist_ok=True)
    stale = sdir / "horizon-2020-01-01-zh.md"
    stale.write_text('<a id="item-1"></a>\n### [旧闻](https://example.com/old) ⭐️ 9/10\n\n旧摘要\n\n---\n', encoding="utf-8")
    old_time = 1_500_000_000
    os.utime(stale, (old_time, old_time))

    # 即便子进程返回码为 0，但没有写出新日报也直接报错，不拿旧闻糊弄
    with pytest.raises(StageError, match="未产出本轮新日报"):
        run_horizon_crawl(cfg, runner=lambda *a, **k: {"returncode": 0, "timed_out": False, "output": "", "log_file": "x"})

    def fake_runner(cmd, timeout, log_path, **kwargs):
        report = sdir / "horizon-2026-12-24-zh.md"
        report.write_text('<a id="item-9"></a>\n### [今日新热点](https://example.com/new) ⭐️ 8.5/10\n\n新摘要内容\n\n---\n', encoding="utf-8")
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text("ok", encoding="utf-8")
        return {"returncode": 0, "timed_out": False, "output": "ok", "log_file": str(log_path)}

    res = run_horizon_crawl(cfg, runner=fake_runner)
    assert res["candidates"] == 1 and res["items"][0]["title"] == "今日新热点"


def test_crawl_timeout_falls_back_to_latest_report_without_stalling(tmp_path):
    cfg = _cfg(tmp_path)
    sdir = Path(cfg["paths"]["horizon_summaries_dir"])
    sdir.mkdir(parents=True)
    (sdir / "horizon-2026-12-24-zh.md").write_text(
        '<a id="item-1"></a>\n### [兜底热点](https://example.com/fallback) ⭐️ 8.5/10\n\n兜底摘要内容\n\n---\n',
        encoding="utf-8",
    )
    db = JobDB(str(tmp_path / "queue.db"))

    def failing_crawl(_cfg):
        raise StageError("Horizon 现场爬取超时 timed_out=True")

    def fake_exec(_cfg, _db, job):
        job["status"] = "succeeded"
        job["artifacts"] = {"s7_qc": {"passed": True}, "s8_deliver": {"video_mp4": "b.mp4"}}
        return job

    res = run_serial_horizon(
        cfg, db, cycles=1, crawl_fresh=True,
        crawl_fn=failing_crawl, execute_fn=fake_exec,
    )
    assert res[0]["status"] == "succeeded"
    assert db.list_jobs(limit=1)[0]["params"]["topic"] == "兜底热点"


def test_crawl_timeout_without_any_report_sleeps_at_most_60s(tmp_path, monkeypatch):
    import zk.serial_horizon as sh

    cfg = _cfg(tmp_path)
    cfg["horizon"]["idle_retry_sleep_sec"] = 900
    db = JobDB(str(tmp_path / "queue.db"))
    sleeps: list[float] = []
    monkeypatch.setattr(sh, "_wait_interruptible", lambda s, stop_event=None: sleeps.append(s))

    res = run_serial_horizon(
        cfg, db, cycles=2, crawl_fresh=True,
        crawl_fn=lambda _c: (_ for _ in ()).throw(StageError("timeout")),
        execute_fn=lambda *a: (_ for _ in ()).throw(AssertionError("should not produce")),
    )
    assert len(res) == 2 and all(r["status"] == "crawl_error" for r in res)
    assert len(sleeps) == 1 and sleeps[0] <= 60.0

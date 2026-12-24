"""SQLite 任务队列、流水线回退状态机、Horizon 报告解析与 JSON/env 工具测试。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from zk.db import JobDB
from zk.pipeline import VIDEO_STAGES, _rollback_index, resume_job
from zk.s12_trigger_topics import parse_horizon_report
from zk.util import StageError, extract_json, read_env_file


@pytest.fixture
def db(tmp_path):
    return JobDB(str(tmp_path / "jobs.db"))


def test_db_create_get_save_roundtrip(db):
    job = db.create_job("j1", {"material": "hello", "n": 1}, job_type="topic")
    assert job["status"] == "pending" and job["stage"] == "s1_trigger"
    assert job["params"] == {"material": "hello", "n": 1}

    job["status"] = "succeeded"
    job["artifacts"] = {"s8_deliver": {"video_mp4": "/tmp/a.mp4"}}
    db.save_job(job)
    got = db.get_job("j1")
    assert got["status"] == "succeeded"
    assert got["artifacts"]["s8_deliver"]["video_mp4"] == "/tmp/a.mp4"
    assert db.get_job("missing") is None


def test_db_claim_next_job_fifo_and_no_double_claim(db):
    db.create_job("a", {})
    time.sleep(0.01)
    db.create_job("b", {})
    first = db.claim_next_job()
    assert first["id"] == "a" and first["status"] == "running"
    second = db.claim_next_job()
    assert second["id"] == "b"
    assert db.claim_next_job() is None


def test_db_topic_history_dedup(db):
    assert db.is_topic_used("fp-1") is False
    db.mark_topic_used("fp-1", "j1", "标题1")
    assert db.is_topic_used("fp-1") is True


def test_db_list_jobs_status_filter(db):
    db.create_job("j1", {})
    db.create_job("j2", {})
    j2 = db.get_job("j2")
    j2["status"] = "failed"
    db.save_job(j2)
    assert len(db.list_jobs(status="failed")) == 1
    assert len(db.list_jobs(limit=50)) == 2


@pytest.mark.parametrize(
    "stage,expected_name",
    [
        ("s5_visuals", "s5_visuals"),
        ("s6_render", "s5_visuals"),
        ("s7_qc", "s5_visuals"),
        ("s4_tts", "s4_tts"),
        ("s3_script", "s3_script"),
    ],
)
def test_rollback_index(stage, expected_name):
    assert _rollback_index(stage) == VIDEO_STAGES.index(expected_name)


def test_resume_job_validates_job_and_stage(db, make_cfg):
    cfg = make_cfg()
    with pytest.raises(StageError, match="任务不存在"):
        resume_job(cfg, db, "no-such-id", from_stage="s3_script")
    db.create_job("j-ok", {})
    with pytest.raises(StageError, match="from_stage"):
        resume_job(cfg, db, "j-ok", from_stage="s99_nonexistent")


def test_parse_horizon_report(tmp_path):
    md = """# Horizon 日报

## 科技新闻

<a id="item-abc"></a>
### [国产新模型发布](https://example.com/news/1) ⭐️ 8.6/10

这是一条介绍国产新模型能力的摘要正文，参数提升明显。

**「背景」** 国产大模型竞争激烈。

rss · 某科技媒体

<details><summary>原文</summary>
<ul>
<li><a href="https://example.com/ref-a">来源A</a></li>
<li><a href="https://example.com/ref-b">来源B</a></li>
</ul>
</details>

---
"""
    p = tmp_path / "horizon.md"
    p.write_text(md, encoding="utf-8")
    items = parse_horizon_report(p)
    assert len(items) == 1
    it = items[0]
    assert it["title"] == "国产新模型发布"
    assert it["url"] == "https://example.com/news/1"
    assert it["score"] == 8.6
    assert it["section"] == "科技新闻"
    assert "国产新模型能力" in it["summary"]
    assert "国产大模型竞争激烈" in it["background"]
    assert it["ref_urls"] == ["https://example.com/ref-a", "https://example.com/ref-b"]


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('前置说明\n```json\n{"slides": [1, 2]}\n```\n后置说明') == {"slides": [1, 2]}
    assert extract_json('结果如下：\n[1, 2, 3]\n完毕') == [1, 2, 3]
    with pytest.raises(ValueError):
        extract_json("完全没有任何 JSON 的文本")


def test_read_env_file_handles_comments_and_quotes(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# comment\n\nOPENAI_API_KEY="abc-123"\nTOKEN=\'xyz\'\nBAD_LINE_WITHOUT_EQ\n', encoding="utf-8")
    env = read_env_file(f)
    assert env == {"OPENAI_API_KEY": "abc-123", "TOKEN": "xyz"}
    assert read_env_file(Path(tmp_path) / "missing.env") == {}

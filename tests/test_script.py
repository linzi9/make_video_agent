"""口播稿提取、分句、内置 LLM 文案生成器与字数锁定流程测试（全部 mock，不联网）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import zk.s3_script as s3
from zk.util import StageError


def test_extract_script_body_labeled_markdown():
    md = "**标题**：芯片圈大事件\n选用钩子：国产算力又下一城\n**口播正文**：\n第一段内容。\n\n第二段收尾互动？"
    body, title, hook = s3.extract_script_body(md)
    assert title == "芯片圈大事件"
    assert hook == "国产算力又下一城"
    assert body == "第一段内容。\n\n第二段收尾互动？"


def test_extract_script_body_plain_text_without_labels():
    md = "选用博主：某位博主\n预计时长：60秒\n今天这条消息值得聊聊。\n第二句话收尾。"
    body, title, hook = s3.extract_script_body(md)
    assert body == "今天这条消息值得聊聊。\n第二句话收尾。"
    assert title == "" and hook == ""


def test_split_sentences_merges_tiny_fragments():
    sents = s3.split_sentences("这是一条足够长的正文句子内容呢。好。你觉得未来会怎样？")
    assert len(sents) == 2
    assert sents[0].endswith("好。")
    assert sents[1] == "你觉得未来会怎样？"


def test_generate_script_builtin_wraps_plain_output(monkeypatch, make_cfg):
    captured = {}

    def fake_llm(cfg, messages, **kwargs):
        captured["messages"] = messages
        return "纯文本口播内容，没有标题标签，但包含足够的事实描述。"

    monkeypatch.setattr(s3, "llm_complete", fake_llm)
    md = s3.generate_script_builtin(make_cfg(), "原始材料")
    body, title, _ = s3.extract_script_body(md)
    assert title == "今日要点"
    assert body.startswith("纯文本口播内容")
    assert "240" in str(captured["messages"])


def _body_with_cjk(n: int) -> str:
    unit = "国产芯片性能持续提升"
    return (unit * ((n // len(unit)) + 2))[:n]


def test_s3_script_builtin_locks_script_and_hash(make_ctx):
    long_body = _body_with_cjk(250)
    ctx = make_ctx(copywriter={"method": "builtin", "min_cjk": 200, "max_cjk": 345})

    import zk.s3_script as mod
    orig = mod.llm_complete
    mod.llm_complete = lambda *a, **k: f"**标题**：测试标题\n选用钩子：测试钩子\n**口播正文**：\n{long_body}"
    try:
        res = s3.s3_script(ctx)
    finally:
        mod.llm_complete = orig

    txt = Path(res["script_txt"]).read_text(encoding="utf-8")
    assert res["sha256"] == hashlib.sha256(txt.encode("utf-8")).hexdigest()
    assert 200 <= res["cjk_chars"] <= 345
    lock = json.loads(Path(res["lock_json"]).read_text(encoding="utf-8"))
    assert lock["method"] == "builtin"
    assert lock["title"] == "测试标题"


def test_s3_script_polishes_short_script_via_llm(monkeypatch, make_ctx):
    calls = []
    polished_text = _body_with_cjk(260)

    def fake_llm(cfg, messages, **kwargs):
        calls.append(messages[-1]["content"])
        if len(calls) == 1:
            return "**标题**：T\n**口播正文**：\n太短的一段口播。"
        return polished_text

    monkeypatch.setattr(s3, "llm_complete", fake_llm)
    ctx = make_ctx(copywriter={"method": "builtin", "min_cjk": 200, "max_cjk": 345})
    res = s3.s3_script(ctx)
    lock = json.loads(Path(res["lock_json"]).read_text(encoding="utf-8"))
    assert lock["polished_for_length"] is True
    assert len(calls) == 2  # 1 次生成 + 1 次字数微调


def test_s3_script_auto_falls_back_to_builtin_when_external_missing(monkeypatch, make_ctx, tmp_path):
    def fake_llm(cfg, messages, **kwargs):
        return f"**标题**：自动回退标题\n**口播正文**：\n{_body_with_cjk(230)}"

    monkeypatch.setattr(s3, "llm_complete", fake_llm)
    missing_mcp = str(tmp_path / "not_exist_mcp.py")
    ctx = make_ctx(
        copywriter={"method": "auto", "min_cjk": 200, "max_cjk": 345},
        paths={"copywriter_mcp": missing_mcp, "mcp_python": "python"},
    )
    res = s3.s3_script(ctx)
    lock = json.loads(Path(res["lock_json"]).read_text(encoding="utf-8"))
    assert lock["method"] == "builtin(auto)"
    assert ctx.cfg["paths"]["copywriter_mcp"] == missing_mcp


def test_s3_script_auto_fallback_on_external_error(monkeypatch, make_ctx, tmp_path):
    mcp_file = tmp_path / "mcp_server.py"
    mcp_file.write_text("# stub", encoding="utf-8")
    mcp_dir = tmp_path
    mcp_py = tmp_path / "python.exe"
    mcp_py.write_text("stub", encoding="utf-8")

    monkeypatch.setattr(s3, "run_cmd", lambda *a, **k: (_ for _ in ()).throw(StageError("CLI broken")))
    monkeypatch.setattr(s3, "llm_complete", lambda *a, **k: f"**标题**：兜底\n**口播正文**：\n{_body_with_cjk(230)}")
    ctx = make_ctx(
        copywriter={"method": "auto", "min_cjk": 200, "max_cjk": 345},
        paths={"copywriter_mcp": str(mcp_file), "copywriter_dir": str(mcp_dir), "mcp_python": str(mcp_py)},
    )
    res = s3.s3_script(ctx)
    lock = json.loads(Path(res["lock_json"]).read_text(encoding="utf-8"))
    assert lock["method"] == "builtin(fallback)"


def test_s3_script_rejects_empty_material(make_ctx):
    ctx = make_ctx(job_overrides={"params": {"material": "   "}})
    with pytest.raises(StageError, match="输入材料为空"):
        s3.s3_script(ctx)


def test_s3_script_raises_when_llm_returns_blank(monkeypatch, make_ctx):
    monkeypatch.setattr(s3, "llm_complete", lambda *a, **k: "   \n ")
    ctx = make_ctx(copywriter={"method": "builtin"})
    with pytest.raises(StageError):
        s3.s3_script(ctx)

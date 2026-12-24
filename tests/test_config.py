"""Pydantic 启动配置校验、LLM 密钥优先级解析测试。"""
from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from zk.config import load_config, validate_config
from zk.util import StageError, llm_credentials


def test_empty_config_gets_defaults():
    cfg = validate_config({})
    assert cfg["video"]["width"] == 1920
    assert cfg["video"]["height"] == 1080
    assert cfg["copywriter"]["method"] == "auto"
    assert cfg["server"]["allow_http_material_file"] is False
    assert cfg["paths"]["node_exe"] == "node"


@pytest.mark.parametrize("bad_width", [0, -1920])
def test_rejects_invalid_width(bad_width):
    with pytest.raises(ValidationError):
        validate_config({"video": {"width": bad_width}})


def test_rejects_unknown_copywriter_method():
    with pytest.raises(ValidationError):
        validate_config({"copywriter": {"method": "magic"}})


def test_rejects_inverted_cjk_range():
    with pytest.raises(ValidationError):
        validate_config({"copywriter": {"min_cjk": 400, "max_cjk": 300}})


def test_rejects_inverted_duration_range():
    with pytest.raises(ValidationError):
        validate_config({"video": {"min_duration": 200, "max_duration": 100}})


def test_visual_line_b_only_after_a_line_removal():
    assert validate_config({"visuals": {"line": "b"}})["visuals"]["line"] == "B"
    assert validate_config({})["visuals"]["line"] == "B"
    with pytest.raises(ValidationError):
        validate_config({"visuals": {"line": "A"}})
    with pytest.raises(ValidationError):
        validate_config({"visuals": {"line": "Z"}})


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_server_port_out_of_bounds(port):
    with pytest.raises(ValidationError):
        validate_config({"server": {"port": port}})


def test_extra_custom_fields_preserved():
    cfg = validate_config({"my_custom_block": {"foo": 123}, "motion": {"creator_name": "测试"}})
    assert cfg["my_custom_block"]["foo"] == 123
    assert cfg["motion"]["creator_name"] == "测试"


def test_load_config_sets_runtime_paths_and_env_override(tmp_path, monkeypatch):
    cfg_file = tmp_path / "my_config.json"
    cfg_file.write_text(json.dumps({"video": {"width": 1080, "height": 1920}}), encoding="utf-8")
    monkeypatch.setenv("ZK_CONFIG", str(cfg_file))
    cfg = load_config()
    assert cfg["_config_path"] == str(cfg_file.resolve())
    assert cfg["video"]["width"] == 1080
    assert cfg["paths"]["main_python"]
    assert cfg["db_path"].endswith("queue.db")


def test_load_config_rejects_non_object_json(tmp_path):
    f = tmp_path / "bad.json"
    f.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(f)


def test_llm_credentials_env_priority_over_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('OPENAI_API_KEY="file-key"\nOPENAI_BASE_URL=https://file.example/v1\n', encoding="utf-8")
    cfg = {"paths": {"copywriter_env_file": str(env_file)}}
    monkeypatch.setenv("ZK_LLM_API_KEY", "env-key")
    monkeypatch.setenv("ZK_LLM_BASE_URL", "https://env.example/v1/")
    assert llm_credentials(cfg) == ("env-key", "https://env.example/v1")
    monkeypatch.delenv("ZK_LLM_API_KEY", raising=False)
    monkeypatch.delenv("ZK_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert llm_credentials(cfg) == ("file-key", "https://file.example/v1")


def test_llm_credentials_missing_key_raises(tmp_path, monkeypatch):
    for k in ("ZK_LLM_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(StageError, match="未找到 LLM API Key"):
        llm_credentials({"paths": {"copywriter_env_file": str(tmp_path / "absent.env")}})

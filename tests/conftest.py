"""测试公共辅助函数（全部使用临时目录，不触碰仓库真实 config.json 和运行产物）。"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from zk.config import validate_config
from zk.pipeline import StageContext

REPO_ROOT = Path(__file__).resolve().parents[1]


def base_raw_cfg(tmp_path: Path, **overrides) -> dict:
    raw = {
        "paths": {
            "main_python": "python",
            "mcp_python": "python",
            "ffmpeg": "ffmpeg",
            "ffprobe": "ffprobe",
            "fonts_dir": str(tmp_path),
            "copywriter_env_file": str(tmp_path / "nonexistent.env"),
        },
        "video": {"width": 1920, "height": 1080, "fps": 30},
        "copywriter": {
            "method": "builtin",
            "min_cjk": 210,
            "max_cjk": 345,
            "target_min": 240,
            "target_max": 320,
            "timeout_sec": 60,
        },
        "llm": {"fast_text_model": "mock-model", "vlm_model": "mock-vlm"},
        "server": {"host": "127.0.0.1", "port": 8780, "api_token": ""},
        "visuals": {"line": "B", "reelmimic_root": str(REPO_ROOT / "reelmimic")},
        "motion": {"enabled": False},
        "tts": {"voice": "zh-CN-YunxiNeural"},
    }
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(raw.get(k), dict):
            merged = dict(raw[k])
            merged.update(v)
            raw[k] = merged
        else:
            raw[k] = v
    return raw


@pytest.fixture
def make_cfg(tmp_path):
    def _factory(**overrides) -> dict:
        cfg = validate_config(copy.deepcopy(base_raw_cfg(tmp_path, **overrides)))
        cfg["zk_root"] = str(REPO_ROOT)
        cfg["jobs_root"] = str(tmp_path / "jobs")
        cfg["out_root"] = str(tmp_path / "out")
        cfg["data_root"] = str(tmp_path / "data")
        cfg["log_root"] = str(tmp_path / "logs")
        Path(cfg["jobs_root"]).mkdir(parents=True, exist_ok=True)
        return cfg

    return _factory


@pytest.fixture
def make_ctx(make_cfg, tmp_path):
    def _factory(job_overrides: dict | None = None, **cfg_overrides) -> StageContext:
        cfg = make_cfg(**cfg_overrides)
        job = {
            "id": "test-job-001",
            "type": "topic",
            "status": "running",
            "stage": "s3_script",
            "retries": 0,
            "params": {"material": "某科技公司发布新一代 AI 芯片，推理速度提升 2 倍，售价降低三成。"},
            "artifacts": {},
        }
        if job_overrides:
            job.update(job_overrides)
        return StageContext(cfg, db=None, job=job)

    return _factory

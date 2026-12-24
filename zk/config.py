from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ZK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ZK_ROOT / "config.json"


class _Base(BaseModel):
    # 保留未显式声明的扩展字段，保证老配置和第三方自定义字段完全兼容
    model_config = ConfigDict(extra="allow")


class PathsConfig(_Base):
    main_python: str = ""
    mcp_python: str = ""
    copywriter_dir: str = ""
    copywriter_mcp: str = ""
    copywriter_env_file: str = ""
    horizon_dir: str = ""
    horizon_mcp_exe: str = ""
    horizon_summaries_dir: str = ""
    video_deconstructor_cli: str = ""
    node_exe: str = "node"
    yt_dlp: str = "yt-dlp"
    ffmpeg: str = ""
    ffprobe: str = ""
    fonts_dir: str = ""


class VideoConfig(_Base):
    width: int = Field(default=1920, gt=0, le=7680)
    height: int = Field(default=1080, gt=0, le=7680)
    fps: int = Field(default=30, gt=0, le=120)
    min_duration: float = Field(default=25, gt=0)
    max_duration: float = Field(default=180, gt=0)
    crf: int = Field(default=20, ge=0, le=51)
    preset: str = "veryfast"
    encoder: str = "libx264"

    @model_validator(mode="after")
    def _check_duration_range(self):
        if self.min_duration > self.max_duration:
            raise ValueError("video.min_duration 不能大于 video.max_duration")
        return self


class CopywriterConfig(_Base):
    method: Literal["auto", "builtin", "mcp", "cli"] = "auto"
    min_cjk: int = Field(default=210, gt=0)
    max_cjk: int = Field(default=345, gt=0)
    target_min: int = Field(default=240, gt=0)
    target_max: int = Field(default=320, gt=0)
    timeout_sec: int = Field(default=300, gt=0)

    @model_validator(mode="after")
    def _check_cjk_range(self):
        if self.min_cjk >= self.max_cjk:
            raise ValueError("copywriter.min_cjk 必须小于 copywriter.max_cjk")
        if self.target_min > self.target_max:
            raise ValueError("copywriter.target_min 不能大于 copywriter.target_max")
        return self


class LlmConfig(_Base):
    fast_text_model: str = "glm-4-flash"
    vlm_model: str = "glm-4v-flash"


class ServerConfig(_Base):
    host: str = "127.0.0.1"
    port: int = Field(default=8780, ge=1, le=65535)
    api_token: str = ""
    # 默认禁止 HTTP 接口读取服务器本地文件路径（防任意文件读取）；本地 CLI --material-file 不受影响
    allow_http_material_file: bool = False
    material_root: str = ""

    @field_validator("api_token")
    @classmethod
    def _strip_token(cls, v: str) -> str:
        return (v or "").strip()


class VisualsConfig(_Base):
    line: str = "B"
    default_preset: str = "paper_tech"
    title_tag: str = "科技前沿"
    reelmimic_base_url: str = "http://127.0.0.1:4319"
    reelmimic_agent: str = "doubao"
    reelmimic_timeout_sec: int = Field(default=5400, gt=0)
    reelmimic_root: str = ""
    reelmimic_quality: str = "fast"
    reelmimic_no_reference: bool = True
    reelmimic_auto_start: bool = True
    reelmimic_max_media_images: int = Field(default=14, ge=0, le=50)

    @field_validator("line")
    @classmethod
    def _check_line(cls, v: str) -> str:
        v = (v or "B").strip().upper()
        if v != "B":
            raise ValueError("A 线已删除，visuals.line 仅支持 'B'（ReelMimic 外包画面）")
        return v


class QcConfig(_Base):
    max_retry_rounds: int = Field(default=1, ge=0, le=5)
    vlm_enabled: bool = True
    vlm_required: bool = False
    ocr_check: bool = True


class HorizonConfig(_Base):
    mode: str = "report"
    top_n: int = Field(default=1, ge=1, le=20)
    hours: int = Field(default=24, gt=0)
    threshold: float = 7.0
    mcp_timeout_sec: int = Field(default=1200, gt=0)
    serial: bool = True
    crawl_timeout_sec: int = Field(default=1200, gt=0)
    idle_retry_sleep_sec: float = Field(default=120.0, ge=0)
    cycle_interval_sec: float = Field(default=0.0, ge=0)


class DouyinConfig(_Base):
    enabled: bool = False
    sau_exe: str = "sau"
    sau_root: str = ""
    account: str = "default"
    headless: bool = True
    title_max_chars: int = Field(default=30, ge=5, le=30)
    desc_max_chars: int = Field(default=1000, ge=100, le=5000)
    default_tags: list[str] = Field(default_factory=lambda: ["AI", "人工智能", "科技"])
    max_tags: int = Field(default=8, ge=1, le=20)
    declaration: str = "内容由AI生成"
    collection: str = ""
    include_credit_desc: bool = True
    check_timeout_sec: int = Field(default=360, gt=0)
    upload_timeout_sec: int = Field(default=1800, gt=0)
    lock_timeout_sec: int = Field(default=3600, gt=0)
    max_attempts: int = Field(default=2, ge=1, le=5)
    retry_backoff_sec: float = Field(default=30, ge=0, le=3600)
    min_interval_sec: float = Field(default=120, ge=0, le=86400)
    debug: bool = False


class ZkConfig(_Base):
    paths: PathsConfig = Field(default_factory=PathsConfig)
    video: VideoConfig = Field(default_factory=VideoConfig)
    copywriter: CopywriterConfig = Field(default_factory=CopywriterConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    visuals: VisualsConfig = Field(default_factory=VisualsConfig)
    qc: QcConfig = Field(default_factory=QcConfig)
    horizon: HorizonConfig = Field(default_factory=HorizonConfig)
    douyin: DouyinConfig = Field(default_factory=DouyinConfig)
    schedule: dict = Field(default_factory=lambda: {"times": []})
    motion: dict = Field(default_factory=dict)


def _default_paths(paths_in: dict) -> dict:
    """为未显式填写的路径补齐合理的跨平台默认探测值（仅在原值为空时补）。"""
    paths = dict(paths_in or {})
    if not paths.get("main_python"):
        import sys
        paths["main_python"] = sys.executable
    if not paths.get("node_exe"):
        paths["node_exe"] = shutil.which("node") or "node"
    if not paths.get("ffmpeg"):
        paths["ffmpeg"] = shutil.which("ffmpeg") or "ffmpeg"
    if not paths.get("ffprobe"):
        paths["ffprobe"] = shutil.which("ffprobe") or "ffprobe"
    if not paths.get("fonts_dir"):
        bundled_fonts = ZK_ROOT / "fonts"
        if bundled_fonts.exists():
            paths["fonts_dir"] = str(bundled_fonts)
    return paths


def validate_config(raw: dict) -> dict:
    """用 Pydantic 校验配置结构、类型与关键取值范围，返回合并了默认值后的普通 dict。失败抛 ValidationError。"""
    model = ZkConfig.model_validate(raw)
    cfg = model.model_dump(mode="python")
    for key in ("schedule", "motion"):
        merged = dict(cfg.get(key) or {})
        merged.update(raw.get(key) or {})
        cfg[key] = merged
    cfg["paths"] = _default_paths(cfg.get("paths") or {})
    return cfg


def check_runtime_binaries(cfg: dict) -> list[str]:
    """返回缺失的外部命令/二进制说明列表（空列表表示通过）。用于 `run`/`worker`/`serve` 启动前检查。"""
    missing = []
    for key in ("ffmpeg", "ffprobe"):
        val = str((cfg.get("paths") or {}).get(key) or key)
        p = Path(val)
        ok = p.is_file() if (p.is_absolute() or len(p.parts) > 1) else bool(shutil.which(val))
        if not ok:
            missing.append(f"paths.{key}={val}（未找到可执行文件，请安装 FFmpeg 或在 config.json 中填写绝对路径）")
    return missing


def load_config(path: str | os.PathLike | None = None) -> dict:
    cfg_path = Path(path or os.environ.get("ZK_CONFIG") or DEFAULT_CONFIG).resolve()
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象：{cfg_path}")
    cfg = validate_config(raw)
    if not cfg["visuals"].get("reelmimic_root"):
        cfg["visuals"]["reelmimic_root"] = str(ZK_ROOT / "reelmimic")

    cfg["_config_path"] = str(cfg_path)
    cfg["zk_root"] = str(ZK_ROOT)
    for key, sub in [("jobs_root", "jobs"), ("out_root", "out"), ("data_root", "data"), ("log_root", "logs")]:
        p = ZK_ROOT / sub
        p.mkdir(parents=True, exist_ok=True)
        cfg[key] = str(p)
    cfg["db_path"] = str(Path(cfg["data_root"]) / "queue.db")
    return cfg

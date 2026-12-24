from __future__ import annotations

import json
import os
from pathlib import Path

ZK_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ZK_ROOT / "config.json"


def load_config(path: str | os.PathLike | None = None) -> dict:
    cfg_path = Path(path or os.environ.get("ZK_CONFIG") or DEFAULT_CONFIG).resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["_config_path"] = str(cfg_path)
    cfg["zk_root"] = str(ZK_ROOT)
    for key, sub in [("jobs_root", "jobs"), ("out_root", "out"), ("data_root", "data"), ("log_root", "logs")]:
        p = ZK_ROOT / sub
        p.mkdir(parents=True, exist_ok=True)
        cfg[key] = str(p)
    cfg["db_path"] = str(Path(cfg["data_root"]) / "queue.db")
    return cfg

"""总控状态机：串联 8 个生产阶段 + 可选第 9 阶段抖音投稿，统一处理超时、失败回退（最多重试 max_retry_rounds 次，绝不无限返工）与状态持久化。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .s12_trigger_topics import s1_trigger, s2_topics
from .s3_script import s3_script
from .s4_tts import s4_tts
from .hybrid_material import s4b_hybrid
from .s5_visuals import s5_visuals
from .s6_render import s6_render
from .s7_qc import s7_qc
from .s8_deliver import deliver_failure, s8_deliver
from .s9_publish import s9_publish
from .util import StageError

STAGE_FUNCS = {
    "s1_trigger": s1_trigger,
    "s2_topics": s2_topics,
    "s3_script": s3_script,
    "s4_tts": s4_tts,
    "s4b_hybrid": s4b_hybrid,
    "s5_visuals": s5_visuals,
    "s6_render": s6_render,
    "s7_qc": s7_qc,
    "s8_deliver": s8_deliver,
    "s9_publish": s9_publish,
}

VIDEO_STAGES = ["s3_script", "s4_tts", "s4b_hybrid", "s5_visuals", "s6_render", "s7_qc", "s8_deliver", "s9_publish"]


class StageContext:
    def __init__(self, cfg: dict, db, job: dict):
        self.cfg = cfg
        self.db = db
        self.job = job
        self.job_dir = str(Path(cfg["jobs_root"]) / job["id"])
        self.force_publish = False
        Path(self.job_dir).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def now() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def stage_dir(self, name: str) -> Path:
        p = Path(self.job_dir) / name
        p.mkdir(parents=True, exist_ok=True)
        return p


def _save(ctx: StageContext) -> None:
    ctx.db.save_job(ctx.job)


def _run_one_stage(ctx: StageContext, sname: str) -> dict:
    ctx.job["stage"] = sname
    _save(ctx)
    t0 = time.time()
    result = STAGE_FUNCS[sname](ctx)
    elapsed = round(time.time() - t0, 2)
    result["_elapsed_sec"] = elapsed
    ctx.job["artifacts"][sname] = result
    _save(ctx)
    print(f"[pipeline] {ctx.job['id']} {sname} 完成，用时 {elapsed}s", flush=True)
    return result


def _rollback_index(failed_stage: str) -> int:
    """QC 或画面/合成失败回退到 s5_visuals 重做画面；配音失败回退到 s4_tts；其余回到失败阶段本身。"""
    if failed_stage in ("s5_visuals", "s6_render", "s7_qc"):
        return VIDEO_STAGES.index("s5_visuals")
    if failed_stage == "s4_tts":
        return VIDEO_STAGES.index("s4_tts")
    return VIDEO_STAGES.index(failed_stage) if failed_stage in VIDEO_STAGES else 0


def execute_job(cfg: dict, db, job: dict) -> dict:
    ctx = StageContext(cfg, db, job)
    job["status"] = "running"
    job["error"] = None
    _save(ctx)
    history_path = Path(ctx.job_dir) / "run_history.json"
    history: list[dict] = []
    max_retries = int(cfg.get("qc", {}).get("max_retry_rounds", 1))

    try:
        # 阶段 1 & 2：触发与选题（选题扇出失败也允许在自身阶段重试 max_retries 次）
        for sname in ("s1_trigger", "s2_topics"):
            for attempt in range(max_retries + 1):
                try:
                    _run_one_stage(ctx, sname)
                    break
                except Exception as e:
                    history.append({"stage": sname, "attempt": attempt, "error": str(e), "at": ctx.now()})
                    if attempt >= max_retries:
                        raise
                    time.sleep(2)
        _write_history(history_path, history)

        s2_res = ctx.job["artifacts"]["s2_topics"]
        if ctx.job["type"] == "horizon_batch" or s2_res.get("fanout_only"):
            ctx.job["status"] = "succeeded"
            ctx.job["stage"] = "s2_topics"
            _save(ctx)
            return ctx.job

        return _run_video_stages(ctx, history_path, history, start_idx=0)
    except Exception as e:
        return _fail_job(ctx, e, history_path, history)


def _run_video_stages(ctx: StageContext, history_path: Path, history: list, start_idx: int = 0) -> dict:
    max_retries = int(ctx.cfg.get("qc", {}).get("max_retry_rounds", 1))
    idx = start_idx
    while idx < len(VIDEO_STAGES):
        sname = VIDEO_STAGES[idx]
        if sname == "s9_publish":
            # 投稿阶段与成片生产解耦：绝不回滚 s3–s8，也不因投稿失败把已交付视频判为失败。
            try:
                _run_one_stage(ctx, sname)
            except Exception as e:  # 兜底保护
                ctx.job["artifacts"][sname] = {"ok": False, "status": "internal_error", "error": str(e)[-1000:]}
                _save(ctx)
            idx += 1
            continue
        try:
            res = _run_one_stage(ctx, sname)
            if sname == "s7_qc" and not res.get("passed", False):
                raise StageError("自动质检未通过：" + "；".join(res.get("issues") or []))
            idx += 1
        except Exception as e:
            history.append({
                "stage": sname, "job_retries": ctx.job["retries"],
                "error": str(e)[-1500:], "at": ctx.now(),
            })
            _write_history(history_path, history)
            if ctx.job["retries"] >= max_retries:
                raise StageError(f"已达最大重试次数（{max_retries} 次），任务终止：{e}") from e
            ctx.job["retries"] += 1
            idx = _rollback_index(sname)
            for drop in VIDEO_STAGES[idx:]:
                ctx.job["artifacts"].pop(drop, None)
            print(f"[pipeline] {ctx.job['id']} 第 {ctx.job['retries']}/{max_retries} 次回退重试，从 {VIDEO_STAGES[idx]} 重跑", flush=True)
            _save(ctx)

    ctx.job["status"] = "succeeded"
    ctx.job["stage"] = "s8_deliver"
    ctx.job["error"] = None
    _save(ctx)
    _write_history(history_path, history)
    return ctx.job


def _fail_job(ctx: StageContext, e: Exception, history_path: Path, history: list) -> dict:
    ctx.job["status"] = "failed"
    ctx.job["error"] = str(e)[-3000:]
    _save(ctx)
    _write_history(history_path, history)
    fail_info = deliver_failure(ctx, str(e))
    ctx.job["artifacts"]["s8_failure"] = fail_info
    _save(ctx)
    print(f"[pipeline] {ctx.job['id']} 最终失败，已写错误报告：{fail_info.get('error_report')}", flush=True)
    return ctx.job


def resume_job(cfg: dict, db, job_id: str, from_stage: str = "s3_script", force_publish: bool = False) -> dict:
    """从指定阶段断点续跑（保留前面阶段的产物与哈希锁）。force_publish 仅作用于 s9_publish。"""
    job = db.get_job(job_id)
    if not job:
        raise StageError(f"任务不存在：{job_id}")
    if from_stage not in VIDEO_STAGES:
        raise StageError(f"from_stage 必须是 {VIDEO_STAGES} 之一")
    ctx = StageContext(cfg, db, job)
    ctx.force_publish = force_publish
    job_dir = Path(ctx.job_dir)
    history_path = job_dir / "run_history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    history.append({"event": f"manual_resume_from_{from_stage}", "at": ctx.now()})
    idx = VIDEO_STAGES.index(from_stage)
    for drop in VIDEO_STAGES[idx:]:
        job["artifacts"].pop(drop, None)
    job["retries"] = 0
    job["status"] = "running"
    job["error"] = None
    _save(ctx)
    try:
        return _run_video_stages(ctx, history_path, history, start_idx=idx)
    except Exception as e:
        return _fail_job(ctx, e, history_path, history)


def _write_history(path: Path, history: list[dict]) -> None:
    path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

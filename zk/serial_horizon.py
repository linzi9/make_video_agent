"""串行新闻单条模式：每轮只选/爬 1 条新闻，做完视频并通过审核质检/交付后，再爬下一条新闻。

与旧的 ``horizon_batch`` 一次性扇出多条子任务不同，这里在当前进程内同步执行 ``execute_job``，
``execute_job`` 顺序跑完 ``s3_script`` … ``s7_qc`` 审核质检与 ``s8_deliver`` 交付；串行模式强制给
任务写入 ``publish_douyin=False``，末端 ``s9_publish`` 直接跳过、绝不调用 ``sau``（规避抖音风控）。
只有当前这一轮审核质检/交付彻底结束后，下一轮新闻爬取才会启动。
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .s12_trigger_topics import build_item_material, fingerprint_of, parse_horizon_report
from .s9_publish import run_logged
from .util import StageError, new_job_id


def resolve_horizon_cli(cfg: dict) -> str:
    """定位 Horizon 命令行入口，优先 paths.horizon_cli，其次 horizon_dir/.venv 下的虚拟环境脚本。"""
    hdir = Path(cfg["paths"]["horizon_dir"]).resolve()
    explicit = str((cfg.get("paths") or {}).get("horizon_cli") or "").strip()
    if explicit:
        return explicit
    cand = (
        hdir / ".venv" / ("Scripts/horizon.exe" if os.name == "nt" else "bin/horizon")
    )
    if cand.is_file():
        return str(cand)
    return shutil.which("horizon") or "horizon"


def _latest_report_file(sdir: Path) -> Path | None:
    files = [p for p in sdir.glob("horizon-*-zh.md") if p.is_file()]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def run_horizon_crawl(cfg: dict, *, runner: Callable | None = None) -> dict:
    """同步执行一次 Horizon 现场抓取并解析最新中文日报；若本轮未生成新日报则报错，绝不偷用旧日报。"""
    hcfg = cfg.get("horizon") or {}
    hdir = Path(cfg["paths"]["horizon_dir"]).resolve()
    sdir = Path(cfg["paths"]["horizon_summaries_dir"])
    data_dir = hdir / "data"
    hours = int(hcfg.get("hours") or 24)
    timeout = float(hcfg.get("crawl_timeout_sec") or 1200)
    cli = resolve_horizon_cli(cfg)
    zk_root = Path(cfg.get("zk_root") or Path(__file__).resolve().parent.parent)
    log_dir = Path(cfg.get("log_root") or (zk_root / "logs")) / "horizon"
    ts = time.strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"crawl_{ts}_{int(time.time() * 1000) % 1000:03d}.log"
    cmd = [cli, "--hours", str(hours), "-d", str(data_dir), "-l", "INFO"]

    t0 = time.time()
    res = (runner or run_logged)(
        cmd, timeout, log_path, cwd=str(hdir), extra_env={"HORIZON_PATH": str(hdir)}
    )
    report = _latest_report_file(sdir)
    fresh_report = report is not None and report.stat().st_mtime >= (t0 - 5.0) and report.stat().st_size > 0
    elapsed = round(time.time() - t0, 2)
    if not fresh_report:
        raise StageError(
            f"Horizon 现场爬取未产出本轮新日报（rc={res.get('returncode')}，timed_out={res.get('timed_out')}，"
            f"耗时 {elapsed}s）。日志：{log_path}；尾部输出：{str(res.get('output') or '')[-600:]}"
        )
    items = parse_horizon_report(report)
    return {
        "ok": int(res.get("returncode") or 0) == 0,
        "returncode": res.get("returncode"),
        "report_file": str(report),
        "candidates": len(items),
        "items": items,
        "elapsed_sec": elapsed,
        "log_file": str(log_path),
    }


def load_latest_report_items(cfg: dict) -> tuple[list[dict], str]:
    """不现场爬取，直接读取当前最新一份 Horizon 中文日报（用于复用刚爬好的日报做单轮测试）。"""
    sdir = Path(cfg["paths"]["horizon_summaries_dir"])
    report = _latest_report_file(sdir)
    if report is None:
        raise StageError(f"Horizon 日报目录无中文日报：{sdir}")
    return parse_horizon_report(report), f"report:{report.name}"


def pick_one_fresh_item(db: Any, items: list[dict], exclude_fps: set[str] | None = None) -> dict | None:
    """从候选新闻中只取 1 条未做过的（按评分从高到低），绝不一次返回多条。"""
    exclude = exclude_fps or set()
    fresh = []
    for it in items:
        if not (it.get("title") or "").strip():
            continue
        fp = fingerprint_of(it.get("url", ""), it.get("title", ""))
        if fp in exclude or db.is_topic_used(fp):
            continue
        fresh.append((float(it.get("score") or 0.0), it))
    fresh.sort(key=lambda pair: pair[0], reverse=True)
    return fresh[0][1] if fresh else None


def _wait_interruptible(seconds: float, stop_event: Any = None) -> None:
    if seconds <= 0:
        return
    if stop_event is not None:
        stop_event.wait(seconds)
    else:
        time.sleep(seconds)


def run_serial_horizon(
    cfg: dict,
    db: Any,
    *,
    cycles: int = 1,
    crawl_fresh: bool = True,
    visual_line: str = "",
    execute_fn: Callable | None = None,
    crawl_fn: Callable[[dict], dict] | None = None,
    stop_event: Any = None,
    idle_sleep_sec: float | None = None,
    cycle_interval_sec: float | None = None,
) -> list[dict]:
    """串行跑「选/爬 1 条 → 生产 → 审核质检与交付完成 → 再爬下一条」，末端不走 sau 上传。

    - ``cycles=1``：只跑一轮完整流程后退出（默认）；
    - ``cycles<=0``：持续循环，直到 ``stop_event`` 被置位或收到 KeyboardInterrupt；
    - 每轮严格只创建 1 个 ``topic`` 任务，不经过 ``horizon_batch`` 扇出，因此即使配置了多个 worker 也不会并发多爬多做。
    """
    from .pipeline import execute_job

    exec_fn = execute_fn or execute_job
    hcfg = cfg.get("horizon") or {}
    idle_sleep = float(hcfg.get("idle_retry_sleep_sec", 120.0) if idle_sleep_sec is None else idle_sleep_sec)
    cycle_gap = float(hcfg.get("cycle_interval_sec", 0.0) if cycle_interval_sec is None else cycle_interval_sec)
    max_cycles = int(cycles)
    infinite = max_cycles <= 0

    results: list[dict] = []
    used_this_run: set[str] = set()
    cycle = 0
    while infinite or cycle < max_cycles:
        if stop_event is not None and stop_event.is_set():
            break
        cycle += 1

        # ① 爬取本轮新闻（严格等上一轮发布结束才会走到这里）
        try:
            if crawl_fresh:
                cres = (crawl_fn or run_horizon_crawl)(cfg)
                items, src = cres["items"], cres.get("report_file", "horizon_cli")
            else:
                items, src = load_latest_report_items(cfg)
        except Exception as e:
            summary = {"cycle": cycle, "status": "crawl_error", "error": str(e)[-1000:]}
            results.append(summary)
            print(f"[serial-horizon] 第 {cycle} 轮新闻爬取失败：{summary['error']}", flush=True)
            if not infinite:
                break
            _wait_interruptible(idle_sleep, stop_event)
            continue

        # ② 只选 1 条未做过的新闻
        it = pick_one_fresh_item(db, items, exclude_fps=used_this_run)
        if it is None:
            summary = {"cycle": cycle, "status": "no_fresh_topic", "source": src, "candidates": len(items)}
            results.append(summary)
            print(f"[serial-horizon] 第 {cycle} 轮无新的可选新闻（候选 {len(items)} 条），不建任务", flush=True)
            if not infinite:
                break
            _wait_interruptible(idle_sleep, stop_event)
            continue

        fp = fingerprint_of(it.get("url", ""), it.get("title", ""))
        params = {
            "trigger": f"serial_horizon_{src}",
            "material": build_item_material(it),
            "topic": it["title"],
            "reference_url": "",
            "reference_path": "",
            "visual_line": visual_line or cfg["visuals"]["line"],
            "title_tag": it.get("section") or cfg["visuals"].get("title_tag") or "科技前沿",
            "source_item": it,
            # 强制不启用 sau 自动投稿，规避抖音风控；末端只停在审核质检与交付
            "publish_douyin": False,
        }
        jid = new_job_id("zk")
        db.create_job(jid, params, job_type="topic")
        db.mark_topic_used(fp, jid, it["title"])
        used_this_run.add(fp)

        print(
            f"[serial-horizon] 第 {cycle} 轮只选 1 条：{it['title']}（{it.get('score')}/10），"
            f"任务 {jid} 开始生产与审核质检（不走 sau）",
            flush=True,
        )
        # ③ 同步阻塞跑完 s3…s8（s9 因 publish_douyin=False 直接跳过）；返回时审核质检与交付已完成
        job = exec_fn(cfg, db, db.get_job(jid))
        art = (job or {}).get("artifacts") or {}
        qc = art.get("s7_qc") or {}
        s8 = art.get("s8_deliver") or {}
        job_status = (job or {}).get("status", "")
        qc_passed = bool(qc.get("passed", False))
        cycle_ok = job_status == "succeeded" and qc_passed
        status = "succeeded" if cycle_ok else (job_status or "qc_failed")
        summary = {
            "cycle": cycle,
            "status": status,
            "job_status": job_status,
            "job_id": jid,
            "title": it["title"],
            "topic_url": it.get("url", ""),
            "score": it.get("score"),
            "source": src,
            "qc_passed": qc_passed,
            "qc_issues": qc.get("issues") or [],
            "video_mp4": s8.get("video_mp4") or "",
            "deliver_dir": s8.get("out_dir") or "",
            "sau_uploaded": False,
            "job_error": (job or {}).get("error") or "",
        }
        results.append(summary)
        print(
            f"[serial-horizon] 第 {cycle} 轮结束：status={status} qc_passed={qc_passed} "
            f"job={jid}，未调用 sau 上传；现在才允许进入下一轮新闻爬取",
            flush=True,
        )

        if not infinite:
            continue
        _wait_interruptible(cycle_gap, stop_event)

    return results

"""阶段 8：交付归档（out/<job_id>/video.mp4 + 文案 + 素材来源与授权清单 + 质检报告），失败时写错误报告并推送告警。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .util import http_json


def _write_assets_md(manifest_json: Path | None, dst_md: Path, extra: dict) -> None:
    lines = ["# 素材来源与授权清单", ""]
    if manifest_json and manifest_json.exists():
        data = json.loads(manifest_json.read_text(encoding="utf-8"))
        lines.append("| 资产项 | 来源 | 授权/版权说明 |")
        lines.append("|---|---|---|")
        for it in data.get("items", []):
            src = str(it.get("source", "")).replace("|", "/")
            lic = str(it.get("license", "")).replace("|", "/")
            lines.append(f"| {it.get('asset', '')} | {src} | {lic} |")
    lines += [
        "",
        "## 制作流程记录",
        f"- 任务 ID：{extra.get('job_id')}",
        f"- 生成时间：{extra.get('finished_at')}",
        f"- 口播稿 SHA256（锁定）：`{extra.get('script_sha256', '')}`",
        "",
        "> 说明：成片口播文字严格取自锁定的 script.txt，字幕与配音均由该文件生成。",
    ]
    dst_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def s8_deliver(ctx) -> dict:
    d = ctx.stage_dir("08_deliver")
    out_dir = Path(ctx.cfg["out_root"]) / ctx.job["id"]
    out_dir.mkdir(parents=True, exist_ok=True)

    s3 = ctx.job["artifacts"]["s3_script"]
    s6 = ctx.job["artifacts"]["s6_render"]
    s7 = ctx.job["artifacts"]["s7_qc"]
    s5 = ctx.job["artifacts"].get("s5_visuals") or {}

    video_dst = out_dir / "video.mp4"
    shutil.copy2(s6["video_mp4"], video_dst)
    shutil.copy2(s3["script_txt"], out_dir / "script.txt")
    shutil.copy2(s3["script_md"], out_dir / "script.md")
    shutil.copy2(ctx.job["artifacts"]["s4_tts"]["subtitles_ass"], out_dir / "subtitles.ass")
    shutil.copy2(ctx.job["artifacts"]["s4_tts"]["timeline_json"], out_dir / "timeline.json")
    shutil.copy2(s7["qc_report"], out_dir / "qc_report.json")
    shutil.copy2(s3["lock_json"], out_dir / "script.lock.json")
    credit_src = Path(s6["video_mp4"]).parent / "发布简介署名.txt"
    if credit_src.exists():
        shutil.copy2(credit_src, out_dir / "发布简介署名.txt")

    _write_assets_md(
        Path(s5["asset_manifest"]) if s5.get("asset_manifest") else None,
        out_dir / "ASSETS.md",
        {"job_id": ctx.job["id"], "finished_at": ctx.now(), "script_sha256": s3["sha256"]},
    )

    # 同步在工作目录留一份交付清单
    summary = {
        "job_id": ctx.job["id"],
        "status": "succeeded",
        "finished_at": ctx.now(),
        "out_dir": str(out_dir),
        "video_mp4": str(video_dst),
        "script_txt": str(out_dir / "script.txt"),
        "script_md": str(out_dir / "script.md"),
        "assets_md": str(out_dir / "ASSETS.md"),
        "qc_report": str(out_dir / "qc_report.json"),
        "cjk_chars": s3["cjk_chars"],
        "title": s3["title"],
        "retries_used": ctx.job["retries"],
    }
    (out_dir / "delivery_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy2(out_dir / "delivery_summary.json", d / "delivery_summary.json")
    print(f"[s8_deliver] 已归档：{out_dir}", flush=True)
    return summary


def deliver_failure(ctx, err_msg: str) -> dict:
    """流水线彻底失败后的归档：错误日志 + Webhook 推送（若有配置）。"""
    out_dir = Path(ctx.cfg["out_root"]) / f"{ctx.job['id']}_FAILED"
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir = Path(ctx.job_dir)
    log_files = list(job_dir.rglob("*.log"))[-10:]
    lines = [
        f"# 任务失败报告：{ctx.job['id']}",
        "",
        f"- 失败时间：{ctx.now()}",
        f"- 失败阶段：{ctx.job.get('stage')}",
        f"- 已用重试次数：{ctx.job.get('retries', 0)}",
        "",
        "## 错误信息",
        "```",
        err_msg[-4000:],
        "```",
        "",
        "## 任务输入参数",
        "```json",
        json.dumps(ctx.job.get("params", {}), ensure_ascii=False, indent=2)[:3000],
        "```",
        "",
        "## 近期日志文件",
        *[f"- {p}" for p in log_files],
    ]
    report_path = out_dir / "error_report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    webhook = (ctx.cfg.get("notify") or {}).get("webhook_url", "").strip()
    pushed = False
    if webhook:
        try:
            http_json("POST", webhook, {
                "msgtype": "text",
                "text": {"content": f"【zongkong 视频生产失败】任务 {ctx.job['id']} 在 {ctx.job.get('stage')} 失败：{err_msg[:300]}（报告：{report_path}）"},
            }, timeout=15)
            pushed = True
        except Exception:
            pushed = False
    return {"error_report": str(report_path), "webhook_pushed": pushed}

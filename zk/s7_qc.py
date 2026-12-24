"""阶段 7：自动质检关卡。
1) ffprobe 规格与时长/流检查
2) FFmpeg 黑帧检测 + 音量非静音检测
3) 抽帧拼图检查 + RapidOCR 字幕区识别（确认字幕已正确烧录、无方框字）
4) 智谱视觉模型 VLM 看拼图把关（接口异常时按配置降级，不误杀；明确判失败则进入 1 次重试）
"""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

from .util import StageError, extract_json, llm_complete, run_cmd


def _extract_frame(ff: str, video: Path, t: float, out_jpg: Path) -> None:
    run_cmd([
        ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video),
        "-frames:v", "1", "-q:v", "2", str(out_jpg),
    ], timeout=60)


def s7_qc(ctx) -> dict:
    d = ctx.stage_dir("07_qc")
    cfg = ctx.cfg
    ff = cfg["paths"]["ffmpeg"]
    ffp = cfg["paths"]["ffprobe"]
    video = Path(ctx.job["artifacts"]["s6_render"]["video_mp4"])
    tl = json.loads(Path(ctx.job["artifacts"]["s4_tts"]["timeline_json"]).read_text(encoding="utf-8"))
    expected_total = float(tl["total"])

    vcfg = cfg["video"]
    issues: list[str] = []
    report: dict = {"job_id": ctx.job["id"], "video": str(video)}

    # 1) ffprobe 规格检查
    _, pout, _ = run_cmd([ffp, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video)], timeout=60)
    info = json.loads(pout)
    streams = info.get("streams", [])
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise StageError("QC: 成片缺少视频流")
    W, H = int(vstream.get("width", 0)), int(vstream.get("height", 0))
    dur = float(info.get("format", {}).get("duration", 0))
    fps_s = str(vstream.get("r_frame_rate", "30/1"))
    fps_val = float(fps_s.split("/")[0]) / max(1.0, float(fps_s.split("/")[1])) if "/" in fps_s else float(fps_s)
    report["spec"] = {"width": W, "height": H, "fps": fps_val, "duration": dur, "has_audio": astream is not None,
                      "size_mb": round(Path(video).stat().st_size / 1024 / 1024, 2)}
    if not ctx.job["artifacts"]["s6_render"].get("pass_through"):
        if (W, H) != (int(vcfg["width"]), int(vcfg["height"])):
            issues.append(f"分辨率不符：{W}x{H} != {vcfg['width']}x{vcfg['height']}")
        if abs(dur - (expected_total or dur)) > 1.0:
            issues.append(f"时长偏差过大：实际 {dur:.2f}s vs 预期 {expected_total:.2f}s")
        if not astream:
            issues.append("缺少音频流")
    if dur < float(vcfg["min_duration"]) or dur > float(vcfg["max_duration"]) * 1.6:
        issues.append(f"成片总时长 {dur:.1f}s 超出允许范围 [{vcfg['min_duration']}, {vcfg['max_duration'] * 1.6:.0f}]s")

    # 2) 黑帧检测 + 音量检测（volumedetect 输出在 stderr）
    rc, _, berr = run_cmd([ff, "-hide_banner", "-i", str(video), "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"], timeout=300)
    black_hits = re.findall(r"black_start:\s*([\d.]+)\s*black_end:\s*([\d.]+)", berr)
    report["black_intervals"] = black_hits[:10]
    if black_hits:
        # 忽略片尾极短的黑边（<0.6s）？严格起见 >0.5s 的黑段直接算失败
        issues.append(f"检测到 {len(black_hits)} 处 ≥0.5s 黑画面：{black_hits[:3]}")

    _, _, averr = run_cmd([ff, "-hide_banner", "-i", str(video), "-vn", "-af", "volumedetect", "-f", "null", "-"], timeout=120)
    mm = re.search(r"mean_volume:\s*(-?[\d.]+) dB", averr)
    mx = re.search(r"max_volume:\s*(-?[\d.]+) dB", averr)
    mean_v = float(mm.group(1)) if mm else -99.0
    max_v = float(mx.group(1)) if mx else -99.0
    report["audio_levels"] = {"mean_volume_db": mean_v, "max_volume_db": max_v}
    if mean_v < -35.0 or max_v < -10.0:
        issues.append(f"音量过低疑似静音或混音异常：mean={mean_v}dB max={max_v}dB")

    # 3) 抽帧拼图 + 亮度方差检查 + RapidOCR 字幕区检查
    fr_dir = d / "frames"
    fr_dir.mkdir(exist_ok=True)
    tw = 360
    th = int(tw * H / max(1, W))
    sheet = Image.new("RGB", (tw * 3, th * 2), (30, 30, 30))
    draw = ImageDraw.Draw(sheet)
    ratios = [0.06, 0.24, 0.42, 0.60, 0.78, 0.93]
    stds = []
    fr_paths = []
    import numpy as np
    for k, r in enumerate(ratios):
        t = max(0.1, dur * r)
        fp = fr_dir / f"f_{k:02d}.jpg"
        _extract_frame(ff, video, t, fp)
        fr_paths.append(str(fp))
        im = Image.open(fp).convert("RGB")
        arr = np.asarray(im.convert("L"))
        stds.append(round(float(arr.std()), 1))
        tile = im.resize((tw, th), Image.Resampling.LANCZOS)
        x, y = (k % 3) * tw, (k // 3) * th
        sheet.paste(tile, (x, y))
        draw.rectangle([x + 4, y + 4, x + 96, y + 30], fill=(0, 0, 0))
        draw.text((x + 10, y + 8), f"{t:.1f}s", fill=(255, 255, 255))
    if min(stds) < 6.0:
        issues.append(f"部分抽帧接近纯黑/纯色（灰度标准差 {stds}）")
    sheet_path = d / "contact_sheet.jpg"
    sheet.save(sheet_path, quality=90)
    report["frame_stds"] = stds

    if cfg["qc"].get("ocr_check", True) and not ctx.job["artifacts"]["s6_render"].get("pass_through"):
        try:
            from rapidocr_onnxruntime import RapidOCR
            ocr = RapidOCR()
            # 抽查中段两帧字幕区域（bar_bottom 约 H*0.845）
            ok_ocr = 0
            details = []
            for fp in fr_paths:
                im = Image.open(fp)
                crop = im.crop((0, int(H * 0.70), W, int(H * 0.95)))
                res, _ = ocr(np.asarray(crop))
                texts = [r[1] for r in (res or []) if r and len(r) >= 2]
                details.append(texts)
                if sum(len(t) for t in texts) >= 4:
                    ok_ocr += 1
            report["ocr_subtitle_check"] = {"ok_frames": ok_ocr, "texts": details}
            if ok_ocr < 2:
                issues.append("RapidOCR 未能在字幕安全区识别出字幕文字（可能字幕缺失或乱码）")
        except Exception as e:
            report["ocr_subtitle_check"] = {"skipped_reason": str(e)[:200]}

    # 4) VLM 看图（严格 JSON，接口异常降级；只有明确 pass=false 才判为视觉不通过）
    vlm_res = {"vlm_status": "disabled"}
    if cfg["qc"].get("vlm_enabled", True):
        b64 = base64.b64encode(sheet_path.read_bytes()).decode()
        vprompt = (
            "你是一个短视频成片质检员。这是一张从成片抽出的 6 格画面拼图（2行3列）。\n"
            "请检查是否存在严重问题：1) 整格黑屏或白屏；2) 大面积乱码或字体方框；3) 文字互相重叠到看不清、卡片明显被裁切出画。"
            "注意：底部深色的圆角字幕底条配白字/黄字是刻意设计的字幕样式，属于正常；画面中的卡片标题和要点排版也是正常设计。\n"
            "只有发现上述严重问题才判 pass=false，普通审美喜好不要判 false。只返回 JSON：{\"pass\": true, \"score\": 8, \"issues\": []}"
        )
        try:
            raw = llm_complete(cfg, [{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    {"type": "text", "text": vprompt},
                ],
            }], model=cfg["llm"].get("vlm_model"), max_tokens=500, timeout=60, temperature=0.1)
            vd = extract_json(raw)
            if isinstance(vd, dict) and "pass" in vd:
                vlm_res = {"vlm_status": "ok", **vd}
                if vd.get("pass") is False:
                    v_issues = vd.get("issues") or []
                    issues.append(f"VLM 视觉审片判不通过：{v_issues}")
            else:
                vlm_res = {"vlm_status": "unparsed", "raw": raw[:300]}
        except Exception as e:
            vlm_res = {"vlm_status": "unavailable", "error": str(e)[:200]}
        report["vlm_review"] = vlm_res
        if vlm_res.get("vlm_status") != "ok" and cfg["qc"].get("vlm_required", False):
            issues.append(f"VLM 不可用且配置为必检：{vlm_res}")

    report["passed"] = len(issues) == 0
    report["issues"] = issues
    (d / "qc_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[s7_qc] 质检结果：{'PASS' if report['passed'] else 'FAIL'} issues={issues}", flush=True)
    if not report["passed"]:
        # 不抛异常，返回 passed=False 由状态机决定是否回退重试（最多 1 次）
        return {"passed": False, "qc_report": str(d / "qc_report.json"), "issues": issues, "report": report}
    return {"passed": True, "qc_report": str(d / "qc_report.json"), "issues": [], "report": report}

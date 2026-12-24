"""阶段 6：画面合成、BGM 合成与侧链压低、loudnorm 响度归一、ASS 硬字幕烧录。"""
from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path

import numpy as np

from .util import StageError, run_cmd

SR = 44100


def midi(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def make_bgm_wav(total: float, out_wav: Path) -> None:
    """纯 numpy 程序化合成原创 lo-fi 和弦铺底 + 轻鼓点（无外部版权素材）。"""
    rng = np.random.default_rng(20261223)
    n = int((total + 0.5) * SR)
    mix_l = np.zeros(n, dtype=np.float32)
    mix_r = np.zeros(n, dtype=np.float32)

    # 柔和和弦垫（Cmaj7 - Am7 - Fmaj7 - G6 循环）
    chords = [
        [60, 64, 67, 71], [57, 60, 64, 67], [53, 57, 60, 64], [55, 59, 62, 64],
    ]
    bar_len = 2.0  # 每和弦 2 秒，约 120 BPM 两拍
    pos = 0.0
    ci = 0
    while pos < total:
        chord = chords[ci % len(chords)]
        dur = bar_len + 0.15
        m = min(int(dur * SR), n - int(pos * SR))
        if m <= 0:
            break
        t = np.arange(m) / SR
        env = np.minimum(1.0, t / 0.35) * np.exp(-t / (dur * 1.2)) * np.minimum(1.0, (dur - t) / 0.2)
        sig_l = np.zeros(m, dtype=np.float32)
        sig_r = np.zeros(m, dtype=np.float32)
        for j, note in enumerate(chord):
            f = midi(note)
            pan = (-0.35 + j * 0.23)
            s_l = np.sin(2 * np.pi * f * t) * (0.8 + 0.2 * np.sin(2 * np.pi * 0.3 * t))
            s_r = np.sin(2 * np.pi * (f * 1.001) * t)
            sig_l += s_l * (1 - pan)
            sig_r += s_r * (1 + pan)
        off = int(pos * SR)
        mix_l[off:off + m] += sig_l * env * 0.032
        mix_r[off:off + m] += sig_r * env * 0.032

        # 每拍轻底鼓与高通气声
        for beat in range(4):
            bt = pos + beat * 0.5
            b0 = int(bt * SR)
            klen = min(int(0.22 * SR), n - b0)
            if klen > 0 and bt < total - 0.5:
                tk = np.arange(klen) / SR
                kf = 50 + 70 * np.exp(-tk / 0.03)
                kick = np.sin(2 * np.pi * np.cumsum(kf) / SR) * np.exp(-tk / 0.08) * 0.05
                mix_l[b0:b0 + klen] += kick.astype(np.float32)
                mix_r[b0:b0 + klen] += kick.astype(np.float32)
            hb = int((bt + 0.25) * SR)
            hlen = min(int(0.05 * SR), n - hb)
            if hlen > 0 and bt + 0.25 < total - 0.3:
                xh = rng.standard_normal(hlen).astype(np.float32)
                xh = np.diff(xh, prepend=xh[0]) * np.exp(-np.arange(hlen) / (0.012 * SR)) * 0.012
                mix_l[hb:hb + hlen] += xh
                mix_r[hb:hb + hlen] += xh
        pos += bar_len
        ci += 1

    # 简单淡出避免尾端爆音
    fade_n = int(1.2 * SR)
    mix_l[-fade_n:] *= np.linspace(1, 0, fade_n)
    mix_r[-fade_n:] *= np.linspace(1, 0, fade_n)
    stereo = np.stack([mix_l, mix_r], axis=1)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(stereo, -1, 1) * 32767).astype(np.int16).tobytes())


def mix_audio(cfg: dict, voice_wav: str, total: float, out_dir: Path) -> Path:
    """锁定人声 + 原创 BGM（侧链压低）+ loudnorm 响度归一，输出混音 WAV。"""
    bgm_wav = out_dir / "bgm.wav"
    make_bgm_wav(total, bgm_wav)
    mix_wav = out_dir / "mix_full.wav"
    fc = (
        f"[0:a]volume=1.0,asplit=2[va_mix][va_key];"
        f"[1:a]volume=0.85[ba];"
        f"[ba][va_key]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=300[duck];"
        f"[va_mix][duck]amix=inputs=2:duration=longest:weights='1 1'[mx];"
        f"[mx]loudnorm=I=-16:TP=-1.5:LRA=11,atrim=duration={total:.3f}[aout]"
    )
    run_cmd([
        cfg["paths"]["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error",
        "-i", voice_wav, "-i", str(bgm_wav),
        "-filter_complex", fc, "-map", "[aout]", "-t", f"{total:.3f}",
        "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(mix_wav),
    ], timeout=300)
    return mix_wav


def s6_render(ctx) -> dict:
    """B 线合成：ReelMimic 画面 + 总控锁定配音 + 原创 BGM + ASS 硬字幕（A 线分支已删除）。"""
    s5 = ctx.job["artifacts"]["s5_visuals"]
    if s5.get("mode") != "B" or not s5.get("external_video"):
        raise StageError(f"s6_render 仅支持 B 线 external_video 产物，收到：{list(s5.keys())}")
    d = ctx.stage_dir("06_render")
    cfg = ctx.cfg
    ff = cfg["paths"]["ffmpeg"]
    # B 线（ReelMimic 外包精良画面）：用 zongkong 锁定配音 + 原创 BGM 侧链压低混音 + ASS 字幕烧录合成最终成片
    tl = json.loads(Path(ctx.job["artifacts"]["s4_tts"]["timeline_json"]).read_text(encoding="utf-8"))
    total = float(tl["total"])
    fps = int(cfg["video"]["fps"])
    W, H = int(cfg["video"]["width"]), int(cfg["video"]["height"])
    mix_wav = mix_audio(cfg, ctx.job["artifacts"]["s4_tts"]["voice_wav"], total, d)

    local_fonts = d / "fonts"
    local_fonts.mkdir(exist_ok=True)
    fsrc = Path(cfg["paths"]["fonts_dir"])
    for fn in ("AlibabaPuHuiTi-3-105-Heavy.ttf", "AlibabaPuHuiTi-3-85-Bold.ttf", "AlibabaPuHuiTi-3-55-Regular.ttf"):
        if (fsrc / fn).exists() and not (local_fonts / fn).exists():
            shutil.copy2(fsrc / fn, local_fonts / fn)
    ass_dst = d / "subtitles.ass"
    shutil.copy2(ctx.job["artifacts"]["s4_tts"]["subtitles_ass"], ass_dst)

    # tpad 先补 5 秒尾帧再 trim 到精确 total：无论 ReelMimic 输出比 total 略长或略短，都能对齐配音总时长
    vfilter = (
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
        f"tpad=stop_mode=clone:stop_duration=5,trim=duration={total:.3f},setpts=PTS-STARTPTS,"
        "subtitles=subtitles.ass:fontsdir=fonts,format=yuv420p[vout]"
    )
    out_mp4 = d / "video.mp4"
    cmd = [
        ff, "-y", "-hide_banner",
        "-i", str(s5["external_video"]), "-i", str(mix_wav),
        "-filter_complex", f"[0:v]{vfilter}",
        "-map", "[vout]", "-map", "1:a",
        "-t", f"{total:.3f}",
        "-c:v", cfg["video"].get("encoder", "libx264"),
        "-preset", cfg["video"].get("preset", "veryfast"),
        "-crf", str(cfg["video"].get("crf", 20)),
        "-r", str(fps), "-g", str(fps * 2), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-movflags", "+faststart", str(out_mp4),
    ]
    try:
        _, _, err = run_cmd(cmd, cwd=str(d), timeout=7200)
        (d / "render_stderr.log").write_text(err, encoding="utf-8")
    except StageError as e:
        (d / "render_stderr.log").write_text(str(e), encoding="utf-8")
        raise

    caption_lines = [
        "【视频发布简介参考】",
        "",
        "本片画面由 AI 程序化动效引擎原创绘制；BGM 为程序合成原创音乐，无需额外音乐版权署名。",
        "注：如画面采用的新闻/官网截图或网络配图来源需标注，请查看随附 ASSETS.md 素材来源清单后按需注明出处；资讯评论引用请遵守平台规范。",
    ]
    (d / "发布简介署名.txt").write_text("\n".join(caption_lines) + "\n", encoding="utf-8")
    print(f"[s6_render] B线(ReelMimic画面+总控配音混音字幕)合成完成：{out_mp4}（目标时长 {total:.2f}s）", flush=True)
    return {"video_mp4": str(out_mp4), "mode": "B", "expected_duration": total, "remixed_with_zongkong_audio": True}

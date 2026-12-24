"""阶段 6：画面合成、BGM 合成与侧链压低、loudnorm 响度归一、ASS 硬字幕烧录。"""
from __future__ import annotations

import json
import math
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


def _read_wav_float(path: Path) -> tuple[int, np.ndarray]:
    with wave.open(str(path), "rb") as wf:
        ch, sr, n = wf.getnchannels(), wf.getframerate(), wf.getnframes()
        raw = wf.readframes(n)
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch == 2:
        arr = arr.reshape(-1, 2).mean(axis=1)
    return sr, arr


def build_sfx_wav(sfx_cues: list[dict], total: float, out_wav: Path, sfx_dir: Path, target_peak_dbfs: float = -9.5) -> list[str]:
    """把 SFX cue 按精确秒数和 dB 铺到双声道轨，限峰值到 -9.5 dBFS（参照 b8wu2 MIX.md）。"""
    n = int(math.ceil((total + 0.2) * SR))
    mix = np.zeros((n, 2), dtype=np.float32)
    cache: dict[str, np.ndarray] = {}
    used: list[str] = []
    for cue in sfx_cues:
        fn = cue["file"]
        fp = sfx_dir / fn
        if not fp.exists():
            continue
        if fn not in cache:
            sr, arr = _read_wav_float(fp)
            if sr != SR:
                old_x = np.arange(len(arr)) / sr
                new_x = np.arange(int(len(arr) * SR / sr)) / SR
                arr = np.interp(new_x, old_x, arr).astype(np.float32)
            cache[fn] = arr
        arr = cache[fn]
        gain = 10 ** (float(cue.get("gain_db", -22)) / 20.0)
        off = int(float(cue["t"]) * SR)
        m = min(len(arr), n - off)
        if m <= 0:
            continue
        seg = arr[:m] * gain
        fi = min(len(seg), int(0.003 * SR))
        if fi > 1:
            seg[:fi] *= np.linspace(0, 1, fi)
        mix[off:off + m, 0] += seg
        mix[off:off + m, 1] += seg
        if fn not in used:
            used.append(fn)
    peak = float(np.max(np.abs(mix))) if n else 0.0
    if peak > 1e-6:
        mix *= (10 ** (target_peak_dbfs / 20.0)) / peak
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(mix, -1, 1) * 32767).astype(np.int16).tobytes())
    return used


def mix_audio(cfg: dict, voice_wav: str, total: float, out_dir: Path, sfx_cues: list[dict] | None = None) -> Path:
    bgm_wav = out_dir / "bgm.wav"
    make_bgm_wav(total, bgm_wav)
    mix_wav = out_dir / "mix_full.wav"
    used_sfx: list[str] = []
    sfx_wav = out_dir / "sfx_track.wav"
    if sfx_cues:
        zk_root = Path(cfg["zk_root"])
        used_sfx = build_sfx_wav(sfx_cues, total, sfx_wav, zk_root / "library" / "b8wu2" / "sfx",
                                 float((cfg.get("motion") or {}).get("sfx_peak_dbfs", -9.5)))

    if used_sfx:
        fc = (
            f"[0:a]volume=1.0,asplit=2[va_mix][va_key];"
            f"[1:a]volume=0.9[ba];"
            f"[ba][va_key]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=300[duck];"
            f"[2:a]volume=1.0[sfx];"
            f"[va_mix][duck][sfx]amix=inputs=3:duration=longest:weights='1 1 1'[mx];"
            f"[mx]loudnorm=I=-16:TP=-1.5:LRA=11,atrim=duration={total:.3f}[aout]"
        )
        inputs = ["-i", voice_wav, "-i", str(bgm_wav), "-i", str(sfx_wav)]
    else:
        fc = (
            f"[0:a]volume=1.0,asplit=2[va_mix][va_key];"
            f"[1:a]volume=0.85[ba];"
            f"[ba][va_key]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=300[duck];"
            f"[va_mix][duck]amix=inputs=2:duration=longest:weights='1 1'[mx];"
            f"[mx]loudnorm=I=-16:TP=-1.5:LRA=11,atrim=duration={total:.3f}[aout]"
        )
        inputs = ["-i", voice_wav, "-i", str(bgm_wav)]
    run_cmd([
        cfg["paths"]["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", fc, "-map", "[aout]", "-t", f"{total:.3f}",
        "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(mix_wav),
    ], timeout=300)
    (out_dir / "used_sfx.json").write_text(json.dumps(used_sfx, ensure_ascii=False), encoding="utf-8")
    return mix_wav


def s6_render(ctx) -> dict:
    d = ctx.stage_dir("06_render")
    s5 = ctx.job["artifacts"]["s5_visuals"]
    cfg = ctx.cfg
    ff = cfg["paths"]["ffmpeg"]

    # B 线（ReelMimic 外包精良画面）：用 zongkong 锁定配音 + 原创 BGM 侧链压低混音 + ASS 字幕烧录合成最终成片
    if s5.get("mode") == "B" and s5.get("external_video"):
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
        from .s4_tts import copy_closed_ass
        copy_closed_ass(ctx.job["artifacts"]["s4_tts"]["subtitles_ass"], ass_dst)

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
            _, _, err = run_cmd(cmd, cwd=str(d), timeout=1800)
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

    tl = json.loads(Path(ctx.job["artifacts"]["s4_tts"]["timeline_json"]).read_text(encoding="utf-8"))
    slides = tl["slides"]
    total = float(tl["total"])
    fps = int(cfg["video"]["fps"])
    W, H = int(cfg["video"]["width"]), int(cfg["video"]["height"])

    # b8wu2 精良动效分支：s5 已产出逐页动效 MP4 和 HTML 内嵌关键词字幕，直接拼接动效片段 + 三轨混音（不重复烧 ASS）
    motion_clips = s5.get("motion_clips") or []
    if motion_clips and len(motion_clips) == len(slides):
        sfx_cues = json.loads(Path(s5["motion_sfx_cues_file"]).read_text(encoding="utf-8")) if s5.get("motion_sfx_cues_file") else []
        mix_wav = mix_audio(cfg, ctx.job["artifacts"]["s4_tts"]["voice_wav"], total, d, sfx_cues=sfx_cues)
        cmd = [ff, "-y", "-hide_banner"]
        for mc in motion_clips:
            cmd += ["-i", mc["mp4"]]
        audio_idx = len(motion_clips)
        cmd += ["-i", str(mix_wav)]
        fc = []
        for i, s in enumerate(slides):
            dur = float(s["dur"])
            fc.append(f"[{i}:v]fps={fps},scale={W}:{H},trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
        fc.append("".join(f"[v{i}]" for i in range(len(slides))) + f"concat=n={len(slides)}:v=1:a=0[vcat]")
        fc.append("[vcat]format=yuv420p[vout]")
        out_mp4 = d / "video.mp4"
        cmd += [
            "-filter_complex", ";".join(fc), "-map", "[vout]", "-map", f"{audio_idx}:a",
            "-t", f"{total:.3f}", "-c:v", cfg["video"].get("encoder", "libx264"),
            "-preset", cfg["video"].get("preset", "veryfast"), "-crf", str(cfg["video"].get("crf", 20)),
            "-r", str(fps), "-g", str(fps * 2), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2", "-movflags", "+faststart", str(out_mp4),
        ]
        try:
            _, _, err = run_cmd(cmd, cwd=str(d), timeout=1200)
            (d / "render_stderr.log").write_text(err, encoding="utf-8")
        except StageError as e:
            (d / "render_stderr.log").write_text(str(e), encoding="utf-8")
            raise

        # 把本条实际用到的音效写进素材清单，并生成可直接粘贴到抖音简介的署名文案（满足 CC BY 合规）
        used_sfx_file = d / "used_sfx.json"
        used_sfx = json.loads(used_sfx_file.read_text(encoding="utf-8")) if used_sfx_file.exists() else []
        credits = json.loads((Path(cfg["zk_root"]) / "library" / "b8wu2" / "CREDITS.json").read_text(encoding="utf-8"))
        sfx_credit = credits["sfx"]
        cc_by_authors = []
        if s5.get("asset_manifest") and Path(s5["asset_manifest"]).exists():
            mf = json.loads(Path(s5["asset_manifest"]).read_text(encoding="utf-8"))
            mf["items"] = [it for it in mf["items"] if not str(it.get("asset", "")).startswith("音效 /")]
            for fn in used_sfx:
                meta = sfx_credit.get(fn)
                if not meta:
                    continue
                mf["items"].append({
                    "asset": f"音效 / {fn}",
                    "source": f"{meta['page']}（作者 {meta['author']}）",
                    "license": f"{meta['license']}" + (f"；发布时需在视频简介署名 {meta['author']}" if meta["cc_by"] else "（CC0，无需署名）"),
                })
                if meta["cc_by"] and meta["author"] not in cc_by_authors:
                    cc_by_authors.append(meta["author"])
            Path(s5["asset_manifest"]).write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
        caption_lines = ["【视频发布简介参考（复制正文时带上署名行即可）】", ""]
        if cc_by_authors:
            caption_lines.append("音效署名：本片使用的音效来自 Freesound，作者：" + "、".join(cc_by_authors) + "（CC BY 授权）。")
            caption_lines.append("详细音效对应链接见随附 ASSETS.md 清单。")
        else:
            caption_lines.append("本片音效均为 CC0 免署名素材（或程序合成），无需额外音效署名。")
        (d / "发布简介署名.txt").write_text("\n".join(caption_lines) + "\n", encoding="utf-8")

        print(f"[s6_render] 动效版合成完成：{out_mp4}（目标时长 {total:.2f}s，SFX {len(used_sfx)} 种）", flush=True)
        return {"video_mp4": str(out_mp4), "mode": "A", "expected_duration": total, "motion_rendered": True}

    pages_map = json.loads((d.parent / "05_visuals" / "page_images.json").read_text(encoding="utf-8"))
    pngs = [pages_map[str(s["index"])] for s in slides]

    mix_wav = mix_audio(cfg, ctx.job["artifacts"]["s4_tts"]["voice_wav"], total, d)

    # 字体拷到当前目录，避免 subtitles 滤镜路径里盘符冒号转义问题
    local_fonts = d / "fonts"
    local_fonts.mkdir(exist_ok=True)
    fsrc = Path(cfg["paths"]["fonts_dir"])
    for fn in ("AlibabaPuHuiTi-3-105-Heavy.ttf", "AlibabaPuHuiTi-3-85-Bold.ttf", "AlibabaPuHuiTi-3-55-Regular.ttf"):
        if (fsrc / fn).exists() and not (local_fonts / fn).exists():
            shutil.copy2(fsrc / fn, local_fonts / fn)
    ass_dst = d / "subtitles.ass"
    from .s4_tts import copy_closed_ass
    copy_closed_ass(ctx.job["artifacts"]["s4_tts"]["subtitles_ass"], ass_dst)

    cmd = [ff, "-y", "-hide_banner"]
    for dur, png in zip((s["dur"] for s in slides), pngs):
        cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", png]
    audio_idx = len(slides)
    cmd += ["-i", str(mix_wav)]

    fc = []
    for i, s in enumerate(slides):
        dur = float(s["dur"])
        step = 0.04 / (dur * fps)
        fc.append(
            f"[{i}:v]scale={W * 2}:{H * 2}:flags=lanczos,"
            f"zoompan=z='min(zoom+{step:.6f},1.04)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={fps},"
            f"trim=duration={dur:.3f},setpts=PTS-STARTPTS[v{i}]"
        )
    fc.append("".join(f"[v{i}]" for i in range(len(slides))) + f"concat=n={len(slides)}:v=1:a=0[vcat]")
    fc.append("[vcat]subtitles=subtitles.ass:fontsdir=fonts,format=yuv420p[vout]")

    out_mp4 = d / "video.mp4"
    cmd += [
        "-filter_complex", ";".join(fc),
        "-map", "[vout]", "-map", f"{audio_idx}:a",
        "-t", f"{total:.3f}",
        "-c:v", cfg["video"].get("encoder", "libx264"),
        "-preset", cfg["video"].get("preset", "veryfast"),
        "-crf", str(cfg["video"].get("crf", 20)),
        "-r", str(fps), "-g", str(fps * 2), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    try:
        _, _, err = run_cmd(cmd, cwd=str(d), timeout=1200)
        (d / "render_stderr.log").write_text(err, encoding="utf-8")
    except StageError as e:
        (d / "render_stderr.log").write_text(str(e), encoding="utf-8")
        raise

    print(f"[s6_render] 合成完成：{out_mp4}（目标时长 {total:.2f}s）", flush=True)
    return {"video_mp4": str(out_mp4), "mode": "A", "expected_duration": total}

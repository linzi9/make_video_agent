"""阶段 4：edge-tts 按页配音（WordBoundary）+ 时间轴 timeline.json + ASS 硬字幕 + voice_full.wav。

复用 video_reverse 已验证的 edge-tts 7.4.2 与词边界对齐方案，针对 9:16 竖屏改版。
字幕文字严格取自锁定 script.txt（哈希校验，禁改）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import wave
from pathlib import Path

import edge_tts
import numpy as np
from PIL import ImageFont

from .util import StageError, probe_duration

SR = 44100

PUNCT_STRONG = "。！？；!?;"
PUNCT_SOFT = "，、：,:—…"
STRIP_TRAIL = "，。；：、,.;:—… "

KW_RE = re.compile(
    r"(?:¥\s?[0-9][0-9,.\-–]*|[0-9][0-9,.\-–]*(?:%|分|亿美元|亿|万|倍|秒|分钟|年|个月|元|块)?|[A-Za-z][A-Za-z0-9.\-]{2,})"
)


def norm_char(c: str) -> bool:
    return c.isalnum()


def build_chunks(text: str, max_chars: int = 14) -> list[tuple[str, int, int]]:
    raw: list[tuple[int, int]] = []
    start = 0
    for i, c in enumerate(text):
        if c in PUNCT_STRONG or c in PUNCT_SOFT:
            if text[start:i + 1].strip():
                raw.append((start, i + 1))
            start = i + 1
    if start < len(text) and text[start:].strip():
        raw.append((start, len(text)))

    pieces: list[tuple[int, int]] = []
    for a, b in raw:
        seg = text[a:b]
        if len(seg.rstrip(STRIP_TRAIL)) <= max_chars:
            pieces.append((a, b))
            continue
        off = 0
        while off < len(seg):
            remain_core = len(seg[off:].rstrip(STRIP_TRAIL))
            if remain_core <= max_chars:
                pieces.append((a + off, b))
                break
            cut = min(max_chars, remain_core)
            # 优先在附近空格处断句（不拆英文词组）
            space_pos = seg.rfind(" ", max(0, cut - 6), cut)
            if space_pos > 5 and space_pos < cut - 1:
                cut = space_pos + 1
            # 绝不切开连续字母数字（英文单词、小数如 5.6 等）
            while cut > 5 and off + cut < len(seg) and seg[off + cut - 1].isalnum() and seg[off + cut].isalnum():
                cut -= 1
            pieces.append((a + off, a + off + cut))
            off += cut
            while off < len(seg) and seg[off] == " ":
                off += 1

    merged: list[list] = []
    for a, b in pieces:
        raw_seg = text[a:b].strip()
        if not raw_seg:
            continue
        disp = raw_seg.rstrip(STRIP_TRAIL + "？！?!")
        keep = raw_seg[-1] if raw_seg[-1] in "？！?!" else ""
        if not disp and not keep:
            continue
        if merged and len(merged[-1][0]) < 5 and len(merged[-1][0]) + len(disp) + 1 <= max_chars:
            merged[-1][0] = merged[-1][0] + disp
            merged[-1][2] = b
            if keep:
                merged[-1][0] += keep
        else:
            merged.append([disp + keep, a, b])
    return [(d, a, b) for d, a, b in merged if d.strip()]


def chunk_times(text: str, chunks: list[tuple[str, int, int]], meta: dict) -> list[dict]:
    norm_chars: list[str] = []
    orig_to_norm: dict[int, int] = {}
    for i, c in enumerate(text):
        if norm_char(c):
            orig_to_norm[i] = len(norm_chars)
            norm_chars.append(c.lower())
    norm_text = "".join(norm_chars)

    char_start = np.full(len(norm_chars), np.nan)
    char_end = np.full(len(norm_chars), np.nan)
    cursor = 0
    words = meta["words"]

    def norm_word(s: str) -> str:
        return "".join(ch.lower() for ch in s if norm_char(ch))

    for w in words:
        nt = norm_word(w["text"])
        if not nt:
            continue
        pos = norm_text.find(nt, cursor)
        if pos < 0:
            pos = norm_text.find(nt, max(0, cursor - 4), cursor + 30)
        if pos < 0:
            continue
        n = len(nt)
        st = w["offset"]
        en = w["offset"] + max(w["duration"], 0.05)
        for k in range(n):
            char_start[pos + k] = st + (en - st) * k / n
            char_end[pos + k] = st + (en - st) * (k + 1) / n
        cursor = pos + n

    valid = ~np.isnan(char_start)
    if valid.any():
        idxs = np.where(valid)[0]
        for i in range(len(norm_chars)):
            if not valid[i]:
                prev = idxs[idxs < i]
                nxt = idxs[idxs > i]
                if len(prev) and len(nxt):
                    char_start[i] = char_end[prev[-1]]
                    char_end[i] = char_start[nxt[0]]
                elif len(prev):
                    char_start[i] = char_end[prev[-1]]
                    char_end[i] = char_start[i] + 0.12
                elif len(nxt):
                    char_end[i] = char_start[nxt[0]]
                    char_start[i] = max(0, char_end[i] - 0.12)
    else:
        char_start[:] = 0.0
        char_end[:] = 0.0

    audio_dur = meta["duration"]
    speech_start = words[0]["offset"] if words else 0.1
    speech_end = (words[-1]["offset"] + words[-1]["duration"]) if words else audio_dur - 0.3

    chunks_out = []
    for disp, a, b in chunks:
        ns = [orig_to_norm[i] for i in range(a, b) if i in orig_to_norm]
        if not ns:
            continue
        s = float(np.nanmin(char_start[ns]))
        e = float(np.nanmax(char_end[ns]))
        if not np.isfinite(s) or not np.isfinite(e) or e <= s:
            total_chars = max(1, len(norm_chars))
            s = speech_start + (speech_end - speech_start) * ns[0] / total_chars
            e = speech_start + (speech_end - speech_start) * (ns[-1] + 1) / total_chars
        chunks_out.append({"text": disp, "start": s, "end": e})

    for i, ch in enumerate(chunks_out):
        ch["start"] = max(0.03, ch["start"])
        if i > 0:
            ch["start"] = max(ch["start"], chunks_out[i - 1]["end"] + 0.02)
        ch["end"] = max(ch["end"], ch["start"] + 0.32)
        nxt_start = chunks_out[i + 1]["start"] - 0.02 if i + 1 < len(chunks_out) else audio_dur - 0.05
        ch["end"] = min(ch["end"], max(ch["start"] + 0.25, nxt_start))
        ch["end"] = min(ch["end"], audio_dur - 0.02)
    return chunks_out


def close_subtitle_gaps(ass_text: str, max_gap_s: float = 0.15) -> str:
    """闭合相邻字幕 cue 之间 <= max_gap_s 的人为/舍入空档，防止字幕底框在 30fps 下隔 1 帧闪一下。"""
    def parse_t(s: str) -> float:
        h, m, rest = s.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(rest)

    def fmt_t(t: float) -> str:
        t = max(0.0, t)
        h = int(t // 3600)
        m = int((t - h * 3600) // 60)
        s = t - h * 3600 - m * 60
        return f"{h}:{m:02d}:{s:05.2f}"

    lines = ass_text.splitlines()
    dlg = []
    for idx, ln in enumerate(lines):
        if not ln.startswith("Dialogue:"):
            continue
        parts = ln.split(",", 9)
        if len(parts) < 10:
            continue
        dlg.append((idx, parts))
    starts = sorted({parse_t(p[1]) for _, p in dlg})
    new_end = {}
    for idx, p in dlg:
        st, en = parse_t(p[1]), parse_t(p[2])
        nxt = next((s for s in starts if s > st + 1e-4), None)
        if nxt is None:
            continue
        gap = nxt - en
        if -1e-6 <= gap <= max_gap_s:
            new_end[idx] = fmt_t(nxt)
    for idx, val in new_end.items():
        parts = lines[idx].split(",", 9)
        parts[2] = val
        lines[idx] = ",".join(parts)
    return "\n".join(lines) + ("\n" if ass_text.endswith("\n") else "")


def copy_closed_ass(src, dst) -> None:
    text = Path(src).read_text(encoding="utf-8")
    Path(dst).write_text(close_subtitle_gaps(text), encoding="utf-8")


def ass_time(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def hl_text(text: str) -> str:
    text = text.replace("{", "(").replace("}", ")")
    out = []
    pos = 0
    white = r"{\c&H00FFFFFF&}"
    for m in KW_RE.finditer(text):
        if m.start() > pos:
            out.append(text[pos:m.start()])
        tok = m.group(0)
        out.append(r"{\c&H003BBBF6&}" + tok + white)  # 芥末黄 #F6BB3B
        pos = m.end()
    if pos < len(text):
        out.append(text[pos:])
    return "".join(out)




def group_pages(sentences: list[str], target_chars: int, max_chars: int) -> list[list[str]]:
    pages: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for s in sentences:
        sl = len(s)
        if cur and (cur_len >= target_chars or cur_len + sl > max_chars):
            pages.append(cur)
            cur = []
            cur_len = 0
        cur.append(s)
        cur_len += sl
    if cur:
        # 最后单独一小句（<14字）并入上一页，避免结尾单字短页
        if pages and len("".join(cur)) < 14 and len("".join(pages[-1])) + len("".join(cur)) <= max_chars + 10:
            pages[-1].extend(cur)
        else:
            pages.append(cur)
    return pages


async def synth_pages(pages_text: list[str], voice: str, rate: str, concurrency: int, out_dir: Path,
                      ffprobe: str) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)

    async def one(idx: int, text: str) -> dict:
        mp3 = out_dir / f"p{idx:03d}.mp3"
        meta_file = out_dir / f"p{idx:03d}.json"
        if mp3.exists() and meta_file.exists():
            m = json.loads(meta_file.read_text(encoding="utf-8"))
            if m.get("text") == text and m.get("rate") == rate and m.get("voice") == voice:
                return m
        async with sem:
            for attempt in range(1, 5):
                try:
                    comm = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary", max_retries=3)
                    audio = bytearray()
                    words = []
                    async for ch in comm.stream():
                        if ch["type"] == "audio":
                            audio.extend(ch["data"])
                        elif ch["type"] == "WordBoundary":
                            words.append({
                                "text": ch["text"],
                                "offset": round(ch["offset"] / 1e7, 4),
                                "duration": round(ch["duration"] / 1e7, 4),
                            })
                    if len(audio) < 2000:
                        raise RuntimeError("audio too small")
                    mp3.write_bytes(bytes(audio))
                    dur = probe_duration(ffprobe, mp3)
                    meta = {"index": idx, "text": text, "voice": voice, "rate": rate,
                            "duration": round(dur, 3), "mp3": str(mp3), "words": words}
                    meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                    print(f"[s4_tts] page {idx:02d} ok {dur:.2f}s ({len(text)}字)", flush=True)
                    return meta
                except Exception as e:
                    print(f"[s4_tts] page {idx:02d} 第{attempt}次失败：{e}", flush=True)
                    await asyncio.sleep(1.5 * attempt)
            raise StageError(f"edge-tts 配音失败（page {idx}）")

    return await asyncio.gather(*[one(i + 1, t) for i, t in enumerate(pages_text)])


def s4_tts(ctx) -> dict:
    s3 = ctx.job["artifacts"].get("s3_script") or {}
    script_txt_path = Path(s3["script_txt"])
    raw_txt = script_txt_path.read_text(encoding="utf-8")
    sha = hashlib.sha256(raw_txt.encode("utf-8")).hexdigest()
    if sha != s3.get("sha256"):
        raise StageError("锁定口播稿 script.txt 哈希不一致（禁止下游改词）")

    sents = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
    tcfg = ctx.cfg["tts"]
    groups = group_pages(sents, int(tcfg["target_page_chars"]), int(tcfg["max_page_chars"]))
    page_texts = ["".join(g) for g in groups]
    if "".join(page_texts) != "".join(sents):
        raise StageError("内部分页拼接与锁定稿不一致（内部断言失败）")

    d = ctx.stage_dir("04_tts")
    tts_dir = d / "audio"
    tts_dir.mkdir(exist_ok=True)
    metas = asyncio.run(synth_pages(
        page_texts, tcfg["voice"], tcfg["rate"], int(tcfg["concurrency"]), tts_dir, ctx.cfg["paths"]["ffprobe"]
    ))
    (d / "tts_meta.json").write_text(json.dumps(metas, ensure_ascii=False, indent=1), encoding="utf-8")

    W, H, fps = int(ctx.cfg["video"]["width"]), int(ctx.cfg["video"]["height"]), int(ctx.cfg["video"]["fps"])
    lead, tail = float(tcfg["lead"]), float(tcfg["tail"])
    slides = []
    t = 0.0
    for idx, (g, meta) in enumerate(zip(groups, metas), 1):
        narration = meta["text"]
        dur = round(lead + meta["duration"] + tail, 3)
        chunks = chunk_times(narration, build_chunks(narration, max_chars=14), meta)
        slides.append({
            "index": idx,
            "id": f"p{idx:03d}",
            "narration": narration,
            "source_sentences": g,
            "mp3": meta["mp3"],
            "audio_dur": meta["duration"],
            "lead": lead,
            "start": round(t, 3),
            "dur": dur,
            "end": round(t + dur, 3),
            "chunks": [
                {"text": c["text"], "start": round(c["start"], 3), "end": round(c["end"], 3),
                 "abs_start": round(t + lead + c["start"], 3), "abs_end": round(t + lead + c["end"], 3)}
                for c in chunks
            ],
        })
        t += dur
    total = round(t, 3)

    (d / "timeline.json").write_text(json.dumps(
        {"total": total, "fps": fps, "width": W, "height": H, "slides": slides}, ensure_ascii=False, indent=1
    ), encoding="utf-8")

    # ASS 字幕（竖屏安全区：内容卡片区上方不重叠，底部留抖音 UI 区域）
    font_dir = Path(ctx.cfg["paths"]["fonts_dir"])
    measure_font_path = font_dir / "AlibabaPuHuiTi-3-105-Heavy.ttf"
    font_size = max(42, int(H * 0.030))  # 1920 高度下约 57px
    measure_font = ImageFont.truetype(str(measure_font_path), font_size)
    bar_bottom = int(H * 0.845)          # 1920 下为 1622px
    bar_h = int(font_size * 1.85)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
ScaledBorderAndShadow: yes
WrapStyle: 2
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Microsoft YaHei,{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,1.0,0,1,0,0,2,40,40,46,1
Style: Bar,Microsoft YaHei,{font_size},&H30241F00,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    def bar_path(x0: float, y0: float, w: float, h: float, r: float = 20) -> str:
        return " ".join([
            f"m {x0 + r:.1f} {y0:.1f}", f"l {x0 + w - r:.1f} {y0:.1f}",
            f"b {x0 + w - r / 2:.1f} {y0:.1f} {x0 + w:.1f} {y0 + r / 2:.1f} {x0 + w:.1f} {y0 + r:.1f}",
            f"l {x0 + w:.1f} {y0 + h - r:.1f}",
            f"b {x0 + w:.1f} {y0 + h - r / 2:.1f} {x0 + w - r / 2:.1f} {x0 + w - r:.1f} {y0 + h:.1f}",
            f"l {x0 + r:.1f} {y0 + h:.1f}",
            f"b {x0 + r / 2:.1f} {y0 + h:.1f} {x0:.1f} {y0 + h - r / 2:.1f} {x0:.1f} {y0 + h - r:.1f}",
            f"l {x0:.1f} {y0 + r:.1f}",
            f"b {x0:.1f} {y0 + r / 2:.1f} {x0 + r / 2:.1f} {x0 + r:.1f} {y0:.1f}",
        ])

    lines = [header]
    for sl in slides:
        starts = []
        prev = sl["start"]
        for ch in sl["chunks"]:
            st = max(sl["start"], ch["abs_start"] - 0.04, prev + 0.02)
            starts.append(st)
            prev = st
        for i, ch in enumerate(sl["chunks"]):
            st = starts[i]
            nxt = starts[i + 1] if i + 1 < len(sl["chunks"]) else sl["end"]
            en = min(ch["abs_end"] + 0.12, nxt, sl["end"])
            if en <= st + 0.12:
                en = min(st + 0.28, nxt - 0.01)
            if en <= st:
                en = st + 0.20
            plain = ch["text"]
            tw = measure_font.getlength(plain) + 1.0 * max(0, len(plain) - 1)
            bw = min(float(W - 80), tw + 68)
            x0 = W / 2 - bw / 2
            y0 = bar_bottom - bar_h
            bar = f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Bar,,0,0,0,,{{\\an7\\pos(0,0)\\p1\\1c&H30241F&\\1a&H38&}}{bar_path(x0, y0, bw, bar_h)}{{\\p0}}"
            txt = f"Dialogue: 1,{ass_time(st)},{ass_time(en)},Sub,,0,0,0,,{{\\an2\\pos({W // 2},{bar_bottom - 14})}}{hl_text(plain)}"
            lines.append(bar + "\n" + txt + "\n")
    ass_path = d / "subtitles.ass"
    ass_path.write_text(close_subtitle_gaps("".join(lines)), encoding="utf-8")

    # 整轨配音 voice_full.wav（ffmpeg 用配置中的绝对路径）
    total_samples = int(round(total * SR)) + int(0.2 * SR)
    voice = np.zeros((total_samples, 2), dtype=np.float32)
    for sl in slides:
        mp3 = Path(sl["mp3"])
        tmp_wav = mp3.with_suffix(".tmp_pcm.wav")
        run_cmd_local([ctx.cfg["paths"]["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3),
                       "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(tmp_wav)])
        with wave.open(str(tmp_wav), "rb") as wf:
            arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        tmp_wav.unlink(missing_ok=True)
        pcm = arr.reshape(-1, 2)
        off = int(round((sl["start"] + lead) * SR))
        end = min(total_samples, off + len(pcm))
        voice[off:end] += pcm[: end - off]
    peak = float(np.max(np.abs(voice))) or 1.0
    if peak > 0.98:
        voice *= 0.98 / peak
    voice_wav = d / "voice_full.wav"
    with wave.open(str(voice_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(voice, -1, 1) * 32767).astype(np.int16).tobytes())

    n_chunks = sum(len(sl["chunks"]) for sl in slides)
    print(f"[s4_tts] 配音与字幕完成：{len(slides)} 页 / {n_chunks} 条字幕 / 总时长 {total:.2f}s", flush=True)
    return {
        "timeline_json": str(d / "timeline.json"),
        "subtitles_ass": str(ass_path),
        "voice_wav": str(voice_wav),
        "total_duration": total,
        "pages": len(slides),
    }


def run_cmd_local(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, creationflags=0x08000000 if __import__("os").name == "nt" else 0)

"""b8wu2 风格精良动效画面生产（s5_visuals A 线的升级版）。

把 reelmimic 20261222-b8wu2 工程中的 analysis 风格结论、纸纹贴图、字体、SFX 与组件母题迁移过来，
将 zongkong 的锁定时间轴（timeline.json）+ 混合素材（s4b_hybrid）+ 卡片要点（slide_specs）
实时渲染成 1080×1920 逐帧动效分镜 MP4（卡片 back.out 回弹、标题逐字、数字滚动、印章砸下、流程光点、
明暗色彩弧线、深蓝底橙红关键词字幕），供 s6_render 直接拼接与三轨混音。
"""
from __future__ import annotations

import html
import json
import math
import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

from .util import run_cmd

_WAV_META = [
    ("impact.wav", "impact"),
    ("chime.wav", "chime"),
    ("stamp.wav", "stamp"),
    ("whoosh.wav", "whoosh"),
    ("pop.wav", "pop"),
    ("riser.wav", "riser"),
]


def _weight(text: str) -> float:
    w = 0.0
    for ch in str(text or ""):
        w += 1.0 if ord(ch) > 127 else 0.56
    return w


def _fit_fs(text: str, avail_px: float, max_fs: int, min_fs: int) -> int:
    return int(min(max_fs, max(min_fs, math.floor(avail_px / max(_weight(text), 0.5)))))


def _clean_phrase(text: str, max_w: float) -> str:
    t = re.sub(r"\s+", "", str(text or "")).strip("，。！？、：:；;")
    if _weight(t) <= max_w:
        return t
    # 切在标点/英文词边界上，避免半截英文
    cut = t
    out = []
    acc = 0.0
    for ch in cut:
        cw = 1.0 if ord(ch) > 127 else 0.56
        if acc + cw > max_w - 1:
            break
        out.append(ch)
        acc += cw
    s = "".join(out).rstrip("，、：:-")
    s = re.sub(r"[A-Za-z]+$", "", s) if (s and s[-1].isascii() and s[-1].isalpha() and not cut[len(s):len(s) + 1].isspace() and cut[len(s):len(s) + 1].isascii() and cut[len(s):len(s) + 1].isalnum()) else s
    return s or t[:max(2, int(max_w))]


def _title_tokens_and_fs(heading: str) -> tuple[list[dict], int]:
    h = str(heading or "今日要点").strip()
    # 选高亮区间 [start, end)
    hl_s, hl_e = -1, -1
    m = re.search(r"\d+(?:\.\d+)?(?:TB|GB|MB|万|亿|%|分|倍|元)?|[A-Za-z][A-Za-z0-9.+-]{1,}", h)
    kw_words = ("盗版", "开源", "成本", "一半", "安全", "隐私", "泄露", "争议", "暴跌", "突破", "免费", "沙箱", "授权", "实测", "翻车", "指控", "做种")
    # 优先业务关键词，其次英文/数字，兜底后 2 字
    kw_hit = None
    for kw in kw_words:
        pos = h.find(kw)
        if pos >= 0:
            kw_hit = (pos, pos + len(kw))
            break
    if kw_hit:
        hl_s, hl_e = kw_hit
    elif m:
        hl_s, hl_e = m.start(), m.end()
    else:
        clean_end = len(re.sub(r"[，。！？!?:：\s]+$", "", h))
        hl_s, hl_e = max(0, clean_end - 2), max(2, clean_end)

    # 分词：中文逐字，英文/数字连续串为一个 token
    raw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.+%-]*|\s+|.", h)
    pos_cursor = 0
    tokens = []
    for tok in raw_tokens:
        if tok.isspace():
            tokens.append({"text": " ", "hl": False})
        else:
            t0, t1 = pos_cursor, pos_cursor + len(tok)
            hl = (t0 < hl_e and t1 > hl_s)
            tokens.append({"text": tok, "hl": hl})
        pos_cursor += len(tok)

    w = _weight(h)
    title_fs = int(min(76, max(50, math.floor(916 / max(w, 1.0)))))
    return tokens, title_fs


def _subtitle_html(text: str) -> str:
    """把数字、英文品牌词染成 b8wu2 字幕橙红（host.js 风格）。"""
    esc = html.escape(text)
    pattern = r"(\d+(?:\.\d+)?(?:%|TB|GB|MB|万|亿|分|倍|元)?|[A-Za-z][A-Za-z0-9.+-]*)"

    def _rep(m):
        return f"<em>{m.group(1)}</em>"

    return re.sub(pattern, _rep, esc)


def _warn_and_stamp(narration: str, allow_vendor: bool, allow_legal: bool) -> tuple[str, list[str], str, int]:
    """识别厂商单方宣称/诉讼指控的事实边界；全片印章最多 1 枚、角标最多 2 处（保证稀缺性与高级感）。"""
    if allow_vendor and re.search(r"厂商说法|官方说法|自家说法|宣称|官方称|厂商称|公司表示|官方表示|Anthropic 表示|表示，这", narration):
        return "厂商说法，待验证", ["厂商说法", "待独立验证"], "badge_warn", 0
    if allow_legal and re.search(r"被诉|指控|涉嫌|尚未证实|未经证实|诉讼称|指控称", narration):
        return "诉讼指控，尚未认定", ["诉讼指控", "尚未认定"], "badge_legal", 0
    return "", [], "", 0


def build_motion_specs(ctx, slide_entries: list[dict], timeline: list[dict] | dict, media_list: list, title_tag: str, footer_note: str, cfg_motion: dict) -> list[dict]:
    slides = timeline["slides"]
    n = len(slides)
    brand_label = str(cfg_motion.get("brand_label") or "每日 AI 科技快报")
    creator = str(cfg_motion.get("creator_name") or "霖子")

    # 收集前文核心数字给结尾水印用
    first_stat = next((s.get("stat") for s in slide_entries if s.get("stat")), "")

    # 明暗色彩弧线：中段（约 30% 起）挑 ~22% 页数做深蓝暗场，首末页永远暖米黄（复刻 STYLE.md 明暗弧线）
    dark_indices: set[int] = set()
    if n >= 7 and cfg_motion.get("dark_arc_enabled", True):
        n_dark = max(2, min(3, int(round(n * 0.22))))
        start_dark = max(2, min(n - n_dark - 1, int(round(n * 0.28))))
        for k in range(n_dark):
            dark_indices.add(start_dark + k)  # 0-based position

    # 厂商说法印章优先给「表述最明确是厂商宣称」的那一页；诉讼印章优先给指控集中页
    vendor_cands = [i for i, sl in enumerate(slides) if re.search(r"厂商说法|官方说法|宣称|官方称|厂商称|公司表示|官方表示|表示，", sl["narration"])]
    legal_cands = [i for i, sl in enumerate(slides) if re.search(r"被诉|指控|涉嫌|尚未证实|未经证实|诉讼", sl["narration"])]
    stamp_target = vendor_cands[0] if vendor_cands else (legal_cands[0] if legal_cands else -1)
    stamp_kind = "vendor" if vendor_cands else ("legal" if legal_cands else "")

    used_warns = 0
    specs = []
    sfx_cues = []
    dna_audio = (ctx.cfg.get("_style_dna") or {}).get("audio") or {}
    s_gain = dna_audio.get("sfx_gain_db") or {}
    fps = int(timeline.get("fps") or ctx.cfg["video"]["fps"])

    prev_dark = False
    for i, sl in enumerate(slides):
        pos = i + 1
        spec_in = slide_entries[i]
        m = media_list[i] if i < len(media_list) else None
        narration = sl["narration"]
        start_g = float(sl.get("start", 0))
        dur = float(sl.get("dur", 5))
        dark = i in dark_indices

        image_path = (m or {}).get("image_path") or spec_in.get("image_path") or ""
        credit = (m or {}).get("credit_label") or spec_in.get("image_credit") or ""
        is_ai = bool(image_path) and ("AI" in credit or "cogview" in str((m or {}).get("provider", "")).lower() or Path(image_path).name.startswith("ai_"))
        credit_short = "AI生成插画" if is_ai else ("来源：" + (_clean_phrase(credit, 18) or "网络公开素材"))

        # 版式选择：所有 hybrid 图一定出镜
        stat = str(spec_in.get("stat") or "").strip()
        if pos == 1:
            layout = "hero_open"
        elif pos == n:
            layout = "ending"
        elif stat:
            layout = "big_stat"
        elif image_path:
            layout = "evidence"
        else:
            layout = "flow_steps"

        # 要点准备
        raw_points = [str(p).strip() for p in (spec_in.get("points") or []) if str(p).strip()]
        points = []
        for p in raw_points[:3]:
            fs = _fit_fs(p, 736, 40, 28)
            points.append({"text": p, "fs": fs, "flow_fs": min(46, _fit_fs(p, 720, 46, 32))})
        while len(points) < 2:
            points.append({"text": _clean_phrase(narration, 12), "fs": 36, "flow_fs": 42})

        # 大字数字字号
        s_digits = len(stat) if stat else 2
        stat_fs = 340 if s_digits <= 2 else (252 if s_digits == 3 else (196 if s_digits == 4 else 160))
        decimals = len(stat.split(".")[1]) if "." in stat else 0

        # 药丸 chips（大数字页取前 2 要点压缩成 ≤8.5 视觉宽短标签）
        chips = []
        for p in raw_points[:2]:
            short = _clean_phrase(p, 8.2)
            chips.append({"text": short, "fs": _fit_fs(short, 280, 32, 25)})

        # 角标与印章（全片印章仅 1 处，角标最多 2 处且不含首末页；印章只落在支持印章布局的 evidence 页）
        warn_badge, stamp_lines = "", []
        t_stamp = None
        if i == stamp_target and layout == "evidence" and pos not in (1, n) and dur > 2.2:
            if stamp_kind == "vendor":
                warn_badge, stamp_lines = "厂商说法，待验证", ["厂商说法", "待独立验证"]
            else:
                warn_badge, stamp_lines = "诉讼指控，尚未认定", ["诉讼指控", "尚未认定"]
            t_stamp = min(1.02, max(0.55, dur * 0.22))
            used_warns += 1
        if not warn_badge and pos not in (1, n) and used_warns < 2 and i != stamp_target:
            if re.search(r"官方称|厂商表示|厂商说法|尚未验证|未经证实", narration):
                # 角标位置留给上部右区（与标题纵向隔离：标题单行 ≤ 214+88=302，角标在 58~120 与胶带同行右侧）
                wb = "信息来源待核实" if "未" in narration else "厂商说法"
                warn_badge = wb
                used_warns += 1

        spec = {
            "index": pos, "layout": layout, "dark": dark,
            "heading": spec_in.get("heading", ""), "stat": stat, "unit": spec_in.get("unit", ""),
            "points": points, "chips": chips,
            "image_path": Path(image_path).resolve().as_uri() if image_path and Path(image_path).exists() else "",
            "image_is_ai": is_ai, "image_credit": credit_short,
            "kicker_left": title_tag or "科技快报", "kicker_right": f"POINT {pos:02d}",
            "brand_label": brand_label,
            "footer_note": f"{brand_label} · @{creator}",
            "dur": dur, "fps": fps,
            "stat_fs": stat_fs, "stat_decimals": decimals,
            "char_stagger": 0.022,
            "warn_badge": warn_badge, "stamp_lines": stamp_lines, "t_stamp": t_stamp,
            "stamp_x": 506, "stamp_y": 1362, "stamp_w": 474,
            "stamp_fs": 50, "pt_y0": None, "pt_h": 120, "pt_gap": 26,
        }
        toks, tfs = _title_tokens_and_fs(spec["heading"])
        spec["tokens"] = toks
        spec["title_fs"] = tfs
        spec["warn_fs"] = 24

        if stamp_lines:
            max_lw = max(_weight(x) for x in stamp_lines)
            sfs = int(min(52, max(38, math.floor(396 / max(max_lw, 1.0)))))
            spec["stamp_fs"] = sfs
            stamp_h = len(stamp_lines) * sfs * 1.18 + (len(stamp_lines) - 1) * 4 + 40
            spec["stamp_y"] = int(1606 - stamp_h)
            # 要点字号适配 106 高度的紧凑卡片（宽 758px）
            for p in spec["points"]:
                p["fs"] = _fit_fs(p["text"], 748, 37, 28)

        # 结尾互动文案：双书签回扣开场大标题（b8wu2 STORYBOARD 手法），互动句取完整问题或干净默认问句
        if layout == "ending":
            qs = re.findall(r"([^。！？\n，,]{2,28}[？?])", narration)
            qs = [q.strip("，、 ") for q in qs]
            specific_qs = [q for q in qs if len(re.sub(r"[\s？?你觉得呢你怎么看]", "", q)) >= 2]
            if specific_qs:
                q = max(specific_qs, key=len)
            else:
                q = f"关于「{spec_in.get('heading') or '这件事'}」，你怎么看？"
            spec["question"] = q[:26]
            spec["question_fs"] = _fit_fs(spec["question"], 830, 44, 28)
            spec["follow_text"] = f"关注 · {creator} · {brand_label}" if len(creator) <= 4 else f"关注 · {creator}"
            spec["follow_text_fs"] = 32
            spec["watermark"] = first_stat or str(slides[0].get("stat") or "")
            h1 = str(slide_entries[0].get("heading") or "开场要点").strip()
            h2_idx = 1 if len(slide_entries) > 1 else 0
            h2 = str(slide_entries[h2_idx].get("heading") or "核心细节").strip()
            chip_txts = [h1, h2]
            if _weight(chip_txts[0]) + _weight(chip_txts[1]) > 17:
                chip_txts = [h1, str(spec_in.get("heading") or h2).strip()]
            spec["points"] = [{"text": t, "fs": _fit_fs(t, 310, 32, 21)} for t in chip_txts]

        # 每页字幕 cue（局部时间 + 自动关键词橙色高亮 + 自适应字号）
        cues = []
        for c in sl.get("chunks", []):
            txt = c.get("text", "")
            s_local = max(0.0, float(c["abs_start"]) - start_g - 0.03)
            e_local = min(dur, float(c["abs_end"]) - start_g)
            if e_local <= s_local + 0.05:
                continue
            fs = int(min(48, max(31, math.floor(886 / max(_weight(txt), 1.0)))))
            cues.append({"html": _subtitle_html(txt), "s": round(s_local, 3), "e": round(e_local, 3), "fs": fs})
        spec["cues"] = cues
        specs.append(spec)

        # ---------------- SFX cue 生成（与画面时间点精确对齐）----------------
        def _push_cue(fname: str, gt: float, db: float) -> None:
            if gt < 0.02 or gt >= timeline["total"] - 0.35:
                return
            if any(abs(gt - old["t"]) < 0.10 for old in sfx_cues):
                return
            sfx_cues.append({"file": fname, "t": round(gt, 3), "gain_db": round(db, 1)})

        # 明暗转换加 whoosh
        if i > 0 and dark != prev_dark:
            _push_cue("whoosh.wav", start_g + 0.02, s_gain.get("whoosh", -24.0))
        prev_dark = dark

        if layout == "big_stat":
            _push_cue("impact.wav", start_g + 0.03, s_gain.get("impact", -11.5))
            _push_cue("chime.wav", start_g + 0.03, s_gain.get("chime", -20.0) - 1.0)
        elif layout in ("hero_open", "evidence", "flow_steps") and pos != 1:
            _push_cue("pop.wav", start_g + 0.40, s_gain.get("pop", -22.5) - 1.0)
            if dur > 3.0:
                _push_cue("pop.wav", start_g + 0.80, s_gain.get("pop", -22.5) - 3.0)
        if t_stamp is not None:
            _push_cue("stamp.wav", start_g + t_stamp + 0.08, s_gain.get("stamp", -14.0))
        if layout == "ending":
            _push_cue("chime.wav", start_g + 1.06, s_gain.get("chime", -20.0) - 2.0)

    sfx_cues.sort(key=lambda x: x["t"])
    return specs, sfx_cues


def _render_worker(slide_specs: list[dict], html_url: str, W: int, H: int, fps: int, quality: int,
                   work_dir: Path, pages_dir: Path, clips_dir: Path, cfg: dict) -> list[dict]:
    """单个浏览器实例串行渲染分配给它的若干页（多 worker 之间完全并行隔离）。"""
    from playwright.sync_api import sync_playwright

    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--force-color-profile=srgb", "--hide-scrollbars"])
        try:
            page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
            page.goto(html_url, wait_until="load", timeout=60000)
            page.evaluate("() => window.__init()")
            for spec in slide_specs:
                pos = spec["index"]
                dur = float(spec["dur"])
                n_frames = max(1, int(round(dur * fps)))
                fdir = work_dir / "frames" / f"s{pos:02d}"
                if fdir.exists():
                    shutil.rmtree(fdir, ignore_errors=True)
                fdir.mkdir(parents=True, exist_ok=True)

                page.evaluate("(s) => window.__loadSlide(s)", spec)
                for fi in range(n_frames):
                    lt = fi / fps
                    page.evaluate("(t) => window.__renderAt(t)", lt)
                    page.screenshot(path=str(fdir / f"f_{fi:04d}.jpg"), type="jpeg", quality=quality)

                # 代表预览图（取 75% 处，要点已基本全弹出）
                poster_frame = min(n_frames - 1, int(n_frames * 0.78))
                poster_png = pages_dir / f"slide_{pos:02d}.png"
                Image.open(fdir / f"f_{poster_frame:04d}.jpg").convert("RGB").save(poster_png, format="PNG")

                clip_mp4 = clips_dir / f"clip_{pos:02d}.mp4"
                run_cmd([
                    cfg["paths"]["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error",
                    "-framerate", str(fps), "-i", str(fdir / "f_%04d.jpg"),
                    "-frames:v", str(n_frames), "-an",
                    "-c:v", cfg["video"].get("encoder", "libx264"),
                    "-preset", cfg["video"].get("preset", "veryfast"),
                    "-crf", str(int(cfg["video"].get("crf", 20)) - 1),
                    "-pix_fmt", "yuv420p", "-r", str(fps),
                    str(clip_mp4),
                ], timeout=300)
                # 编码完成后清掉单页帧目录释放磁盘（保留 poster PNG 供质检/预览）
                shutil.rmtree(fdir, ignore_errors=True)
                results.append({"index": pos, "mp4": str(clip_mp4), "dur": n_frames / fps, "poster_png": str(poster_png), "n_frames": n_frames})
                print(f"[motion] 第 {pos}/{spec.get('total_pages', '')} 页动效渲染完成（{n_frames} 帧, {spec['layout']}）", flush=True)
        finally:
            browser.close()
    return results


def render_motion_scenes(ctx, slide_entries: list[dict], timeline: dict, media_list: list,
                         title_tag: str, footer_note: str, work_dir: Path) -> dict:
    dna_path = Path(ctx.cfg["zk_root"]) / "library" / "b8wu2" / "analysis" / "STYLE_DNA.json"
    ctx.cfg["_style_dna"] = json.loads(dna_path.read_text(encoding="utf-8")) if dna_path.exists() else {}

    cfg_motion = ctx.cfg.get("motion") or {}
    t0 = __import__("time").time()
    specs, sfx_cues = build_motion_specs(ctx, slide_entries, timeline, media_list, title_tag, footer_note, cfg_motion)
    total_pages = len(specs)
    for s in specs:
        s["total_pages"] = total_pages

    (work_dir / "motion_spec.json").write_text(json.dumps({"slides": specs, "sfx_cues": sfx_cues}, ensure_ascii=False, indent=1), encoding="utf-8")

    html_url = (Path(ctx.cfg["zk_root"]) / "templates" / "motion" / "scene.html").resolve().as_uri()
    pages_dir = work_dir / "pages"
    pages_dir.mkdir(exist_ok=True)
    clips_dir = work_dir / "motion_clips"
    clips_dir.mkdir(exist_ok=True)

    W, H = int(timeline.get("width") or ctx.cfg["video"]["width"]), int(timeline.get("height") or ctx.cfg["video"]["height"])
    fps = int(timeline.get("fps") or ctx.cfg["video"]["fps"])
    workers = int(cfg_motion.get("workers", 4))
    quality = int(cfg_motion.get("jpeg_quality", 93))

    # 交错分配页给各 worker，均衡大页与小页耗时
    buckets: list[list[dict]] = [[] for _ in range(max(1, min(workers, len(specs))))]
    for i, s in enumerate(specs):
        buckets[i % len(buckets)].append(s)

    all_results = []
    with ThreadPoolExecutor(max_workers=len(buckets)) as ex:
        futs = [ex.submit(_render_worker, b, html_url, W, H, fps, quality, work_dir, pages_dir, clips_dir, ctx.cfg) for b in buckets]
        for f in as_completed(futs):
            all_results.extend(f.result())

    all_results.sort(key=lambda r: r["index"])
    if len(all_results) != len(specs):
        raise RuntimeError(f"动效页数不齐：{len(all_results)} != {len(specs)}")
    pngs = [r["poster_png"] for r in all_results]
    clips = [{"index": r["index"], "mp4": r["mp4"], "dur": r["dur"]} for r in all_results]

    # 用真实出现过的 stat 检查 —— 清理临时 _style_dna 运行时引用
    ctx.cfg.pop("_style_dna", None)

    (work_dir / "page_images.json").write_text(
        json.dumps({str(timeline["slides"][i]["index"]): pngs[i] for i in range(len(pngs))}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    (work_dir / "motion_sfx_cues.json").write_text(json.dumps(sfx_cues, ensure_ascii=False, indent=1), encoding="utf-8")

    manifest_extra = [
        {"asset": "动效版式与视觉母题（纸纹/胶带/取景框/back.out回弹/印章/字幕条）",
         "source": "迁移自本机 reelmimic 工程 20261222-b8wu2 的 STYLE.md / STORYBOARD.md 设计体系，经 zongkong 自研竖屏动效模板重排绘制",
         "license": "仅复用设计参数与原创母题组件代码，成片不含参考片原片画面或原口播；文字标题与数字来自本任务锁定 script.txt 提炼"},
        {"asset": "标题/要点/字幕字体 Noto Sans SC Black & Bold",
         "source": "Google Noto Sans SC（SIL OFL 1.1，许可文件存 library/b8wu2/fonts）", "license": "SIL Open Font License 1.1（可免费商用）"},
        {"asset": "纸张纹理与颗粒收尾贴图",
         "source": "zongkong/library/b8wu2/textures（源自 b8wu2 工程程序化生成的纸纹/颗粒资产）", "license": "项目内原创生成贴图资产"},
    ]
    return {
        "pngs": pngs,
        "motion_clips": clips,
        "sfx_cues_file": str(work_dir / "motion_sfx_cues.json"),
        "manifest_extra": manifest_extra,
        "layouts": [s["layout"] for s in specs],
        "dark_pages": [s["index"] for s in specs if s["dark"]],
        "elapsed_sec": round(__import__("time").time() - t0, 1),
    }

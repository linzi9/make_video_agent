"""阶段 5：画面生产。
- A 线（默认量产）：参考片风格参数提取（video-deconstructor 节奏 + ffmpeg 抽帧提色板）→ 卡片文案参数 JSON
  → HTML/CSS 参数化模板 + Playwright 渲染竖屏 PNG。
- B 线（可选外包）：HTTP 调 ReelMimic /api/projects，自动处理核准与素材豁免，产出 ReelMimic 成片。
- C 线（多 MCP 协同，当前默认）：collab_visuals.py 同时驱动 PhotoCraft / VectorCraft / EffectCraft / Remotion / HyperFrames
  五个本地 MCP 及其技能，各自产出精修图、矢量徽章、几何动效叠加层、数据动效段与主时间轴，再帧精确拼装成画面成片。
纯文本/色板工具函数位于 card_text.py；ReelMimic 外包与拉起逻辑位于 reelmimic_client.py（此处保留同名导入以兼容旧调用）。
"""
from __future__ import annotations

import json
from pathlib import Path

from .card_text import (  # noqa: F401  (兼容旧代码从 s5_visuals 导入这些纯函数)
    _boundary_cut,
    _hex_to_rgb,
    _int_to_cn,
    _near_dup,
    _norm_point,
    _number_in_text,
    _rgb_hex,
    _safe_truncate,
    _saturation,
    _trim_dangling,
    extract_semantic_points,
    fallback_slide_specs,
    is_clean_point,
    palette_from_images,
)
from .reelmimic_client import _ensure_reelmimic_server, run_reelmimic_outsource  # noqa: F401
from .util import StageError, extract_json, llm_complete, run_cmd

PRESETS = {
    "paper_tech": {
        "name": "paper_tech", "bg": "#FDF6D9", "card": "#FFFFFF", "ink": "#222536",
        "sub": "#5A6072", "accent": "#EA5034", "accent2": "#2C7DE9", "soft": "#FEFAEF",
        "border": "#222536", "bar_bg": "#222536",
    },
    "dark_tech": {
        "name": "dark_tech", "bg": "#141824", "card": "#1F2638", "ink": "#F5F7FA",
        "sub": "#9AA5B8", "accent": "#F6BB3B", "accent2": "#2CD9EC", "soft": "#252F46",
        "border": "#3B4764", "bar_bg": "#222536",
    },
}


def extract_style_profile(ctx, ref_local: str, out_dir: Path) -> dict:
    theme = dict(PRESETS.get(ctx.cfg["visuals"]["default_preset"], PRESETS["paper_tech"]))
    profile = {"preset": theme["name"], "source": "默认预设（无参考视频或未触发参考提取）", "palette_overrides": {}}
    if not ref_local or not Path(ref_local).exists():
        return {**theme, "_profile": profile}

    # 1) 本地 ffmpeg 均匀抽帧提取主色板（确定性强、秒级完成）
    frames_dir = out_dir / "ref_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    accents: list[str] = []
    try:
        run_cmd([
            ctx.cfg["paths"]["ffmpeg"], "-y", "-hide_banner", "-loglevel", "error",
            "-i", ref_local, "-vf", "fps=1/8,scale=640:-2", "-frames:v", "10", "-q:v", "2",
            str(frames_dir / "f_%02d.jpg"),
        ], timeout=120)
        accents = palette_from_images(sorted(frames_dir.glob("*.jpg")))
    except Exception as e:
        print(f"[s5_visuals] 参考视频本地抽帧提色失败（忽略，用默认色）：{e}", flush=True)

    # 2) video-deconstructor overview 提取镜头节奏指标（失败不阻断）
    pacing_info: dict = {}
    vd_cli = ctx.cfg["paths"].get("video_deconstructor_cli")
    node_exe = ctx.cfg["paths"].get("node_exe", "node")
    if vd_cli and Path(vd_cli).exists():
        try:
            vd_out = out_dir / "vd"
            _, out_txt, _ = run_cmd([
                node_exe, vd_cli, "overview", ref_local, "--out", str(vd_out),
                "--transcribe", "never", "--max-sheets", "4", "--max-style-frames", "6", "--json",
            ], cwd=str(out_dir), timeout=240, extra_env={
                "VD_FFMPEG": ctx.cfg["paths"]["ffmpeg"],
                "VD_FFPROBE": ctx.cfg["paths"]["ffprobe"],
                "VD_YTDLP": ctx.cfg["paths"]["yt_dlp"],
            })
            for pm in vd_out.rglob("pacing-metrics.json"):
                pacing_info = json.loads(pm.read_text(encoding="utf-8"))
                break
            profile["vd_summary_snippet"] = out_txt[-600:]
        except Exception as e:
            print(f"[s5_visuals] video-deconstructor overview 未成功（用本地节奏兜底）：{str(e)[:200]}", flush=True)

    overrides = {}
    if accents:
        overrides["accent"] = accents[0]
    if len(accents) > 1:
        overrides["accent2"] = accents[1]
    theme.update(overrides)
    profile.update({
        "source": "参考视频提取色板 + video-deconstructor/本地节奏",
        "reference_video": ref_local,
        "palette_overrides": overrides,
        "extracted_accents": accents,
        "pacing_keys": list(pacing_info.keys())[:20] if isinstance(pacing_info, dict) else [],
    })
    (out_dir / "pacing-metrics.raw.json").write_text(json.dumps(pacing_info, ensure_ascii=False, indent=1), encoding="utf-8")
    return {**theme, "_profile": profile}



def build_slide_specs(ctx, timeline: dict, retry_round: int = 0) -> list[dict]:
    slides = timeline["slides"]
    n = len(slides)
    listing = "\n".join(f"[{s['index']}] {s['narration']}" for s in slides)
    prompt = (
        "你是短视频视觉信息卡片的版式编辑。下面是一条口播视频按页分好的台词（共 N 页，顺序固定）。\n"
        "请为每一页提炼卡片上显示的大字标题、核心数字和要点短语（卡片文字用于观众扫读，不是字幕）。\n"
        "严格规则：\n"
        "1. 必须输出且只输出 JSON：{\"slides\":[{\"index\":1,\"heading\":\"...\",\"stat\":\"\",\"unit\":\"\",\"points\":[\"...\"]}]}。\n"
        "2. slides 数组长度必须与页数完全一致，index 从 1 到 N 一一对应，不要漏页。\n"
        "3. heading：总字符数不超过 14（含英文字母，英文词必须写完整）的醒目短标题（不要带句号）。\n"
        "4. stat 和 unit：只有当该页台词里有非常有冲击力的核心数字/百分比/倍数/金额时才填（如 stat='65', unit='分' 或 stat='65', unit='%'），"
        "其他页 stat 一律填空字符串 \"\"。**严禁编造台词里没有的数字**，stat 必须是纯数字（正整数或小数，如 65、3、1.5，禁止写分数如 1/2），若台词里是中文数字（如‘六十五分’）请转成阿拉伯数字 stat='65', unit='分'。\n"
        "5. points：2–3 条要点，每条不超过 14 个汉字，忠实该页事实，不写口水话；英文产品/型号名要么完整写全，要么概括成中文短词，严禁只写一半。\n\n"
        f"页数 N = {n}\n台词如下：\n{listing}"
    )
    fallback = fallback_slide_specs(slides)
    try:
        raw = llm_complete(ctx.cfg, [{"role": "user", "content": prompt}], max_tokens=2500, timeout=90, temperature=0.2)
        data = extract_json(raw)
        arr = data.get("slides") if isinstance(data, dict) else data
        if not isinstance(arr, list):
            raise ValueError("slides 非数组")
        by_idx = {}
        for item in arr:
            if isinstance(item, dict) and isinstance(item.get("index"), int):
                by_idx[item["index"]] = item
        out = []
        for i, fb in enumerate(fallback, 1):
            it = by_idx.get(i, {})
            heading = _safe_truncate(str(it.get("heading") or fb["heading"]).strip(), 14)
            pts_raw = [str(p).strip().rstrip("。，") for p in (it.get("points") or []) if str(p).strip()]
            points: list[str] = []
            for p in pts_raw:
                pc = p if len(p) <= 26 else _boundary_cut(p, 26)
                pc = _trim_dangling(pc)
                if not pc:
                    continue
                if any(_near_dup(pc, o) for o in points):
                    continue
                points.append(pc)
                if len(points) >= 3:
                    break
            # 不足 3 条时用语义分句补齐（不再用按字硬切的字幕块整批替换），保证卡片饱满且不断句
            sem_pts = extract_semantic_points(slides[i - 1]["narration"], max_chars=26, max_pts=3)
            for sp in sem_pts:
                if len(points) >= 3:
                    break
                if not any(_near_dup(sp, o) for o in points):
                    points.append(sp)
            for fp in fb["points"]:
                if len(points) >= 2:
                    break
                if not any(_near_dup(fp, o) for o in points):
                    points.append(fp)
            stat = str(it.get("stat") or "").strip()
            # 只接受纯数字，且须能在台词中找到对应阿拉伯数字或中文数字（防 LLM 幻觉）
            import re as _re
            if stat and (not _re.fullmatch(r"\d+(?:\.\d+)?", stat) or not _number_in_text(stat, slides[i - 1]["narration"])):
                stat = ""
            unit = str(it.get("unit") or "").strip()[:6] if stat else ""
            if stat and not unit:
                # 从台词中推断紧跟数字的中文单位（如 六十五分 / 65%）
                um = _re.search(r"(?:\d+(?:\.\d+)?|[零一二三四五六七八九十百千两]{1,6})([%％亿万美元元倍分名位个件次年岁])", slides[i - 1]["narration"])
                if um:
                    unit = um.group(1).replace("％", "%")
            out.append({"index": i, "heading": heading, "stat": stat, "unit": unit, "points": points})
        return out
    except Exception as e:
        print(f"[s5_visuals] LLM 提炼卡片参数失败，使用规则兜底：{str(e)[:160]}", flush=True)
        return fallback


def build_asset_manifest(ctx, out_dir: Path, ref_local: str, style_profile: dict, extra_sources: list[dict]) -> Path:
    fonts_dir = ctx.cfg["paths"]["fonts_dir"]
    src_item = (ctx.job["params"].get("source_item") or {})
    manifest = {
        "job_id": ctx.job["id"],
        "created_at": ctx.now(),
        "items": [
            {"asset": "页面版式模板", "source": "zongkong 自研 HTML/CSS 参数化信息图模板", "license": "自有代码，可自由商用"},
            {"asset": "卡片标题/正文字体", "source": str(Path(fonts_dir) / "AlibabaPuHuiTi-3-105-Heavy.ttf") + " 等", "license": "阿里巴巴普惠体 3.0（官方免费商用授权）"},
            {"asset": "硬字幕字体与关键词高亮", "source": "Alibaba PuHuiTi 3.0 + libass 矢量绘制", "license": "免费商用字体 + 程序生成图形"},
            {"asset": "口播配音", "source": f"微软 edge-tts 在线语音服务，音色 {ctx.cfg['tts']['voice']}", "license": "调用方需遵守微软服务条款；商用账号建议后续切换有明确商用授权的 TTS"},
            {"asset": "背景音乐 BGM", "source": "zongkong 内置 numpy 程序化原创合成（无外部采样）", "license": "程序原创合成，无第三方音乐版权"},
            {"asset": "参考视频", "source": ref_local or "无（未使用参考视频，全部使用原创矢量卡片）",
             "license": "仅提取配色与节奏参数，成片不含参考片原始画面/音频" if ref_local else "不涉及"},
        ],
    }
    if src_item:
        manifest["items"].append({
            "asset": "新闻选题事实来源",
            "source": f"{src_item.get('url', '')}（{src_item.get('source_line', '')}）",
            "license": "事实信息提炼来源；若下方配图含新闻/网页原图，其版权归原作者所有，资讯评论引用请标注来源，商用投流前需自行确认授权",
        })
    manifest["items"].extend(extra_sources)
    path = out_dir / "asset_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def collect_slide_media(ctx, slides: list[dict], spec_count: int, d: Path) -> tuple[list, dict, list]:
    """按页收集配图素材（优先 s4b_hybrid，其次回退三层真实搜图）；供 A 线与多工具协同 C 线共用。"""
    from .media_search import fetch_slide_media
    s4b = ctx.job["artifacts"].get("s4b_hybrid") or {}
    mat_file = s4b.get("materials_file") or ""
    if s4b.get("enabled") and mat_file and Path(mat_file).exists():
        raw_mats = json.loads(Path(mat_file).read_text(encoding="utf-8"))
        by_index = {m.get("index"): m for m in raw_mats}
        media_list = []
        for i in range(spec_count):
            m = by_index.get(i + 1)
            if m and m.get("image_path") and Path(m["image_path"]).exists():
                media_list.append({"image_path": m["image_path"], "credit_label": m.get("image_credit", "")})
            else:
                media_list.append(None)
        media_stats = s4b.get("report") or {}
        mf_extra = s4b.get("manifest_extra") or ""
        media_extra = json.loads(Path(mf_extra).read_text(encoding="utf-8")) if mf_extra and Path(mf_extra).exists() else []
    else:
        try:
            media_list, media_stats, media_extra = fetch_slide_media(ctx, slides, d)
        except Exception as e:
            media_list, media_stats, media_extra = [None] * spec_count, {"error": str(e)}, []
    return media_list, media_stats, media_extra


def _write_b_manifest(ctx, d: Path, media_manifest: list[dict]) -> Path:
    """B 线素材来源与授权清单（含 AI 插画、真实新闻配图来源与字体/引擎说明）。"""
    manifest: dict = {"items": []}
    s4b = ctx.job["artifacts"].get("s4b_hybrid") or {}
    mf_extra = s4b.get("manifest_extra") or ""
    if mf_extra and Path(mf_extra).exists():
        try:
            manifest["items"].extend(json.loads(Path(mf_extra).read_text(encoding="utf-8")))
        except Exception:
            pass
    # 标注哪些配图实际上传给了 ReelMimic 供其取用
    if media_manifest:
        manifest["items"].append({
            "asset": f"上传给 ReelMimic 的候选配图（{len(media_manifest)} 张）",
            "source": "、".join(it["path"] for it in media_manifest[:6]) + (" 等" if len(media_manifest) > 6 else ""),
            "license": "AI 插画与新闻/网页配图的逐项来源与授权说明见上方逐页条目；成片实际画面以 ReelMimic 采用为准",
        })
    manifest["items"] += [
        {
            "asset": "精良动效画面引擎",
            "source": "zongkong 内置 ReelMimic 极速副本（fast 模式：1 轮镜头审查、0 轮终审）+ HyperFrames 0.8.80 编程式渲染",
            "license": "全部版式、图形、动效与图表由智能体按本条文案程序化原创绘制；参考基线参数来自本工程自有的 b8wu2 资产库",
        },
        {
            "asset": "画面字体",
            "source": "Noto Sans SC Black / Bold（思源黑体同源字形）",
            "license": "SIL Open Font License 1.1（可免费商用与嵌入）",
        },
        {
            "asset": "底部硬字幕字体",
            "source": "Alibaba PuHuiTi 3.0（阿里巴巴普惠体）",
            "license": "阿里巴巴普惠体免费商用授权（详见字体官方授权书）",
        },
        {
            "asset": "纸纹/颗粒材质贴图",
            "source": "zongkong library/b8wu2/textures（项目自绘/合成纹理资产）",
            "license": "项目自有资产，无外部版权限制",
        },
    ]
    path = d / "asset_manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def s5_visuals(ctx) -> dict:
    d = ctx.stage_dir("05_visuals")
    s4 = ctx.job["artifacts"]["s4_tts"]
    timeline = json.loads(Path(s4["timeline_json"]).read_text(encoding="utf-8"))
    req_info = ctx.job["params"].get("_resolved") or {}
    ref_local = req_info.get("reference_local") or ""
    line = (ctx.job["params"].get("visual_line") or req_info.get("visual_line") or ctx.cfg["visuals"]["line"]).upper()

    if line == "B":
        out = run_reelmimic_outsource(ctx, d)
        out["visual_line"] = "B"
        out["asset_manifest"] = str(_write_b_manifest(ctx, d, out.get("media_manifest") or []))
        return out

    if line == "C":
        from .collab_visuals import run_collab_visuals
        return run_collab_visuals(ctx, d)

    style = extract_style_profile(ctx, ref_local, d)
    (d / "style_profile.json").write_text(json.dumps(style, ensure_ascii=False, indent=2), encoding="utf-8")
    retry_round = int(ctx.job.get("retries") or 0)
    specs = build_slide_specs(ctx, timeline, retry_round)

    # 配图素材：优先使用前置阶段 s4b_hybrid（AI 插画 + 真实网图混合）；旧任务无此产物或关闭混合时回退原三层真实搜图
    media_list, media_stats, media_extra = collect_slide_media(ctx, timeline["slides"], len(specs), d)
    (d / "media_report.json").write_text(json.dumps(media_stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[s5_visuals] 配图结果：{media_stats}", flush=True)

    slide_entries = []
    for i, spec in enumerate(specs):
        m = media_list[i] if i < len(media_list) else None
        entry = {**spec, "narration": timeline["slides"][i]["narration"]}
        if m:
            entry["image_path"] = m["image_path"]
            entry["image_credit"] = m.get("credit_label", "")[:18]
        slide_entries.append(entry)

    payload = {
        "job_id": ctx.job["id"],
        "title": (ctx.job["artifacts"].get("s3_script") or {}).get("title") or "",
        "title_tag": ctx.job["params"].get("title_tag") or ctx.cfg["visuals"]["title_tag"],
        "style": style,
        "width": int(ctx.cfg["video"]["width"]),
        "height": int(ctx.cfg["video"]["height"]),
        "fonts_dir": ctx.cfg["paths"]["fonts_dir"],
        "compact": retry_round > 0,
        "footer_note": (ctx.job["params"].get("source_item") or {}).get("source_line", "")[:60],
        "slides": slide_entries,
    }
    payload_path = d / "slide_payload.json"
    payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    pages_dir = d / "pages"
    pages_dir.mkdir(exist_ok=True)
    extra_assets = list(media_extra)
    if ref_local:
        extra_assets.append({
            "asset": "配色与节奏参考来源",
            "source": ref_local,
            "license": "仅参考配色/节奏参数，版式模板与图形均为程序原创绘制",
        })

    # 优先走 b8wu2 精良动效引擎（1080×1920 竖屏）：逐帧渲染卡片弹入/数字滚动/印章/流程光点与关键词字幕；
    # 若未开启或非竖屏尺寸或动效执行异常，自动回退原静态卡片渲染（不影响无人值守连续生产）
    W, H = int(ctx.cfg["video"]["width"]), int(ctx.cfg["video"]["height"])
    motion_res = None
    if (ctx.cfg.get("motion") or {}).get("enabled", True) and W == 1080 and H == 1920:
        try:
            from .motion_visuals import render_motion_scenes
            motion_res = render_motion_scenes(ctx, slide_entries, timeline, media_list, payload["title_tag"], payload["footer_note"], d)
            print(f"[s5_visuals] 精良动效画面完成：{motion_res['elapsed_sec']}s，版式={motion_res['layouts']}，暗场页={motion_res['dark_pages']}", flush=True)
        except Exception as e:
            print(f"[s5_visuals] 精良动效渲染异常，自动回退静态卡片模板：{str(e)[:300]}", flush=True)
            motion_res = None

    if motion_res is not None:
        pngs = motion_res["pngs"]
        extra_assets.extend(motion_res["manifest_extra"])
        manifest_path = build_asset_manifest(ctx, d, ref_local, style, extra_assets)
        # 修正字体清单描述以反映实际使用的 Noto Sans SC
        mf = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        for it in mf["items"]:
            if it["asset"] == "页面版式模板":
                it["asset"], it["source"] = "精良动效版式模板", "zongkong 自研 HTML 动效模板（b8wu2 视觉母题竖屏重排）+ Playwright 逐帧渲染"
            elif it["asset"] in ("卡片标题/正文字体", "硬字幕字体与关键词高亮"):
                it["source"] = "Noto Sans SC Black / Bold（SIL OFL 1.1）"
        Path(manifest_path).write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "page_images": pngs,
            "pages_count": len(pngs),
            "style_profile": style,
            "slide_payload": str(payload_path),
            "asset_manifest": str(manifest_path),
            "media_report": media_stats,
            "mode": "A",
            "motion_clips": motion_res["motion_clips"],
            "motion_html_subs": True,
            "motion_sfx_cues_file": motion_res["sfx_cues_file"],
            "motion_report": {"layouts": motion_res["layouts"], "dark_pages": motion_res["dark_pages"], "elapsed_sec": motion_res["elapsed_sec"]},
        }

    render_script = Path(ctx.cfg["zk_root"]) / "templates" / "infographic" / "render_pages.py"
    _, out_txt, _ = run_cmd([
        ctx.cfg["paths"]["main_python"], render_script,
        "--payload", str(payload_path), "--out-dir", str(pages_dir),
    ], cwd=ctx.cfg["zk_root"], timeout=300)
    print(out_txt.strip()[-600:], flush=True)

    pngs = [str(p) for p in sorted(pages_dir.glob("slide_*.png"))]
    if len(pngs) != len(timeline["slides"]):
        raise StageError(f"渲染出的页面数 {len(pngs)} 与时间轴页数 {len(timeline['slides'])} 不一致")

    manifest_path = build_asset_manifest(ctx, d, ref_local, style, extra_assets)
    (d / "page_images.json").write_text(json.dumps(
        {str(timeline["slides"][i]["index"]): pngs[i] for i in range(len(pngs))}, ensure_ascii=False, indent=1
    ), encoding="utf-8")
    return {
        "page_images": pngs,
        "pages_count": len(pngs),
        "style_profile": style,
        "slide_payload": str(payload_path),
        "asset_manifest": str(manifest_path),
        "media_report": media_stats,
        "mode": "A",
    }

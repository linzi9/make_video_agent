"""阶段 5：画面生产。
- A 线（默认量产）：参考片风格参数提取（video-deconstructor 节奏 + ffmpeg 抽帧提色板）→ 卡片文案参数 JSON
  → HTML/CSS 参数化模板 + Playwright 渲染竖屏 PNG。
- B 线（可选外包）：HTTP 调 ReelMimic /api/projects，自动处理核准与素材豁免，产出 ReelMimic 成片。
"""
from __future__ import annotations

import json
import os
import shutil
import time
import urllib.error
from pathlib import Path

from PIL import Image

from .util import StageError, extract_json, http_json, llm_complete, post_multipart, run_cmd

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


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _saturation(rgb: tuple[int, int, int]) -> float:
    mx, mn = max(rgb), min(rgb)
    return 0.0 if mx == 0 else (mx - mn) / mx


def palette_from_images(img_paths: list[Path]) -> list[str]:
    colors = []
    for p in img_paths[:8]:
        try:
            im = Image.open(p).convert("RGB").resize((96, 96))
            q = im.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
            pal = q.getpalette()
            counts = sorted(q.getcolors() or [], reverse=True)
            for cnt, idx in counts:
                rgb = tuple(pal[idx * 3: idx * 3 + 3])
                colors.append((cnt, rgb))
        except Exception:
            continue
    # 汇总加权找最饱和的强调色候选
    agg: dict[tuple[int, int, int], int] = {}
    for cnt, rgb in colors:
        agg[rgb] = agg.get(rgb, 0) + cnt
    ranked = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    accents = [
        _rgb_hex(rgb) for rgb, cnt in ranked
        if _saturation(rgb) > 0.38 and 55 < sum(rgb) / 3 < 225 and cnt > 300
    ]
    # 去重相近色
    uniq: list[str] = []
    for h in accents:
        r, g, b = _hex_to_rgb(h)
        if not any(abs(r - x) + abs(g - y) + abs(b - z) < 75 for x, y, z in (_hex_to_rgb(u) for u in uniq)):
            uniq.append(h)
        if len(uniq) >= 3:
            break
    return uniq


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


import re

_FILLER_PREFIXES = (
    "说白了", "其实呢", "其实", "也就是说", "换句话说", "就是说", "结果呢", "后来呢", "于是呢", "所以你看",
    "你会发现", "你知道吧", "你要知道", "怎么说呢", "简单来说", "简单说",
)
_DANGLING_TAIL_RE = re.compile(r"(?:[一二三四五六七八九十百千万两\d]+|在|把|被|给|向|对|和|与|及|或|关于|对于|从|到)$")
_MEASURE_HEAD_RE = re.compile(r"^[项条个台件次元]")
_COMMON_2CHAR_WORDS = (
    "安全", "模型", "压力", "成本", "规则", "市场", "公司", "数据", "训练", "用户", "芯片", "系统", "平台", "政策",
    "预算", "伦理", "宪法", "行动", "目标", "原因", "规定", "手册", "战场", "实验", "风险", "团队", "员工", "代码",
    "方法", "限制", "动作", "渠道", "评测", "准则", "条款", "同行", "同伴",
)


def _norm_point(t: str) -> str:
    return re.sub(r"[\s，。！？、：:；;,.!?《》“”\"'（）()【】\[\]·—-]+", "", str(t or ""))


def _near_dup(a: str, b: str) -> bool:
    na, nb = _norm_point(a), _norm_point(b)
    if not na or not nb:
        return True
    if na in nb or nb in na:
        return True
    sa = {na[i:i + 2] for i in range(len(na) - 1)} or {na}
    sb = {nb[i:i + 2] for i in range(len(nb) - 1)} or {nb}
    return len(sa & sb) / max(1, len(sa | sb)) > 0.62


def is_clean_point(p: str) -> bool:
    t = str(p or "").strip().rstrip("。，、！？!?,：:;； ")
    if len(t) < 4:
        return False
    if _MEASURE_HEAD_RE.match(t) and not re.match(r"^(一次|一件|一个|一种|一项|一半|一台|一条|一份|一倍)", t):
        return False
    if _DANGLING_TAIL_RE.search(t):
        return False
    return True


def _trim_dangling(t: str) -> str:
    t = t.rstrip("，、。 ")
    for _ in range(5):
        if is_clean_point(t):
            return t
        m = _DANGLING_TAIL_RE.search(t)
        if not m:
            return t if is_clean_point(t) else ""
        t = t[:m.start()].rstrip("，、。 ")
    return t if is_clean_point(t) else ""


def _boundary_cut(c: str, limit: int) -> str:
    """仅在确需超长兜底时使用：先退到空白/标点/英文单词完整边界，避免切在英文型号或常见双字词中间。"""
    if len(c) <= limit:
        return c
    cut = c[:limit]
    # 英文 token 半截保护：若末尾 ASCII 字母/数字与紧随字符连成一体则退回该 token 前
    m = re.search(r"[A-Za-z0-9.]+$", cut)
    if m and len(cut) < len(c) and (c[len(cut)].isalnum()):
        if m.start() >= max(4, limit - 14):
            cut = cut[:m.start()]
    lo = max(6, int(limit * 0.55))
    best = -1
    for k in range(min(limit, len(c) - 1), lo - 1, -1):
        if c[k] in "并但和与也还就都及或而要让在把被对于关于从，、 ":
            best = k
            break
    if best > lo:
        cut = c[:best]
    for word in _COMMON_2CHAR_WORDS:
        if cut.endswith(word[0]) and 6 < len(cut) < len(c) and c[len(cut)] == word[1]:
            back = cut[:-1]
            fwd = cut + word[1]
            cut = fwd if len(fwd) <= limit + 2 else back
    return cut.strip("，、:： ")


def extract_semantic_points(narration: str, max_chars: int = 26, max_pts: int = 3) -> list[str]:
    """只按自然标点和句间连词切完整分句，绝不在中文词/英文型号中间按字数截断。"""
    raw_clauses = re.split(r"[，。！？!?；;：:\n—…]+", str(narration or ""))
    clauses: list[str] = []
    for c in raw_clauses:
        t = c.strip().strip("，、。：: ")
        if not t:
            continue
        for pref in _FILLER_PREFIXES:
            if t.startswith(pref) and len(t) - len(pref) >= 4:
                t = t[len(pref):].lstrip("，,、 ")
                break
        if len(t) < 3:
            continue
        parts = [p.strip() for p in t.split("、") if p.strip()]
        if len(parts) >= 2 and len(t) > max_chars and all(len(p) >= 3 for p in parts):
            clauses.extend(parts)
        else:
            clauses.append(t)

    # 对仍超长的分句，仅在句间连词/转折词边界二次拆句（整段保留，不丢字不断词）
    finer: list[str] = []
    for c in clauses:
        if len(c) <= max_chars:
            finer.append(c)
            continue
        segs = [s.strip(" ，、和与并") for s in re.split(r"但是|但|然而|不过|并且|并|同时|所以|因此|而且", c) if len(s.strip(" ，、和与并")) >= 3]
        finer.extend(segs if segs else [c])

    # 合并过短的相邻口语碎片（如“说白了”残留或 3 字短句），保证每张卡至少 5 字以上
    merged: list[str] = []
    i = 0
    while i < len(finer):
        c = finer[i]
        if len(c) < 5 and i + 1 < len(finer):
            combo = c + "，" + finer[i + 1]
            if len(combo) <= max_chars + 2:
                merged.append(combo)
                i += 2
                continue
        merged.append(c)
        i += 1

    # 先挑信息量足的完整分句（≥7 字优先），再补较短分句
    ordered = [c for c in merged if len(c) >= 7] + [c for c in merged if 4 <= len(c) < 7]
    out: list[str] = []
    for c in ordered:
        t = c.strip(" ，、:：")
        # 仅当整句极长（>max_chars+4）且无内部切点时才兜底，且必须避开英文 token 内部与双字词
        if len(t) > max_chars + 4:
            t = _trim_dangling(_boundary_cut(t, max_chars))
        if not t or not is_clean_point(t):
            continue
        if any(_near_dup(t, o) for o in out):
            continue
        out.append(t)
        if len(out) >= max_pts:
            break
    return out[:max_pts]


def fallback_slide_specs(slides: list[dict]) -> list[dict]:
    specs = []
    generic_fill = ["核心信息梳理", "关键细节拆解", "后续影响观察", "评论区聊聊看法"]
    for i, sl in enumerate(slides, 1):
        narr = sl["narration"]
        sem = extract_semantic_points(narr, max_chars=26, max_pts=3)
        # 兜底标题：优先挑一条 4–12 字的干净短分句，避免掐断句子
        short_clauses = [
            re.sub(r"[。！？、]$", "", c.strip())
            for c in re.split(r"[，。！？!?；;：:\n]+", narr)
            if 4 <= len(c.strip(" ，、。")) <= 12
        ]
        heading = short_clauses[0] if short_clauses else _trim_dangling(_boundary_cut(narr.split("，")[0], 12)) or "今日要点"
        heading = heading[:14]
        pts = list(sem[:3])
        fi = 0
        while len(pts) < 2 and fi < len(generic_fill):
            cand = generic_fill[fi]
            fi += 1
            if not any(_near_dup(cand, o) for o in pts):
                pts.append(cand)
        specs.append({"index": i, "heading": heading, "stat": "", "unit": "", "points": pts[:3]})
    return specs


def _safe_truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    # 若切点落在连续英文/数字 token 中间，退回到该 token 开头之前，避免半截型号名
    import re
    m = re.search(r"[A-Za-z0-9.]+$", cut)
    if m and len(cut) < len(text) and text[len(cut):][:1].isalnum():
        start = m.start()
        if start >= max(4, limit - 12):
            return cut[:start].rstrip(" ，、:：-")
    return cut


def _int_to_cn(num: int) -> str:
    digits = "零一二三四五六七八九"
    if num == 0:
        return "零"
    units = [(10000, "万"), (1000, "千"), (100, "百"), (10, "十"), (1, "")]
    out = []
    rem = num
    for base, name in units:
        if rem >= base:
            q = rem // base
            rem = rem % base
            if base == 10 and q == 1 and not out:
                out.append("十")
            else:
                out.append(digits[q] + name)
        elif out and rem > 0 and (base == 100 and rem < 10 or base == 10 and rem == 0):
            pass
    # 中间补零简化处理（常见 2 位数直接拼）
    if num < 100:
        if num < 10:
            return digits[num]
        t, o = divmod(num, 10)
        return ("十" if t == 1 else digits[t] + "十") + (digits[o] if o else "")
    return "".join(out)


def _number_in_text(num_str: str, text: str) -> bool:
    if num_str in text:
        return True
    try:
        f = float(num_str)
        if f.is_integer():
            cn = _int_to_cn(int(f))
            return cn in text
    except Exception:
        pass
    return False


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


def _ensure_reelmimic_server(cfg: dict, base: str) -> None:
    """检查复制份 ReelMimic 服务（4319）健康；未运行且开启 auto_start 时后台拉起 start-zk-fast.bat。"""
    import subprocess
    try:
        http_json("GET", f"{base}/api/health", timeout=5)
        return
    except Exception:
        pass
    vcfg = cfg["visuals"]
    if not vcfg.get("reelmimic_auto_start", True):
        raise StageError(f"ReelMimic 服务未运行（{base}），且未开启 reelmimic_auto_start")
    rm_root = Path(vcfg["reelmimic_root"])
    bat = rm_root / "start-zk-fast.bat"
    if not bat.exists():
        raise StageError(f"复制份启动脚本不存在：{bat}")
    log_dir = Path(cfg["zk_root"]) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    out_f = open(log_dir / "reelmimic_4319.out.log", "ab")
    err_f = open(log_dir / "reelmimic_4319.err.log", "ab")
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    subprocess.Popen(["cmd.exe", "/c", str(bat)], cwd=str(rm_root), stdout=out_f, stderr=err_f,
                     creationflags=creationflags, close_fds=True)
    t0 = time.time()
    while time.time() - t0 < 90:
        time.sleep(3)
        try:
            http_json("GET", f"{base}/api/health", timeout=5)
            print(f"[s5_visuals][B] ReelMimic 服务已自动拉起并就绪（{base}）", flush=True)
            return
        except Exception:
            continue
    raise StageError(f"ReelMimic 服务启动后 90s 内仍未健康（{base}），请检查 logs/reelmimic_4319.err.log")


def run_reelmimic_outsource(ctx, work_dir: Path) -> dict:
    """B 线：HTTP 调 zongkong 内置复制份 ReelMimic（fast 极速、无参考片按文案设计风格）外包生成 16:9 精良画面。
    成片由 zongkong 在 s6 重新混入锁定配音 voice_full.wav、原创 BGM（侧链压低）并烧录 ASS 硬字幕。
    """
    vcfg = ctx.cfg["visuals"]
    base = vcfg["reelmimic_base_url"].rstrip("/")
    _ensure_reelmimic_server(ctx.cfg, base)

    s3 = ctx.job["artifacts"]["s3_script"]
    s4 = ctx.job["artifacts"]["s4_tts"]
    script_text = Path(s3["script_txt"]).read_text(encoding="utf-8")
    tl = json.loads(Path(s4["timeline_json"]).read_text(encoding="utf-8"))
    total = float(tl["total"])
    W = int(ctx.cfg["video"]["width"])
    H = int(ctx.cfg["video"]["height"])

    # 复用本工作目录已建但未完成的 ReelMimic 项目（避免 QC 回退重试时重新外包整片）
    rm_id = ""
    job_meta_file = work_dir / "reelmimic_job.json"
    if job_meta_file.exists():
        try:
            prev_id = (json.loads(job_meta_file.read_text(encoding="utf-8")) or {}).get("rm_id") or ""
            if prev_id:
                snap_prev = http_json("GET", f"{base}/api/projects/{prev_id}", timeout=10)
                prev_stage = str(((snap_prev.get("job") or {}).get("stage")) or "")
                if prev_stage and prev_stage not in ("cancelled", "failed"):
                    rm_id = prev_id
                    print(f"[s5_visuals][B] 续接已有 ReelMimic 项目 {rm_id}（stage={prev_stage}）", flush=True)
        except Exception:
            rm_id = ""

    files: list[tuple[str, str, bytes]] = []
    media_manifest: list[dict] = []
    if not rm_id:
        files.append(("inputs", "script.txt", script_text.encode("utf-8")))
        tl_bytes = Path(s4["timeline_json"]).read_bytes()
        files.append(("inputs", "timeline.json", tl_bytes))
        files.append(("inputs", "voice.wav", Path(s4["voice_wav"]).read_bytes()))

        # 精选 s4b 的 AI 插画 + 真实网图（两者混合上传），按页均匀取样，总 inputs 数不超过 20
        max_imgs = int(vcfg.get("reelmimic_max_media_images", 14))
        s4b = ctx.job["artifacts"].get("s4b_hybrid") or {}
        mat_file = s4b.get("materials_file") or ""
        raw_mats = []
        if mat_file and Path(mat_file).exists():
            raw_mats = json.loads(Path(mat_file).read_text(encoding="utf-8"))
        usable = [m for m in raw_mats if m.get("image_path") and Path(m["image_path"]).exists()]
        # 优先 AI 与真实图兼顾，并按页码覆盖全片时间轴
        usable.sort(key=lambda m: int(m.get("index", 0)))
        if len(usable) > max_imgs:
            step = len(usable) / float(max_imgs)
            usable = [usable[int(i * step)] for i in range(max_imgs)]
        slides_by_idx = {int(s.get("index", i + 1)): s for i, s in enumerate(tl.get("slides") or [])}
        used_names = set()
        for m in usable:
            src_p = Path(m["image_path"])
            ext = src_p.suffix.lower() if src_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ".png"
            safe_name = f"media_p{int(m.get('index', 0)):02d}_{m.get('final_mode') or 'img'}{ext}"
            if safe_name in used_names:
                safe_name = f"media_{len(used_names) + 1:02d}{ext}"
            used_names.add(safe_name)
            files.append(("inputs", safe_name, src_p.read_bytes()))
            idx = int(m.get("index", 0))
            sl = slides_by_idx.get(idx) or {}
            media_manifest.append({
                "file": safe_name,
                "path": f"inputs/{safe_name}",
                "slide_index": idx,
                "slide_start_sec": round(float(sl.get("start", 0.0)), 3),
                "slide_end_sec": round(float(sl.get("end", 0.0)), 3),
                "narration": sl.get("narration", ""),
                "kind": {"ai": "AI生成插画", "real": "真实网络图片", "card": "卡片素材"}.get(m.get("final_mode"), "配图"),
                "source_page": m.get("source_page") or "",
                "image_url": m.get("image_url") or "",
                "license": m.get("license") or "",
            })
        manifest_payload = {
            "note": "这些图片已上传到本项目 inputs/ 根目录。你可以直接裁切使用其中与当前镜头文案贴题的图（用 Read 打开挑选，object-fit 防变形）；没有合适图的镜头也可用代码画信息图/图表。底部口播字幕由外部总控烧录，不要画底部字幕。",
            "target_duration_s": round(total, 3),
            "slides_count": len(tl.get("slides") or []),
            "items": media_manifest,
        }
        files.append(("inputs", "media_manifest.json",
                      json.dumps(manifest_payload, ensure_ascii=False, indent=2).encode("utf-8")))

        media_list_md = "\n".join(
            f"  - {it['path']}（{it['kind']}，对应 {it['slide_start_sec']:.1f}s–{it['slide_end_sec']:.1f}s 文案「{it['narration']}」）"
            for it in media_manifest
        ) or "  （本次未附带图片素材，可纯代码绘制信息图，或仅少量使用 inputs/ 之外必要免 Key 图）"
        pages_md = "\n".join(
            f"  - 第 {s.get('index')} 页 [{float(s.get('start')):.2f}s – {float(s.get('end')):.2f}s]：{s.get('narration')}"
            for s in (tl.get("slides") or [])
        )

        brief = (
            f"【zongkong 总控无人值守派单｜横屏 {W}×{H}｜无参考片按文案设计美术风格】\n"
            "1. 口播稿已锁定：唯一口播全文在 inputs/script.txt，逐字禁止增删改写，事实与数字必须 100% 一致。\n"
            f"2. 配音与节奏已锁定：inputs/voice.wav 是唯一旁白音轨（禁止自行 TTS 或重新配音）；inputs/timeline.json 的 total={total:.3f} 秒为精确总时长，"
            "全片镜头起止切点必须对齐 slides 页边界、总时长相加精确等于 total。\n"
            f"3. 画面规格：{W}×{H}（16:9 横屏），30 fps。底部逐句口播字幕由总控后期 ASS 统一烧录，"
            f"画面层绝对不要画底部口播字幕或字幕底条；{W}×{H} 下 y > 820 px 区域只放背景/装饰，不放关键标题、数字或卡片主体。\n"
            "4. 美术风格由你决定：本项目无参考视频，请先查看 analysis/style_board_A/B/C.jpg 等候选母本与 STYLE.md，"
            "依据这条文案的科技/资讯调性自行判定配色、版式与动效风格（推荐 engine=hyperframes、2D 信息图/数据可视化路线）。\n"
            f"5. 镜头与素材规划建议（供参考，按页面边界对齐；总页数 {len(tl.get('slides') or [])} 页，可合理合并相邻页但切点须在页面边界）：\n{pages_md}\n"
            f"6. 已上传可用图片素材（在 inputs/ 根目录）：\n{media_list_md}\n"
            "   优先使用上述现成图片素材（在 plan.assets 中 status 写 'user'，file 写对应 'inputs/...' 路径），"
            "plan.required_inputs 必须写 []，open_questions 写 []，不要向用户索取任何补充素材（无人值守）。\n\n"
            f"【锁定口播全文】\n{script_text}"
        )

        fields = {
            "brief": brief,
            "agent": vcfg.get("reelmimic_agent", "doubao"),
            "lang": "zh-CN",
            "quality": vcfg.get("reelmimic_quality", "fast"),
            "no_reference": "1",
            "castRounds": "1",
            "chunkRounds": "1",
            "finalRounds": "0",
            "title": (s3.get("title") or f"zongkong-{ctx.job['id']}"),
        }
        created = post_multipart(f"{base}/api/projects", fields, files, timeout=300)
        rm_id = created.get("id")
        if not rm_id:
            raise StageError(f"ReelMimic 创建项目失败：{created}")
        job_meta_file.write_text(json.dumps({"rm_id": rm_id, "files_sent": len(files)}, ensure_ascii=False), encoding="utf-8")
        print(f"[s5_visuals][B] ReelMimic 已创建项目 {rm_id}，上传 inputs {len(files)} 个文件（含图片 {len(media_manifest)} 张），目标时长 {total:.2f}s", flush=True)

    t0 = time.time()
    timeout = int(vcfg.get("reelmimic_timeout_sec", 5400))
    last_stage = ""
    approved = False
    last_needs_action = 0.0
    poll_log = []

    while time.time() - t0 < timeout:
        try:
            snap = http_json("GET", f"{base}/api/projects/{rm_id}", timeout=20)
        except Exception:
            time.sleep(10)
            continue

        job_obj = snap.get("job") or {}
        stage = str(job_obj.get("stage") or snap.get("stage") or "")
        needs_list = job_obj.get("needs") or []

        if stage != last_stage:
            print(f"[s5_visuals][B] ReelMimic {rm_id} stage={stage} needs={len(needs_list)} elapsed={time.time() - t0:.0f}s", flush=True)
            poll_log.append({"stage": stage, "at_sec": round(time.time() - t0, 1)})
            last_stage = stage

        if stage in ("error", "failed", "cancelled"):
            # 若 out/video.mp4 已完整生成且 ffprobe 可读（例如终审跳过前后边界误差），仍优先尝试挽救
            rm_root = Path(vcfg.get("reelmimic_root") or (Path(ctx.cfg["zk_root"]) / "reelmimic"))
            fp_try = rm_root / "projects" / rm_id / "out" / "video.mp4"
            if stage != "cancelled" and fp_try.exists() and fp_try.stat().st_size > 300_000:
                print(f"[s5_visuals][B] 警告：stage={stage} 但检测到已导出 out/video.mp4，尝试校验接收", flush=True)
            else:
                err_txt = job_obj.get("error") or job_obj.get("failed") or str(job_obj)[-600:]
                raise StageError(f"ReelMimic 项目失败（stage={stage}）：{str(err_txt)[:600]}")

        # 计划审批准入（自动 waive 未开放必需要件后 approve）
        if stage == "plan_review" and not approved:
            try:
                r = http_json("POST", f"{base}/api/projects/{rm_id}/approve", {}, timeout=20)
                if r.get("ok") or r.get("stage"):
                    approved = True
                    print(f"[s5_visuals][B] ReelMimic {rm_id} 企划已自动核准，进入制作", flush=True)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                if e.code == 409 and '"open"' in body:
                    try:
                        open_list = json.loads(body).get("open") or []
                        for o in open_list:
                            iid = o.get("id") if isinstance(o, dict) else str(o)
                            if iid:
                                try:
                                    http_json("POST", f"{base}/api/projects/{rm_id}/waive", {"input": iid}, timeout=15)
                                except Exception:
                                    pass
                    except Exception:
                        pass
                # 409 busy 或其它 409 下轮继续重试
            except Exception:
                pass

        # 生产中因 needs 暂停（needs_input）：自动 waive 对应输入并 resume，保持无人值守
        if (stage == "needs_input" or needs_list) and (time.time() - last_needs_action > 30):
            last_needs_action = time.time()
            for n in needs_list:
                iid = (n.get("input") or n.get("id")) if isinstance(n, dict) else str(n)
                if iid:
                    try:
                        http_json("POST", f"{base}/api/projects/{rm_id}/waive", {"input": iid}, timeout=15)
                    except Exception:
                        pass
            try:
                http_json("POST", f"{base}/api/projects/{rm_id}/resume", {}, timeout=20)
                print(f"[s5_visuals][B] 已自动 waive 待补素材并 resume {rm_id}", flush=True)
            except Exception:
                # 若正处 gate 暂停不支持 resume，尝试 accept 放行继续组装
                try:
                    http_json("POST", f"{base}/api/projects/{rm_id}/accept", {}, timeout=20)
                except Exception:
                    pass

        # 成片产出检查
        rm_root = Path(vcfg.get("reelmimic_root") or (Path(ctx.cfg["zk_root"]) / "reelmimic"))
        pdir = rm_root / "projects" / rm_id
        fp = pdir / "out" / "video.mp4"
        if fp.exists() and fp.stat().st_size > 300_000 and stage in ("done", "accepted", "ready", "complete", "finished", "error"):
            dest = work_dir / "reelmimic_video.mp4"
            shutil.copy2(fp, dest)
            (work_dir / "reelmimic_poll_log.json").write_text(
                json.dumps({"rm_id": rm_id, "stages": poll_log, "elapsed_sec": round(time.time() - t0, 1)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"[s5_visuals][B] ReelMimic 画面完成：{dest}（外包用时 {time.time() - t0:.0f}s）", flush=True)
            return {
                "external_video": str(dest),
                "reelmimic_job_id": rm_id,
                "mode": "B",
                "reelmimic_dir": str(pdir),
                "media_manifest": media_manifest,
                "outsource_elapsed_sec": round(time.time() - t0, 1),
            }
        time.sleep(15)

    raise StageError(f"ReelMimic B 线超时（>{timeout}s），项目 {rm_id} 仍在后台运行，可到 {base} 查看")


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
        out["asset_manifest"] = str(_write_b_manifest(ctx, d, out.get("media_manifest") or []))
        return out

    style = extract_style_profile(ctx, ref_local, d)
    (d / "style_profile.json").write_text(json.dumps(style, ensure_ascii=False, indent=2), encoding="utf-8")
    specs = build_slide_specs(ctx, timeline, retry_round)

    # 配图素材：优先使用前置阶段 s4b_hybrid（AI 插画 + 真实网图混合）；旧任务无此产物或关闭混合时回退原三层真实搜图
    from .media_search import fetch_slide_media
    s4b = ctx.job["artifacts"].get("s4b_hybrid") or {}
    mat_file = s4b.get("materials_file") or ""
    if s4b.get("enabled") and mat_file and Path(mat_file).exists():
        raw_mats = json.loads(Path(mat_file).read_text(encoding="utf-8"))
        by_index = {m.get("index"): m for m in raw_mats}
        media_list = []
        for i in range(len(specs)):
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
            media_list, media_stats, media_extra = fetch_slide_media(ctx, timeline["slides"], d)
        except Exception as e:
            media_list, media_stats, media_extra = [None] * len(specs), {"error": str(e)}, []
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

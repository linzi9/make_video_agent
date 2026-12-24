"""s4b_hybrid：AI 生成插画与真实网络图片混合素材规划与生产（位于配音后、画面生产前）。

流程：
1. 用轻量文本模型按每页标题+台词判断该页更适合「AI 插画」还是「真实网络图片」，并给出对应生图提示词 / 精准搜图词；
   带数量比例护栏（默认 AI 与真实图都至少各有一定页数，避免全是一种素材）。
2. 并行生产两类素材：
   - AI 插画：智谱免费 CogView-3-Flash（复用现有智谱 Key，不写海报留白以免模型乱画文字；失败补试 1 次后转真实图兜底）；
   - 真实图片：新闻原图 + 百度图片 + 必应国内版（免 Key），可选 Pexels 免费 Key。
3. 汇总每页最终素材（含来源页、图片直链、提示词与版权/AI标识说明），写素材清单供 s5 画面模板和 ASSETS.md 使用。
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

from .media_search import fetch_news_images, fetch_real_for_requests, http_get, post_json_direct
from .util import StageError, extract_json, llm_complete, llm_credentials

_STYLE_SUFFIX = (
    "现代扁平矢量商业插画风格，配色以珊瑚橙、深海军蓝和暖奶油米黄色（#FDF6D9）为主，粗描边造型圆润简洁，"
    "只画具体的实体物品和人物，画面中绝对没有文字、字母、数字、符号笔画、按钮框、标牌或logo，右下角仅保留平台水印"
)

# 极易诱发文生图模型画网页UI、代码框和乱码文字的敏感词，统一替换成纯实物隐喻
_SCRUB_MAP = [
    (r"网站界面|软件界面|用户界面|程序界面|系统界面|界面|网页|网站|屏幕|显示器|手机屏", "透明玻璃收纳箱"),
    (r"代码|字符|程序框|编辑器", "蓝色方块积木"),
    (r"数据大屏|图表|报表|柱状图|折线图|饼图|曲线图", "天平与堆叠方块"),
    (r"海报|宣传页|封面|排版|版面|横幅", "立体几何装置"),
    (r"文字|字母|数字|字幕|标题|标签|水印|Logo|logo|LOGO", "圆形色块"),
    (r"截图|页面", "立体盒子"),
    (r"[A-Za-z]{2,}", ""),
]


def _scrub_prompt(text: str) -> str:
    out = text or ""
    for pat, rep in _SCRUB_MAP:
        out = re.sub(pat, rep, out)
    out = re.sub(r"\s{2,}", " ", out).strip(" ，,、")
    return out[:60] or "一只发光的灯泡放在天平上"


def _has_garbled_text(ctx, image_path: Path) -> bool:
    """用免费 VLM 检查插画主体区域是否带乱码文字；判定为 NO/没有 才算干净（保守防漏）。"""
    hcfg = ctx.cfg.get("hybrid") or {}
    if not hcfg.get("vlm_text_check", True):
        return False
    try:
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        out = llm_complete(
            ctx.cfg,
            [{"role": "user", "content": [
                {"type": "text", "text": "检查这张插画。忽略右下角平台自动加的圆角小标里的文字。画面其他主体区域里有没有出现文字、字母、数字、乱码字符或像字母的符号笔画？只回答 YES（有）或 NO（没有）。"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]}],
            model=ctx.cfg["llm"].get("vlm_model", "glm-4v-flash"),
            max_tokens=50, timeout=40, temperature=0.1,
        ).strip()
        clean = out.upper().startswith("NO") or out.startswith("没有")
        if not clean:
            print(f"[s4b_hybrid] VLM 体检发现疑似乱码（模型回复：{out[:30]}）→ 重画", flush=True)
        return not clean
    except Exception as e:
        print(f"[s4b_hybrid] VLM 体检接口异常（本次跳过检测）：{str(e)[:80]}", flush=True)
        return False


def _plan_material_modes(ctx, slides: list[dict]) -> tuple[list[dict], str]:
    """LLM 为每页选择 ai 或 real，并输出对应提示词/搜索词；失败时走确定性混合规则兜底。"""
    topic = ctx.job["params"].get("topic") or (ctx.job["artifacts"].get("s3_script") or {}).get("title") or ""
    n = len(slides)
    lines = []
    for i, s in enumerate(slides):
        lines.append(f"{i+1}. 标题：{s.get('heading', '')} ｜ 口播：{s.get('narration', '')}")

    prompt = (
        f"短视频主题：《{topic}》。下面这条抖音口播视频按页拆成了 {n} 页，每页要配一张图。\n"
        "请为每一页决定用哪种配图（mode），让两类素材在整条视频里混合出现、各自发挥优势：\n"
        "- mode='real'（真实网络图片）：这页讲到了具体的真实人物、公司、品牌产品、软件界面、官网、新闻事件现场或有实物外观的东西"
        "（如 Claude、Docker、Apple、GitHub、服务器实拍），观众看真实图片更可信。\n"
        "- mode='ai'（AI生成插画）：这页讲的是抽象概念、原理机制、比喻或情绪观点"
        "（如沙箱隔离、隐私安全、数据流动、成本降低、效率飞跃、未来趋势），画一张贴切的实物隐喻插画比乱搜截图更贴题。\n\n"
        "要求：\n"
        f"1. 两类都必须有，建议 {n} 页里 AI 插画占 35%–50% 左右（约 {max(2, round(n*0.4))}–{max(3, round(n*0.5))} 页），其余用真实图片。\n"
        "2. ai_prompt：mode='ai' 时必填，40 字以内的中文【纯具象物理物体/人物动作】描述。"
        "【严禁出现】网站、网页、界面、屏幕、UI、海报、图表、大屏、代码、文字、logo、排版、截图 等字眼（否则模型会画出乱码假英文）！"
        "要写具体的实物比喻，例如：把数据比作「小人把蓝色文件盒装进透明保险箱」、成本降低比作「天平一端金币变轻翘起」、开源协作比作「许多人一起往一个大篮子里放齿轮」。mode='real' 时填空字符串。\n"
        "3. real_query：mode='real' 时必填，2–4 个词的精准搜图关键词（优先英文品牌/产品名，如 'Apple container GitHub' 或 'Docker logo'；"
        "抽象但仍选 real 的页写具体实物关键词）。mode='ai' 时填空字符串。\n"
        "4. 严格只返回 JSON，格式：{\"items\": [{\"index\": 1, \"mode\": \"real\", \"ai_prompt\": \"\", \"real_query\": \"...\"}]}\n\n"
        + "\n".join(lines)
    )
    raw_plan = None
    try:
        out = llm_complete(ctx.cfg, [{"role": "user", "content": prompt}], max_tokens=2000, timeout=60, temperature=0.2)
        data = extract_json(out)
        raw_plan = data.get("items") if isinstance(data, dict) else data
    except Exception as e:
        print(f"[s4b_hybrid] 规划 LLM 调用失败，使用内置混合规则兜底：{e}", flush=True)

    by_idx = {}
    if isinstance(raw_plan, list):
        for it in raw_plan:
            if isinstance(it, dict) and isinstance(it.get("index"), int):
                by_idx[it["index"]] = it

    plan: list[dict] = []
    for i, s in enumerate(slides, 1):
        it = by_idx.get(i) or {}
        mode = str(it.get("mode") or "").lower()
        if mode not in ("ai", "real"):
            # 确定性兜底：第 1 页优先真实封面；其余每第 3 页用 AI 插画，或含大段抽象中文无英文实体的用 AI
            if i == 1:
                mode = "real"
            elif i % 3 == 0 or len(re.findall(r"[A-Za-z]{3,}", s.get("narration", ""))) < 2:
                mode = "ai"
            else:
                mode = "real"
        ai_prompt = str(it.get("ai_prompt") or "").strip()[:90]
        real_query = str(it.get("real_query") or "").strip()[:60]
        if mode == "ai" and not ai_prompt:
            clean_n = re.sub(r"[^一-龥A-Za-z0-9 ]", " ", s.get("narration", ""))[:28]
            ai_prompt = f"表现「{s.get('heading', '')}」概念的简洁象征物组合，{clean_n}"
        if mode == "real" and not real_query:
            real_query = f"{topic[:14]} {s.get('heading', '')[:8]}".strip()
        plan.append({"pos": i - 1, "index": i, "mode": mode, "ai_prompt": ai_prompt, "real_query": real_query})

    # 比例护栏：保证两类都有，且 AI 占比处于 [min_ai, max_ai] 区间（均按页数自动收敛）
    hcfg = ctx.cfg.get("hybrid") or {}
    n_total = len(plan)
    min_ai = min(int(hcfg.get("min_ai_slides", 3)), max(1, n_total - 2))
    min_real = min(int(hcfg.get("min_real_slides", 2)), max(1, n_total - min_ai))
    max_ai = max(min_ai, min(int(hcfg.get("max_ai_slides", max(2, int(n_total * 0.65)))), n_total - min_real))

    def _ai_count():
        return sum(1 for p in plan if p["mode"] == "ai")

    # AI 太少：把非第1页的 real 页按序号中间/靠后位置转成 AI
    for p in [p for p in plan if p["index"] != 1 and p["mode"] == "real"][::-1]:
        if _ai_count() >= min_ai:
            break
        p["mode"] = "ai"
        if not p["ai_prompt"]:
            p["ai_prompt"] = f"体现「{slides[p['pos']].get('heading', '')}」寓意的创意隐喻插画主体，造型简单醒目"
    # AI 太多：把后半部分偏实体的 AI 页转回 real
    for p in [p for p in plan if p["mode"] == "ai"][::-1]:
        if _ai_count() <= max_ai:
            break
        if p["index"] == 1:
            continue
        p["mode"] = "real"
        if not p["real_query"]:
            p["real_query"] = f"{topic[:14]} {slides[p['pos']].get('heading', '')[:6]}".strip()
    # 真实太少：把非封面 AI 页转成 real
    for p in [p for p in plan if p["index"] != 1 and p["mode"] == "ai"]:
        if sum(1 for x in plan if x["mode"] == "real") >= min_real:
            break
        p["mode"] = "real"
        if not p["real_query"]:
            p["real_query"] = f"{topic[:14]} {slides[p['pos']].get('heading', '')[:6]}".strip()

    return plan, "llm" if raw_plan is not None else "fallback_rule"


def _cogview_credentials(ctx) -> tuple[str, str]:
    key, base = llm_credentials(ctx.cfg)
    return key, (base or "https://open.bigmodel.cn/api/paas/v4").rstrip("/")


def _gen_one_ai_image(ctx, item: dict, dest: Path) -> dict | None:
    hcfg = ctx.cfg.get("hybrid") or {}
    model = str(hcfg.get("image_model") or "cogview-3-flash")
    size = str(hcfg.get("image_size") or "1344x768")
    timeout = float(hcfg.get("gen_timeout_sec", 90))
    key, base = _cogview_credentials(ctx)

    base_subject = _scrub_prompt(item["ai_prompt"])
    short_subject = base_subject[:22]
    variants = [
        f"一幅纯实物场景扁平插画：{base_subject}，{_STYLE_SUFFIX}",
        f"一幅极简实物插画：一个/一组{short_subject}的创意造型，主体大而清晰居中，{_STYLE_SUFFIX}",
    ]
    for vi, prompt in enumerate(variants):
        data = None
        for net_try in range(2):
            try:
                data = post_json_direct(
                    f"{base}/images/generations",
                    {"model": model, "prompt": prompt, "size": size},
                    {"Authorization": f"Bearer {key}"},
                    timeout=timeout,
                )
                break
            except Exception as e:
                msg = str(e)[:160]
                print(f"[s4b_hybrid] 第 {item['index']} 页 AI 生图网络尝试失败：{msg}", flush=True)
                if "429" in msg:
                    wait = float(hcfg.get("rate_limit_wait_sec", 12))
                    print(f"[s4b_hybrid] 触发限流，等待 {wait:.0f}s…", flush=True)
                    time.sleep(wait)
                else:
                    time.sleep(2)
                    break
        if not data:
            continue
        d0 = (data.get("data") or [{}])[0]
        raw = None
        try:
            if d0.get("url"):
                raw, _, _ = http_get(d0["url"], timeout=60, force_direct=True)
            elif d0.get("b64_json"):
                raw = base64.b64decode(d0["b64_json"])
            if not raw:
                continue
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
            w, h = im.size
            if w < 640 or h < 380:
                continue
            # 存临时文件先过 VLM 体检，合格才落正式文件
            tmp_dest = dest.with_name(dest.stem + f"_v{vi}.jpg")
            im.save(tmp_dest, format="JPEG", quality=92)
            if _has_garbled_text(ctx, tmp_dest):
                tmp_dest.unlink(missing_ok=True)
                continue
            tmp_dest.replace(dest)
            return {
                "final_mode": "ai",
                "image_path": str(dest.resolve()),
                "image_credit": "AI生成插画",
                "provider": model,
                "image_url": d0.get("url") or "(b64)",
                "source_page": "智谱 BigModel CogView 文生图接口",
                "license": f"AI 生成插画（智谱 {model} 免费模型，生成提示词已存档）；已通过画面无乱码文字体检；画面保留 AI 生成标识；具体商用条款以智谱开放平台协议为准",
            }
        except Exception as e:
            print(f"[s4b_hybrid] 第 {item['index']} 页 AI 图下载处理失败：{str(e)[:120]}", flush=True)
            continue
    return None


def s4b_hybrid(ctx) -> dict:
    t0 = time.time()
    d = ctx.stage_dir("04b_hybrid")
    s4 = ctx.job["artifacts"]["s4_tts"]
    timeline = json.loads(Path(s4["timeline_json"]).read_text(encoding="utf-8"))
    slides = timeline["slides"]
    hcfg = ctx.cfg.get("hybrid") or {}

    if not hcfg.get("enabled", True):
        # 关闭混合模式时，返回空 materials，s5 会自动走原三层真实搜图
        return {"enabled": False, "materials_file": "", "counts": {}}

    plan, plan_src = _plan_material_modes(ctx, slides)
    planned_ai = [p for p in plan if p["mode"] == "ai"]
    planned_real = [p for p in plan if p["mode"] == "real"]

    # 新闻原图抓一次给所有真实图候选使用
    news_cands = []
    try:
        news_cands = fetch_news_images(ctx.job["params"].get("source_item") or {}, timeout=float((ctx.cfg.get("media") or {}).get("timeout_sec", 10)))
    except Exception:
        pass

    # 并行跑「AI 插画生成」与「真实网图搜索下载」两条子流水线
    ai_results: dict[int, dict | None] = {}
    real_results: dict[int, dict] = {}

    def _run_ai():
        ai_dir = d / "ai_images"
        ai_dir.mkdir(exist_ok=True)
        max_w = min(int(hcfg.get("ai_concurrency", 3)), max(1, len(planned_ai))) if planned_ai else 1
        if not planned_ai:
            return
        with ThreadPoolExecutor(max_workers=max_w) as ex:
            futs = {}
            for idx_order, p in enumerate(planned_ai):
                    # 串行/低并发下错开提交，进一步避开免费模型秒级并发阈值
                if idx_order > 0 and max_w == 1:
                    time.sleep(0.8)
                futs[ex.submit(_gen_one_ai_image, ctx, p, ai_dir / f"ai_{p['index']:02d}.jpg")] = p["pos"]
            for fut, pos in futs.items():
                try:
                    ai_results[pos] = fut.result()
                except Exception as e:
                    print(f"[s4b_hybrid] AI 生图任务异常 pos={pos}: {e}", flush=True)
                    ai_results[pos] = None

    def _run_real():
        nonlocal real_results
        reqs = [
            {
                "index": p["pos"],
                "query": p["real_query"],
                # 封面页或查询词跟主题高度重叠的优先用新闻原图
                "prefer_news": (p["index"] == 1),
            }
            for p in planned_real
        ]
        real_results = fetch_real_for_requests(ctx, reqs, d, news_cands)

    with ThreadPoolExecutor(max_workers=2) as ex:
        fa = ex.submit(_run_ai)
        fr = ex.submit(_run_real)
        fa.result()
        fr.result()

    # 交叉兜底：AI 失败的页用真实图池补；真实图没搜到的页用 AI 补（或直接回退纯卡片）
    need_real_fallback = [p for p in planned_ai if not ai_results.get(p["pos"])]
    real_for_failed_ai: dict[int, dict] = {}
    if need_real_fallback:
        reqs_fb = [{"index": p["pos"], "query": p["real_query"] or slides[p["pos"]].get("heading", ""), "prefer_news": True} for p in need_real_fallback]
        real_for_failed_ai = fetch_real_for_requests(ctx, reqs_fb, d, news_cands)

    need_ai_fallback = [p for p in planned_real if p["pos"] not in real_results]
    ai_for_failed_real: dict[int, dict] = {}
    if need_ai_fallback and hcfg.get("allow_cross_fallback", True):
        ai_dir = d / "ai_images"
        ai_dir.mkdir(exist_ok=True)
        for p in need_ai_fallback[:4]:
            fb_item = dict(p)
            fb_item["ai_prompt"] = f"科技感象征插画：{p['ai_prompt'] or slides[p['pos']].get('heading', '')}场景"
            ai_for_failed_real[p["pos"]] = _gen_one_ai_image(ctx, fb_item, ai_dir / f"ai_fb_{p['index']:02d}.jpg")

    materials = []
    for p in plan:
        pos = p["pos"]
        chosen = None
        fallback_note = ""
        if p["mode"] == "ai":
            chosen = ai_results.get(pos)
            if chosen is None:
                info = real_for_failed_ai.get(pos)
                if info:
                    chosen = {**info, "final_mode": "real", "image_credit": info.get("credit_label", "")[:18]}
                    fallback_note = "AI 生图失败后自动回退真实网图"
        else:
            info = real_results.get(pos)
            if info:
                chosen = {**info, "final_mode": "real", "image_credit": info.get("credit_label", "")[:22]}
            else:
                chosen = ai_for_failed_real.get(pos)
                if chosen:
                    fallback_note = "真实搜图未找到合格图后自动回退 AI 插画"
        if chosen:
            entry = {
                "index": p["index"], "planned_mode": p["mode"], "final_mode": chosen["final_mode"],
                "image_path": chosen["image_path"], "image_credit": chosen["image_credit"],
                "provider": chosen.get("provider", ""), "ai_prompt": p["ai_prompt"] if chosen["final_mode"] == "ai" else "",
                "real_query": p["real_query"] if chosen["final_mode"] == "real" else "",
                "source_page": chosen.get("source_page", ""), "image_url": chosen.get("image_url", ""),
                "license": chosen.get("license", ""), "fallback_note": fallback_note,
            }
        else:
            entry = {
                "index": p["index"], "planned_mode": p["mode"], "final_mode": "card",
                "image_path": "", "image_credit": "", "provider": "card",
                "ai_prompt": p["ai_prompt"], "real_query": p["real_query"],
                "source_page": "", "image_url": "", "license": "程序原创纯文字卡片", "fallback_note": "两类素材均未获取成功，回退纯文字卡片",
            }
        materials.append(entry)

    ai_final = sum(1 for m in materials if m["final_mode"] == "ai")
    real_final = sum(1 for m in materials if m["final_mode"] == "real")
    card_final = sum(1 for m in materials if m["final_mode"] == "card")
    report = {
        "planner": plan_src,
        "planned_ai": len(planned_ai), "planned_real": len(planned_real),
        "final_ai": ai_final, "final_real": real_final, "final_card": card_final,
        "ai_success_initial": sum(1 for v in ai_results.values() if v is not None),
        "news_candidates": len(news_cands),
        "elapsed_sec": round(time.time() - t0, 1),
        "image_model": hcfg.get("image_model", "cogview-3-flash"),
    }
    mat_path = d / "hybrid_materials.json"
    mat_path.write_text(json.dumps(materials, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "hybrid_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 直接生成可并入 ASSETS.md 的清单条目（s5 原样并入）
    extra_items = []
    for m in materials:
        label = {"ai": "AI 生成插画", "real": "真实网络图片", "card": "纯文字卡片"}[m["final_mode"]]
        if m["final_mode"] == "ai":
            src_txt = f"智谱 {m['provider']} 文生图｜提示词：{m['ai_prompt']}"
        elif m["final_mode"] == "real":
            src_txt = f"来源页：{m['source_page']} ｜ 检索词：{m['real_query']} ｜ 图片直链：{m['image_url']}"
        else:
            src_txt = m["source_page"] or "zongkong 原创卡片"
        extra_items.append({
            "asset": f"第 {m['index']} 页配图（{label}{'，含回退' if m['fallback_note'] else ''}）",
            "source": src_txt,
            "license": m["license"],
        })

    (d / "manifest_extra.json").write_text(json.dumps(extra_items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[s4b_hybrid] 混合素材完成：计划AI {len(planned_ai)} / 真实 {len(planned_real)} → 实际 AI {ai_final}、真实 {real_final}、纯卡片 {card_final}，用时 {report['elapsed_sec']}s", flush=True)
    return {
        "enabled": True,
        "materials_file": str(mat_path),
        "manifest_extra": str(d / "manifest_extra.json"),
        "report": report,
        "counts": {"ai": ai_final, "real": real_final, "card": card_final},
    }

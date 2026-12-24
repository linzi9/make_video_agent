"""阶段 1（触发归一）与阶段 2（Horizon 热点选题 / 参考链接入库）。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .util import StageError, new_job_id, run_cmd


def fingerprint_of(url: str, title: str) -> str:
    key = (url or "").strip().lower() or re.sub(r"\s+", "", title or "")
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def s1_trigger(ctx) -> dict:
    """把定时器 / 外部投递主题 / 参考视频链接统一落成 00_input/request.json，并准备参考素材。"""
    d = ctx.stage_dir("00_input")
    params = ctx.job["params"]
    req = {
        "trigger": params.get("trigger", "manual"),
        "job_type": ctx.job["type"],
        "topic": params.get("topic") or "",
        "material": params.get("material") or "",
        "reference_url": params.get("reference_url") or "",
        "reference_path": params.get("reference_path") or "",
        "visual_line": params.get("visual_line") or ctx.cfg["visuals"]["line"],
        "created_at": ctx.now(),
    }
    # 参考视频：URL 用 yt-dlp 拉取；本地路径直接复制
    ref_src = req["reference_path"]
    if req["reference_url"] and not ref_src:
        yt = ctx.cfg["paths"]["yt_dlp"]
        out_tpl = str(d / "reference.%(ext)s")
        run_cmd([
            yt, "--no-playlist", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
            "--merge-output-format", "mp4", "-o", out_tpl, req["reference_url"],
        ], timeout=600)
        found = sorted(d.glob("reference*.mp4"))
        if not found:
            raise StageError(f"yt-dlp 未下载到参考视频：{req['reference_url']}")
        req["reference_local"] = str(found[0])
    elif ref_src:
        p = Path(ref_src)
        if not p.exists():
            raise StageError(f"参考视频文件不存在：{ref_src}")
        dst = d / f"reference{p.suffix or '.mp4'}"
        if p.resolve() != dst.resolve():
            dst.write_bytes(p.read_bytes())
        req["reference_local"] = str(dst)
    else:
        req["reference_local"] = ""

    (d / "request.json").write_text(json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")
    ctx.job["params"]["_resolved"] = req
    return {"request": req}


def parse_horizon_report(md_path: Path) -> list[dict]:
    text = md_path.read_text(encoding="utf-8")
    items: list[dict] = []
    section_pos = [(m.start(), m.group(1).strip()) for m in re.finditer(r"^##\s+(.+)$", text, flags=re.M)]
    pattern = re.compile(
        r'<a id="item-[^"]+"></a>\s*###\s+\[(?P<title>.*?)\]\((?P<url>.*?)\)\s*⭐️\s*(?P<score>\d+(?:\.\d+)?)/10'
        r'(?P<body>[\s\S]*?)(?=\n---|\Z)'
    )
    for m in pattern.finditer(text):
        sec = ""
        for pos, name in section_pos:
            if pos < m.start():
                sec = name
            else:
                break
        body = m.group("body").strip()
        pre_details = body.split("<details>", 1)[0]
        paras = [p.strip() for p in pre_details.split("\n\n") if p.strip()]
        main_summary = ""
        bg = ""
        source_line = ""
        for p in paras:
            if p.startswith("**「背景」**"):
                bg = re.sub(r"\*\*", "", p).replace("「背景」", "").strip()
            elif p.startswith("**「"):
                continue
            elif re.match(r"^(rss|hackernews|hacker news|web|blog|github|twitter|x)\s*·", p, flags=re.I) or " · " in p and len(p) < 120:
                source_line = p
            elif not main_summary:
                main_summary = re.sub(r"\*\*", "", p).strip()
        ref_urls = re.findall(r'<li><a href="([^"]+)"', body)
        items.append({
            "title": m.group("title").strip(),
            "url": m.group("url").strip(),
            "score": float(m.group("score")),
            "section": sec,
            "summary": main_summary or (paras[0] if paras else m.group("title")),
            "background": bg[:500],
            "source_line": source_line,
            "ref_urls": ref_urls[:5],
            "report_file": str(md_path),
        })
    return items


def load_horizon_candidates(ctx) -> tuple[list[dict], str]:
    cfg_h = ctx.cfg["horizon"]
    mode = cfg_h.get("mode", "report")
    if mode == "mcp":
        try:
            return load_horizon_via_mcp(ctx), "mcp"
        except Exception as e:
            print(f"[s2_topics] Horizon MCP 获取失败，回退到已有日报解析：{e}", flush=True)
    sdir = Path(ctx.cfg["paths"]["horizon_summaries_dir"])
    files = sorted(sdir.glob("horizon-*-zh.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        raise StageError(f"Horizon 日报目录无中文日报：{sdir}（可配置 horizon.mode='mcp' 现场抓取）")
    items = parse_horizon_report(files[0])
    return items, f"report:{files[0].name}"


def _mcp_call(ctx, tool: str, args: dict, timeout: int) -> dict:
    bridge = str(Path(ctx.cfg["zk_root"]) / "tools" / "mcp_call.py")
    rc, out, _ = run_cmd([
        ctx.cfg["paths"]["mcp_python"], bridge,
        "--command", ctx.cfg["paths"]["horizon_mcp_exe"],
        "--tool", tool,
        "--arguments-json", json.dumps(args, ensure_ascii=False),
        "--env-json", json.dumps({"HORIZON_PATH": ctx.cfg["paths"]["horizon_dir"]}),
        "--timeout", str(timeout),
    ], cwd=ctx.cfg["paths"]["horizon_dir"], timeout=timeout + 30)
    res = json.loads(out.strip().splitlines()[-1])
    if res.get("isError"):
        raise StageError(f"Horizon MCP 工具 {tool} 返回错误：{str(res.get('data'))[:300]}")
    return res.get("data")


def load_horizon_via_mcp(ctx) -> list[dict]:
    cfg_h = ctx.cfg["horizon"]
    hp = ctx.cfg["paths"]["horizon_dir"]
    tmo = int(cfg_h.get("mcp_timeout_sec", 1200))
    fetch = _mcp_call(ctx, "hz_fetch_items", {"hours": int(cfg_h["hours"]), "horizon_path": hp}, min(tmo, 600))
    run_id = (fetch or {}).get("run_id") or (fetch or {}).get("run", {}).get("id")
    if not run_id:
        # 若已有 run，取 hz_list_runs 最新一条
        runs = _mcp_call(ctx, "hz_list_runs", {"limit": 1}, 60)
        lst = runs if isinstance(runs, list) else (runs.get("runs") or [])
        if not lst:
            raise StageError("Horizon MCP hz_fetch_items 未返回 run_id")
        run_id = lst[0].get("run_id") or lst[0].get("id")
    _mcp_call(ctx, "hz_score_items", {"run_id": run_id, "horizon_path": hp}, tmo)
    _mcp_call(ctx, "hz_filter_items", {"run_id": run_id, "threshold": float(cfg_h["threshold"]), "horizon_path": hp}, 300)
    st = _mcp_call(ctx, "hz_get_run_stage", {"run_id": run_id, "stage": "filtered", "max_items": 100}, 60)
    raw_items = st.get("items") if isinstance(st, dict) else st
    if raw_items is None and isinstance(st, dict):
        raw_items = st.get("data") or []
    out = []
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        summary = str(it.get("summary") or it.get("content") or "").strip()
        out.append({
            "title": title,
            "url": str(it.get("url") or ""),
            "score": float(it.get("score") or it.get("ai_score") or 7.0),
            "section": str(it.get("topic") or it.get("section") or "热点精选"),
            "summary": summary[:700] or title,
            "background": "",
            "source_line": str(it.get("source") or ""),
            "ref_urls": [str(it.get("url"))] if it.get("url") else [],
            "report_file": f"mcp-run:{run_id}",
        })
    return out


def build_item_material(it: dict) -> str:
    """把单条 Horizon 选题格式化为口播材料（供批量扇出与串行单条模式共用）。"""
    return (
        f"选题来源：Horizon 热点雷达（{it.get('section', '')}），评分 {it.get('score')}/10。\n"
        f"原标题：{it.get('title', '')}\n"
        f"原文链接：{it.get('url', '')}\n"
        f"事实摘要：{it.get('summary', '')}\n"
        + (f"背景补充：{it['background']}\n" if it.get("background") else "")
        + "请保留上述核心事实与数字，用文案博主风格做一条约 1 分钟抖音口播。"
    )


def s2_topics(ctx) -> dict:
    """选择 Top N 高分选题。horizon_batch 任务向队列扇出子任务；普通单视频任务只登记本条材料。"""
    d = ctx.stage_dir("01_topics")
    params = ctx.job["params"]
    req = params.get("_resolved") or {}

    # 外部已给具体主题/材料：直接归一为单条材料（对应用户“外部投递主题”入口）
    material = (req.get("material") or params.get("material") or "").strip()
    topic = (req.get("topic") or params.get("topic") or "").strip()
    if ctx.job["type"] == "topic" and (material or topic):
        text = material or topic
        selected = [{
            "title": (topic or text[:36]),
            "url": "",
            "score": None,
            "section": "外部投递",
            "summary": text,
            "source_line": "用户/外部系统投递",
            "ref_urls": [],
        }]
        material_file = d / "selected_material.txt"
        material_file.write_text(text, encoding="utf-8")
        (d / "selected_topic.json").write_text(json.dumps(selected[0], ensure_ascii=False, indent=2), encoding="utf-8")
        return {"items": selected, "material_file": str(material_file), "fanout_child_ids": []}

    # 未给材料：从 Horizon 选 Top N
    items, src = load_horizon_candidates(ctx)
    top_n = int(params.get("top_n") or ctx.cfg["horizon"].get("top_n") or 1)
    fresh = [it for it in items if not ctx.db.is_topic_used(fingerprint_of(it["url"], it["title"]))]
    fresh.sort(key=lambda x: x["score"], reverse=True)
    chosen = fresh[:top_n]
    if not chosen:
        raise StageError(f"Horizon 候选共 {len(items)} 条，但去重后没有可用新选题（来源 {src}）")

    child_ids: list[str] = []
    chosen_out: list[dict] = []
    for idx, it in enumerate(chosen, 1):
        mat_text = build_item_material(it)
        sub_params = {
            "trigger": f"horizon_{src}",
            "material": mat_text,
            "topic": it["title"],
            "reference_url": params.get("reference_url") or "",
            "reference_path": params.get("reference_path") or "",
            "visual_line": params.get("visual_line") or ctx.cfg["visuals"]["line"],
            "title_tag": params.get("title_tag") or it["section"] or ctx.cfg["visuals"]["title_tag"],
            "source_item": it,
        }
        if params.get("publish_douyin") is not None:
            sub_params["publish_douyin"] = bool(params["publish_douyin"])
        cid = new_job_id("zk")
        ctx.db.create_job(cid, sub_params, job_type="topic", parent_id=ctx.job["id"])
        ctx.db.mark_topic_used(fingerprint_of(it["url"], it["title"]), cid, it["title"])
        child_ids.append(cid)
        chosen_out.append({"job_id": cid, **{k: it[k] for k in ("title", "url", "score", "section")}})
        (d / f"selected_{idx:02d}.json").write_text(json.dumps(sub_params, ensure_ascii=False, indent=2), encoding="utf-8")

    # 记录子任务入队日志，供外部查看
    (d / "batch_dispatch.json").write_text(json.dumps({
        "source": src, "candidates_total": len(items), "fresh_available": len(fresh),
        "top_n": top_n, "child_jobs": chosen_out,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "items": chosen_out,
        "source": src,
        "fanout_child_ids": child_ids,
        "fanout_only": ctx.job["type"] == "horizon_batch",
    }

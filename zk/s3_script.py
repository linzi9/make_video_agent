"""阶段 3：调用 ai-copywriter 生成口播稿，代码校验字数并锁定 script.txt（下游只读禁改）。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .util import StageError, llm_complete, run_cmd

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def extract_script_body(md: str) -> tuple[str, str, str]:
    """从 ai-copywriter 固定格式中提取 (正文, 标题, 钩子)。兼容无标签的纯文本输出。"""
    title_m = re.search(r"(?:\*\*)?标题(?:\*\*)?[:：]\s*(.+)", md)
    hook_m = re.search(r"(?:\*\*)?选用钩子(?:\*\*)?[:：]\s*(.+)", md)
    body_m = re.search(r"(?:\*\*)?口播正文(?:\*\*)?[:：]\s*\n+([\s\S]+)$", md)
    title = title_m.group(1).strip().strip("*") if title_m else ""
    hook = hook_m.group(1).strip().strip("*") if hook_m else ""
    if body_m:
        body = body_m.group(1).strip()
    else:
        # 去掉头部字段行，保留段落
        lines = [ln for ln in md.splitlines() if ln.strip() and not re.match(r"^\s*(?:\*\*)?(标题|选用博主|选用钩子|预计时长)", ln)]
        body = "\n".join(lines).strip()
    # 去掉行首序号或引号包裹
    body = body.strip().strip('"').strip("“”")
    return body, title, hook


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    # 按句末标点切，保留标点
    parts = re.split(r"(?<=[。！？!?])", text)
    sents = [s.strip() for s in parts if s and s.strip()]
    merged: list[str] = []
    for s in sents:
        # 极短碎片（如“呢。”）并入上一句，避免配音过碎
        cjk_len = len(CJK_RE.findall(s))
        if merged and cjk_len < 4:
            merged[-1] += s
        else:
            merged.append(s)
    return merged


def polish_length(cfg: dict, body: str) -> str:
    min_t = cfg["copywriter"]["target_min"]
    max_t = cfg["copywriter"]["target_max"]
    prompt = (
        f"下面是一段抖音口播正文。请只做字数调整：压缩/补写到 {min_t}–{max_t} 个汉字之间（按汉字计数）。\n"
        "硬性要求：1) 保留全部关键事实、数字、公司/产品名；2) 保持原文口语化语气和结尾互动句式；"
        "3) 不要加小标题、不要用 Markdown 符号、不要解释，只输出调整后的口播正文纯文本。\n\n"
        f"原文（{len(CJK_RE.findall(body))} 汉字）：\n{body}"
    )
    out = llm_complete(cfg, [{"role": "user", "content": prompt}], max_tokens=1500, timeout=90, temperature=0.2)
    return out.strip()


def _external_copywriter_available(cfg: dict) -> bool:
    mcp_path = (cfg.get("paths") or {}).get("copywriter_mcp") or ""
    mcp_py = (cfg.get("paths") or {}).get("mcp_python") or ""
    mcp_dir = (cfg.get("paths") or {}).get("copywriter_dir") or ""
    return bool(mcp_path and Path(mcp_path).is_file() and mcp_dir and Path(mcp_dir).is_dir() and mcp_py)


def generate_script_builtin(cfg: dict, material: str) -> str:
    """内置默认口播稿生成器：直接调用 OpenAI 兼容 LLM 接口生成文案，不依赖外部 ai-copywriter-agent。

    返回符合 extract_script_body 约定的 Markdown（**标题** / 选用钩子 / **口播正文**）。
    """
    cw = cfg.get("copywriter") or {}
    target_min = int(cw.get("target_min", 240))
    target_max = int(cw.get("target_max", 320))
    sys_prompt = (
        "你是资深科技资讯短视频口播编剧。请根据用户提供的原始材料，写一条适合抖音/横屏资讯号的口播稿。\n"
        "硬性规则：\n"
        f"1. 正文汉字数严格控制在 {target_min}–{target_max} 个汉字之间，口语化、有节奏感、适合直接配音，开头前 15 字内抛出钩子。\n"
        "2. 事实、数字、人名、公司名、产品型号必须与输入材料 100% 一致，严禁编造材料中没有的数据、来源或结论。\n"
        "3. 结尾带一句自然的互动引导（如提问或引导评论区讨论）。\n"
        "4. 严格按以下格式输出，不要输出任何解释、分镜表或镜头提示：\n"
        "**标题**：<10-20字标题>\n"
        "选用钩子：<一句话钩子说明>\n"
        "**口播正文**：\n<纯口播正文，可分 2-4 个自然段，段内不要加小标题>"
    )
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": f"请基于以下材料写口播稿（汉字数 {target_min}–{target_max}）：\n\n{material[:12000]}"},
    ]
    md = llm_complete(cfg, messages, max_tokens=2200, timeout=120, temperature=0.4)
    # 若模型没带标签但给了纯文本，包装成标准格式供后续统一解析
    if not re.search(r"口播正文[:：]", md):
        body, title, hook = extract_script_body(md)
        if not body:
            raise StageError("内置 LLM 文案生成返回为空")
        md = f"**标题**：{title or '今日要点'}\n选用钩子：{hook}\n**口播正文**：\n{body}"
    return md


def _run_external_copywriter(ctx, method: str, mat: str, mat_file: Path) -> tuple[str, str]:
    cfg = ctx.cfg
    if method == "mcp":
        bridge = str(Path(cfg["zk_root"]) / "tools" / "mcp_call.py")
        tmo = int(cfg["copywriter"]["timeout_sec"])
        _, out, _ = run_cmd([
            cfg["paths"]["mcp_python"], bridge,
            "--command", cfg["paths"]["mcp_python"],
            "--args-json", json.dumps([cfg["paths"]["copywriter_mcp"]]),
            "--env-json", json.dumps({"AI_COPYWRITER_PATH": cfg["paths"]["copywriter_dir"]}),
            "--tool", "generate_douyin_script",
            "--arguments-json", json.dumps({"material": mat}, ensure_ascii=False),
            "--timeout", str(tmo),
        ], cwd=cfg["paths"]["copywriter_dir"], timeout=tmo + 90)
        call_res = json.loads(out.strip().splitlines()[-1])
        if call_res.get("isError"):
            raise StageError(f"ai-copywriter MCP 报错：{str(call_res.get('data'))[:300]}")
        data = call_res["data"]
        # 兼容 MCP 客户端 structuredContent 或直接 dict
        if isinstance(data, dict) and "script_markdown" not in data and "result" in data:
            data = data["result"]
        return data["script_markdown"], data.get("file_path", "")

    tmo = int(cfg["copywriter"]["timeout_sec"])
    _, out, _ = run_cmd([
        cfg["paths"]["mcp_python"], cfg["paths"]["copywriter_mcp"],
        "--cli-file", str(mat_file),
    ], cwd=cfg["paths"]["copywriter_dir"], timeout=tmo + 60)
    # stdout 应为纯 JSON，保险起见找第一个 '{' 开始解析
    idx = out.find("{")
    if idx < 0:
        raise StageError(f"ai-copywriter CLI 未返回 JSON：{out[-300:]}")
    data = json.loads(out[idx:])
    if not data.get("ok"):
        raise StageError(f"ai-copywriter CLI 失败：{data}")
    return data["script_markdown"], data.get("file_path", "")


def s3_script(ctx) -> dict:
    d = ctx.stage_dir("03_script")
    req = ctx.job["params"].get("_resolved") or ctx.job["params"]
    mat = (req.get("material") or ctx.job["params"].get("material") or "").strip()
    if not mat:
        # 从 s2 写入的材料文件兜底读取
        mf = (ctx.job["artifacts"].get("s2_topics") or {}).get("material_file")
        if mf and Path(mf).exists():
            mat = Path(mf).read_text(encoding="utf-8").strip()
    if not mat:
        raise StageError("s3_script 输入材料为空")

    mat_file = d / "input_material.txt"
    mat_file.write_text(mat, encoding="utf-8")

    method = ctx.cfg["copywriter"].get("method", "auto")
    saved_path = ""
    used_method = method
    if method == "builtin":
        script_md = generate_script_builtin(ctx.cfg, mat)
    elif method == "auto":
        # 有外部 ai-copywriter-agent 时优先使用（保留原有风格库），否则自动回退内置 LLM 生成
        if _external_copywriter_available(ctx.cfg):
            try:
                script_md, saved_path = _run_external_copywriter(ctx, "cli", mat, mat_file)
                used_method = "cli(auto)"
            except Exception as e:
                print(f"[s3_script] 外部 ai-copywriter 调用失败，自动回退内置生成器：{str(e)[:200]}", flush=True)
                script_md = generate_script_builtin(ctx.cfg, mat)
                used_method = "builtin(fallback)"
        else:
            script_md = generate_script_builtin(ctx.cfg, mat)
            used_method = "builtin(auto)"
    elif method in ("cli", "mcp"):
        script_md, saved_path = _run_external_copywriter(ctx, method, mat, mat_file)
    else:
        raise StageError(f"不支持的 copywriter.method：{method}（可选 builtin / auto / mcp / cli）")

    body, title, hook = extract_script_body(script_md)
    if not body:
        raise StageError("未能从 ai-copywriter 输出中提取到口播正文")

    min_cjk = int(ctx.cfg["copywriter"]["min_cjk"])
    max_cjk = int(ctx.cfg["copywriter"]["max_cjk"])
    cjk_count = len(CJK_RE.findall(body))
    polished = False
    if cjk_count < min_cjk or cjk_count > max_cjk:
        print(f"[s3_script] 字数 {cjk_count} 超出 [{min_cjk},{max_cjk}]，做一次保事实字数调整", flush=True)
        new_body = polish_length(ctx.cfg, body)
        new_cjk = len(CJK_RE.findall(new_body))
        # 调整后不能把关键内容改丢或弄得更离谱，合理才替换
        if 140 <= new_cjk <= max_cjk + 30 and abs(new_cjk - (min_cjk + max_cjk) // 2) < abs(cjk_count - (min_cjk + max_cjk) // 2):
            body = new_body
            cjk_count = new_cjk
            polished = True

    sents = split_sentences(body)
    script_txt = "\n".join(sents) + "\n"
    sha = hashlib.sha256(script_txt.encode("utf-8")).hexdigest()
    (d / "script.txt").write_text(script_txt, encoding="utf-8")
    (d / "script.md").write_text(script_md + "\n", encoding="utf-8")
    lock = {
        "sha256": sha,
        "sentences": len(sents),
        "cjk_chars": cjk_count,
        "title": title or ctx.job["params"].get("topic") or sents[0][:20],
        "hook": hook,
        "polished_for_length": polished,
        "locked_at": ctx.now(),
        "method": used_method,
        "ai_copywriter_saved_file": saved_path,
    }
    (d / "script.lock.json").write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[s3_script] 锁定口播稿：{cjk_count} 汉字 / {len(sents)} 句，sha256={sha[:12]}", flush=True)
    return {
        "script_txt": str(d / "script.txt"),
        "script_md": str(d / "script.md"),
        "lock_json": str(d / "script.lock.json"),
        "sha256": sha,
        "cjk_chars": cjk_count,
        "title": lock["title"],
        "hook": lock["hook"],
    }

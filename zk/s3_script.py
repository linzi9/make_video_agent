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
    out = llm_complete(cfg, [{"role": "user", "content": prompt}], max_tokens=1000, timeout=90, temperature=0.2)
    return out.strip()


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

    method = ctx.cfg["copywriter"].get("method", "cli")
    if method == "mcp":
        bridge = str(Path(ctx.cfg["zk_root"]) / "tools" / "mcp_call.py")
        tmo = int(ctx.cfg["copywriter"]["timeout_sec"])
        _, out, _ = run_cmd([
            ctx.cfg["paths"]["mcp_python"], bridge,
            "--command", ctx.cfg["paths"]["mcp_python"],
            "--args-json", json.dumps([ctx.cfg["paths"]["copywriter_mcp"]]),
            "--env-json", json.dumps({"AI_COPYWRITER_PATH": ctx.cfg["paths"]["copywriter_dir"]}),
            "--tool", "generate_douyin_script",
            "--arguments-json", json.dumps({"material": mat}, ensure_ascii=False),
            "--timeout", str(tmo),
        ], cwd=ctx.cfg["paths"]["copywriter_dir"], timeout=tmo + 90)
        call_res = json.loads(out.strip().splitlines()[-1])
        if call_res.get("isError"):
            raise StageError(f"ai-copywriter MCP 报错：{str(call_res.get('data'))[:300]}")
        data = call_res["data"]
        # 兼容 MCP 客户端 structuredContent 或直接 dict
        if isinstance(data, dict) and "script_markdown" not in data and "result" in data:
            data = data["result"]
        script_md = data["script_markdown"]
        saved_path = data.get("file_path", "")
    else:
        tmo = int(ctx.cfg["copywriter"]["timeout_sec"])
        _, out, _ = run_cmd([
            ctx.cfg["paths"]["mcp_python"], ctx.cfg["paths"]["copywriter_mcp"],
            "--cli-file", str(mat_file),
        ], cwd=ctx.cfg["paths"]["copywriter_dir"], timeout=tmo + 60)
        # stdout 应为纯 JSON，保险起见找第一个 '{' 开始解析
        idx = out.find("{")
        if idx < 0:
            raise StageError(f"ai-copywriter CLI 未返回 JSON：{out[-300:]}")
        data = json.loads(out[idx:])
        if not data.get("ok"):
            raise StageError(f"ai-copywriter CLI 失败：{data}")
        script_md = data["script_markdown"]
        saved_path = data.get("file_path", "")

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

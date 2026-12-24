"""纯文本与色板工具函数：卡片语义要点提炼、断句保护、色板提取与数字中文互转（无外部服务依赖）。"""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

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

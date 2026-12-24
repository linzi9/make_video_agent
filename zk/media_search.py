"""A 线真实配图检索与下载（仅免费/国内可直连来源，不含 Clypmint / Serper）。

三层回退链（可在 config.json -> media 配置）：
1. news   ：Horizon 选题原文页提取 og:image / twitter:image / 正文配图（若为 HackerNews 讨论页会自动跳原站）。
2. baidu  ：百度图片 acjson 接口（免 Key，国内直连）；bing：必应国内版图片页解析 murl/turl（免 Key，国内直连）。
3. pexels ：Pexels 官方 API（可选，需在 media.pexels_api_key 填免费 Key，Key 为空则自动跳过）。

所有图片下载后用 PIL 校验真实图片、尺寸与长宽比，统一转 RGB JPEG，并记录来源页、图片直链和授权说明。
"""
from __future__ import annotations

import html
import io
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image, ImageOps

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_OPENER = urllib.request.build_opener()


class MediaError(Exception):
    pass


def _is_domestic(host: str) -> bool:
    h = (host or "").lower()
    return any(k in h for k in ("baidu.", "bdimg.", "bdstatic.", "bing.com", "bing.net", "cn.bing", "ufileos.com", "bigmodel.cn"))


def http_get(url: str, timeout: float = 10.0, referer: str = "", extra_headers: dict | None = None,
             max_bytes: int = 15_000_000, force_direct: bool | None = None) -> tuple[bytes, str, str]:
    host = urllib.parse.urlparse(url).netloc
    if force_direct is None:
        force_direct = _is_domestic(host)
    headers = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/json,image/avif,image/webp,image/*,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    opener = _DIRECT_OPENER if force_direct else _DEFAULT_OPENER
    try:
        with opener.open(req, timeout=timeout) as resp:  # type: ignore[union-attr]
            ctype = (resp.headers.get("Content-Type") or "").lower()
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise MediaError(f"文件超过大小限制（>{max_bytes} bytes）：{url[:100]}")
            return data, resp.geturl(), ctype
    except MediaError:
        raise
    except Exception as e:
        raise MediaError(f"请求失败 {url[:90]}：{e}") from e


# ---------------------------------------------------------------------------
# 1) 新闻原图抓取
# ---------------------------------------------------------------------------

class _ImgHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.og_images: list[str] = []
        self.main_images: list[str] = []
        self.other_images: list[str] = []
        self.main_depth = 0
        self.ignore_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("nav", "header", "footer", "aside"):
            self.ignore_depth += 1
        if tag in ("article", "main"):
            self.main_depth += 1
        if tag == "meta":
            key = (d.get("property") or d.get("name") or "").lower()
            if key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"):
                c = d.get("content", "").strip()
                if c:
                    self.og_images.append(c)
        elif tag == "img" and self.ignore_depth == 0:
            src = (d.get("data-src") or d.get("data-original") or d.get("data-actualsrc") or d.get("src") or "").strip()
            if not src and d.get("srcset"):
                src = d["srcset"].split(",")[0].strip().split(" ")[0]
            if src:
                if self.main_depth > 0:
                    self.main_images.append(src)
                else:
                    self.other_images.append(src)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("article", "main") and self.main_depth > 0:
            self.main_depth -= 1
        if tag in ("nav", "header", "footer", "aside") and self.ignore_depth > 0:
            self.ignore_depth -= 1


_BAD_IMG_HINTS = (
    ".svg", ".gif", "data:image", "avatar", "identicon", "gravatar", "emoji", "smiley",
    "/icon", "-icon", "favicon", "sprite", "loading", "placeholder", "blank.gif", "pixel",
    "badge", "shields.io", "buttons", "logo-white", "logo_small", "apple-touch-icon",
)


def _ok_img_url(u: str) -> bool:
    ul = u.lower()
    if not u.startswith(("http://", "https://")):
        return False
    if any(h in ul for h in _BAD_IMG_HINTS):
        return False
    if "avatars.githubusercontent.com" in ul:
        return False
    return True


def _extract_external_from_hn(hn_html: str) -> list[str]:
    out = []
    for m in re.finditer(r'<span class="titleline[^"]*"[^>]*>\s*<a[^>]+href="([^"]+)"', hn_html, flags=re.I):
        u = html.unescape(m.group(1))
        if u.startswith(("http://", "https://")) and "news.ycombinator.com" not in u:
            out.append(u)
    if not out:
        for m in re.finditer(r'<td class="title">.*?<a[^>]+href="(https?://[^"]+)"', hn_html, flags=re.I | re.S):
            u = html.unescape(m.group(1))
            if "news.ycombinator.com" not in u:
                out.append(u)
    return out


def _fetch_page_images(page_url: str, timeout: float = 10.0) -> list[dict]:
    raw, final_url, ctype = http_get(page_url, timeout=timeout)
    if "html" not in ctype and "<html" not in raw[:500].decode("utf-8", errors="ignore").lower():
        # 本身就是图片直链（如 Horizon ref_urls 里直接是图片）
        if "image" in ctype:
            return [{
                "image_url": final_url, "alt_urls": [], "source_page": page_url,
                "provider": "news", "credit_label": "原文配图",
                "license": "原文直接图片地址，版权归原作者所有（资讯引用）",
            }]
        return []
    text = raw.decode("utf-8", errors="replace")
    p = _ImgHTMLParser()
    try:
        p.feed(text)
    except Exception:
        pass
    ordered: list[str] = []
    seen = set()
    for u in p.og_images + p.main_images + p.other_images[:10]:
        full = urllib.parse.urljoin(final_url, html.unescape(u))
        if full not in seen and _ok_img_url(full):
            seen.add(full)
            ordered.append(full)
    domain = urllib.parse.urlparse(final_url).netloc.replace("www.", "")
    results = []
    for idx, u in enumerate(ordered[:12]):
        results.append({
            "image_url": u,
            "alt_urls": [],
            "source_page": final_url,
            "provider": "news",
            "credit_label": f"{domain[:20]}",
            "license": (
                f"新闻/官方页面原图（{domain}），版权归原作者所有；用于资讯评论引用请保留来源标注，商用投流前需自行确认授权"
                if idx == 0 else
                f"原文正文配图（{domain}），版权归原作者所有（资讯引用）"
            ),
        })
    return results


def fetch_news_images(src_item: dict, timeout: float = 10.0) -> list[dict]:
    """从 Horizon 选题的原文链接与 ref_urls 抓 og:image 和正文图；HN 讨论页自动追原站。"""
    url = (src_item or {}).get("url") or ""
    refs = list((src_item or {}).get("ref_urls") or [])
    page_urls = []
    for u in ([url] + refs):
        if u and u.startswith(("http://", "https://")) and u not in page_urls:
            page_urls.append(u)
    page_urls = page_urls[:3]

    pages_to_try: list[str] = []
    for u in page_urls:
        if "news.ycombinator.com/item" in u:
            try:
                raw, _, _ = http_get(u, timeout=timeout)
                ext = _extract_external_from_hn(raw.decode("utf-8", errors="replace"))
                for e in ext:
                    if e not in pages_to_try and e not in refs:
                        pages_to_try.append(e)
            except Exception:
                pass
            # HN 讨论页本身也兜底放最后
            pages_to_try.append(u)
        else:
            pages_to_try.append(u)

    collected: list[dict] = []
    tried = set()
    for pu in pages_to_try[:4]:
        if pu in tried:
            continue
        tried.add(pu)
        try:
            imgs = _fetch_page_images(pu, timeout=timeout)
        except Exception:
            imgs = []
        # 跳过重复图片 URL
        have = {c["image_url"] for c in collected}
        for im in imgs:
            if im["image_url"] not in have:
                collected.append(im)
                have.add(im["image_url"])
        # 头图 + 足够正文图已够本任务使用即可提前结束
        if len(collected) >= 4:
            break
    return collected


# ---------------------------------------------------------------------------
# 2) 百度图片 + 必应国内版（免 Key）
# ---------------------------------------------------------------------------

def search_baidu_images(query: str, limit: int = 10, timeout: float = 9.0) -> list[dict]:
    params = {
        "tn": "resultjson_com", "logid": "", "ipn": "rj", "ct": "201326592", "is": "",
        "fp": "result", "fr": "", "word": query, "queryWord": query, "cl": "2", "lm": "-1",
        "ie": "utf-8", "oe": "utf-8", "adpicid": "", "st": "-1", "z": "", "ic": "0",
        "hd": "", "latest": "", "copyright": "", "s": "", "se": "", "tab": "", "width": "",
        "height": "", "face": "0", "istype": "2", "qc": "", "nc": "1", "expermode": "",
        "nojc": "", "isAsync": "", "pn": "0", "rn": "30", "gsm": "1e",
    }
    u = "https://image.baidu.com/search/acjson?" + urllib.parse.urlencode(params)
    raw, _, _ = http_get(u, timeout=timeout, referer="https://image.baidu.com/", force_direct=True)
    txt = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(txt)
    except Exception:
        txt2 = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
        data = json.loads(txt2)
    out = []
    seen = set()
    for it in data.get("data") or []:
        if not isinstance(it, dict):
            continue
        w, h = int(it.get("width") or 0), int(it.get("height") or 0)
        if w and h and (w < 600 or h < 380 or w / h > 4.5 or h / w > 2.5):
            continue
        # 优先百度自家 CDN 的 hoverURL/middleURL（无防盗链且分辨率够卡片框），失败回退 thumbURL / 原图
        urls = [u for u in (it.get("hoverURL"), it.get("middleURL"), it.get("thumbURL"), it.get("objUrl")) if u]
        if not urls:
            continue
        main_u = urls[0]
        if main_u in seen:
            continue
        seen.add(main_u)
        host = str(it.get("fromURLHost") or urllib.parse.urlparse(str(it.get("objUrl") or "")).netloc or "baidu.com")
        host_short = host.replace("www.", "")[:20]
        out.append({
            "image_url": main_u,
            "alt_urls": [u for u in urls[1:] if u != main_u],
            "source_page": str(it.get("objUrl") or f"https://{host}"),
            "provider": "baidu",
            "credit_label": f"百度图片·{host_short[:10]}",
            "license": f"百度图片检索公开网络图片（来源站点 {host}），版权归原作者所有，商用投流前需自行确认授权",
        })
        if len(out) >= limit:
            break
    return out


def search_bing_images(query: str, limit: int = 10, timeout: float = 10.0) -> list[dict]:
    u = "https://cn.bing.com/images/async?" + urllib.parse.urlencode({
        "q": query, "first": "0", "count": "35", "relp": "35",
        "scenario": "ImageBasicHover", "datsrc": "N_I", "layout": "ColumnBased", "mmasync": "1",
    })
    raw, _, _ = http_get(u, timeout=timeout, referer="https://cn.bing.com/images/", force_direct=True)
    txt = raw.decode("utf-8", errors="replace")
    out = []
    seen = set()
    for m in re.finditer(r'\bm="([^"]+)"', txt):
        s = html.unescape(m.group(1))
        try:
            d = json.loads(s)
        except Exception:
            continue
        murl = str(d.get("murl") or "")
        turl = str(d.get("turl") or "")
        purl = str(d.get("purl") or "")
        if not murl or murl in seen or not _ok_img_url(murl):
            continue
        seen.add(murl)
        phost = urllib.parse.urlparse(purl or murl).netloc.replace("www.", "")[:20]
        out.append({
            "image_url": murl,
            "alt_urls": [turl] if turl else [],
            "source_page": purl or murl,
            "provider": "bing",
            "credit_label": f"{phost[:14]}",
            "license": f"必应国内版检索公开网络图片（来源站点 {phost}），版权归原作者所有，商用投流前需自行确认授权",
        })
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 3) Pexels（可选免费 Key）
# ---------------------------------------------------------------------------

def search_pexels_images(query: str, api_key: str, limit: int = 6, timeout: float = 10.0) -> list[dict]:
    if not api_key:
        return []
    q = re.sub(r"[^\x00-\x7F]+", " ", query).strip()
    q = " ".join(q.split()[:5]) or "technology office"
    u = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode({
        "query": q, "per_page": "10", "orientation": "landscape",
    })
    raw, _, _ = http_get(u, timeout=timeout, extra_headers={"Authorization": api_key}, force_direct=False)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    out = []
    for ph in (data.get("photos") or [])[:limit]:
        src = ph.get("src") or {}
        iu = src.get("large2x") or src.get("large") or src.get("original")
        if not iu:
            continue
        who = ph.get("photographer") or "Pexels 创作者"
        purl = ph.get("url") or "https://www.pexels.com"
        out.append({
            "image_url": iu,
            "alt_urls": [src.get("medium")] if src.get("medium") else [],
            "source_page": purl,
            "provider": "pexels",
            "credit_label": f"Pexels·{str(who)[:10]}",
            "license": f"Pexels License（免费可商用、无需强制署名）；Photo by {who} on Pexels（{purl}）",
        })
    return out


# ---------------------------------------------------------------------------
# 关键词提取、下载校验、按页分配
# ---------------------------------------------------------------------------

_STOP_EN = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "are", "was", "were",
    "will", "can", "not", "but", "out", "new", "it", "is", "to", "in", "of", "on", "a", "an",
    "about", "its", "his", "her", "their", "they", "them", "have", "has", "be", "by", "as", "at",
}


def slide_query(spec: dict, topic_title: str) -> str:
    text = f"{spec.get('heading', '')} {spec.get('narration', '')}"
    words = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9.+_-]{1,20}(?:\s+[A-Za-z0-9.][A-Za-z0-9.+_-]*)?", text):
        wl = w.strip().lower()
        if wl in _STOP_EN or all(p in _STOP_EN for p in wl.split()):
            continue
        # 优先保留含大写字母的专有名词（如 Claude、Docker、Apple）和数字型号（如 5.6）
        if w[:1].isupper() or any(c.isdigit() for c in w) or len(w) > 7:
            if w.strip() not in words:
                words.append(w.strip())
        if len(words) >= 2:
            break
    head_clean = re.sub(r"[A-Za-z0-9.+_\-\s]+", " ", str(spec.get("heading") or "")).strip()
    q_parts = words + [head_clean[:8]] if words else [topic_title[:20]]
    q = " ".join(p for p in q_parts if p).strip()
    return q[:42] if q else topic_title[:24]


def _dedupe_key(img: Image.Image) -> list[int]:
    g = img.convert("L").resize((32, 32))
    return list(g.tobytes())


def _is_visual_dup(key: list[int], existing_keys: list[list[int]]) -> bool:
    for k in existing_keys:
        diff = sum(abs(a - b) for a, b in zip(key, k)) / len(key)
        if diff < 5.0:
            return True
    return False


def _download_one(cand: dict, dest: Path, min_w: int, min_h: int, timeout: float) -> dict | None:
    urls = [cand["image_url"]] + list(cand.get("alt_urls") or [])
    for u in urls[:3]:
        try:
            ref = cand.get("source_page") or ""
            if cand["provider"] == "bing":
                ref = ref if ref.startswith("http") else "https://cn.bing.com/"
            raw, final_u, ctype = http_get(u, timeout=timeout, referer=ref, max_bytes=15_000_000)
            if "text/html" in ctype or raw[:20].lstrip().lower().startswith(b"<"):
                continue
            im = Image.open(io.BytesIO(raw))
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            if w < min_w or h < min_h:
                continue
            if w / h > 4.5 or h / w > 2.6:
                continue
            # 超大图等比压到最长边 1800，控制本地体积和渲染内存
            if max(w, h) > 1800:
                im.thumbnail((1800, 1800), Image.LANCZOS)
            im.save(dest, format="JPEG", quality=90)
            key = _dedupe_key(im)
            out = dict(cand)
            out.pop("alt_urls", None)
            out.update({"image_path": str(dest.resolve()), "width": im.size[0], "height": im.size[1], "dedupe_key": key})
            return out
        except Exception:
            continue
    return None


def fetch_slide_media(ctx, slides: list[dict], work_dir: Path) -> tuple[list[dict | None], dict, list[dict]]:
    """为各页幻灯片准备配图，返回 (每页素材或 None 列表, 统计信息, 追加到清单的条目)。"""
    mcfg = ctx.cfg.get("media") or {}
    if not mcfg.get("enabled", True):
        return [None] * len(slides), {"enabled": False}, []

    timeout = float(mcfg.get("timeout_sec", 10))
    dl_timeout = float(mcfg.get("download_timeout_sec", 8))
    min_w = int(mcfg.get("min_width", 560))
    min_h = int(mcfg.get("min_height", 380))
    max_dl = int(mcfg.get("max_downloads", 26))
    workers = int(mcfg.get("max_workers", 6))
    pexels_key = str(mcfg.get("pexels_api_key") or "").strip()

    src_item = ctx.job["params"].get("source_item") or {}
    topic_title = ctx.job["params"].get("topic") or src_item.get("title") or (ctx.job["artifacts"].get("s3_script") or {}).get("title") or ""
    img_dir = work_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    stats = {"news_candidates": 0, "baidu_candidates": 0, "bing_candidates": 0, "pexels_candidates": 0}

    # 1) 并发收集新闻原图与各页关键词候选（新闻全局只抓一次）
    news_cands: list[dict] = []
    try:
        news_cands = fetch_news_images(src_item, timeout=timeout)
    except Exception:
        news_cands = []
    stats["news_candidates"] = len(news_cands)

    topic_q = re.sub(r"[：:，,。！!（(].*$", "", topic_title).strip()[:28] or topic_title[:28]
    per_slide_queries = [slide_query(s, topic_title) for s in slides]

    baidu_by_idx: dict[int, list[dict]] = {i: [] for i in range(len(slides))}
    bing_by_idx: dict[int, list[dict]] = {i: [] for i in range(len(slides))}
    pexels_by_idx: dict[int, list[dict]] = {i: [] for i in range(len(slides))}

    # 选题级通用搜索池（第 0 号代表通用池，页 1..N 用各自关键词）
    queries_to_run: list[tuple[int, str]] = [(-1, topic_q)] + list(enumerate(per_slide_queries))

    def _search_task(pair):
        idx, q = pair
        b_res, g_res, p_res = [], [], []
        try:
            b_res = search_baidu_images(q, limit=8, timeout=timeout)
        except Exception:
            pass
        try:
            g_res = search_bing_images(q, limit=8, timeout=timeout)
        except Exception:
            pass
        if pexels_key:
            try:
                p_res = search_pexels_images(q, pexels_key, limit=5, timeout=timeout)
            except Exception:
                pass
        return idx, b_res, g_res, p_res

    with ThreadPoolExecutor(max_workers=min(8, max(2, workers))) as ex:
        for idx, b_res, g_res, p_res in ex.map(_search_task, queries_to_run):
            if idx == -1:
                baidu_by_idx[0] = b_res
                bing_by_idx[0] = g_res
                pexels_by_idx[0] = p_res
                stats["baidu_candidates"] += len(b_res)
                stats["bing_candidates"] += len(g_res)
                stats["pexels_candidates"] += len(p_res)
            else:
                baidu_by_idx[idx] = b_res
                bing_by_idx[idx] = g_res
                pexels_by_idx[idx] = p_res

    # 若各页候选总量偏少，把通用池补进各页后面
    general_b = baidu_by_idx[0]
    general_g = bing_by_idx[0]
    general_p = pexels_by_idx[0]

    # 组装每页的候选优先级（互不相同的候选进入全局待下载队列）
    global_queue: list[dict] = []
    queued_urls: set[str] = set()
    pref_by_slide: list[list[str]] = []

    def _add_to_queue(c: dict) -> None:
        if c["image_url"] not in queued_urls and len(global_queue) < 64:
            queued_urls.add(c["image_url"])
            global_queue.append(c)

    # 新闻图先进入下载队列（封面优先用 og:image）
    for c in news_cands[:6]:
        _add_to_queue(c)

    for i, _ in enumerate(slides):
        plist: list[dict] = []
        # 封面页更偏新闻/主题全景；内页优先页内关键词图，再补新闻图和通用池
        if i == 0:
            plist = news_cands[:4] + general_b[:4] + general_g[:4] + general_p[:3] + baidu_by_idx[i][:4] + bing_by_idx[i][:4]
        else:
            plist = baidu_by_idx[i][:5] + bing_by_idx[i][:4] + pexels_by_idx[i][:3] + news_cands[1:5] + general_p[:2] + general_b[4:7] + general_g[4:7]
        urls_i = []
        for c in plist:
            if c["image_url"] not in urls_i:
                urls_i.append(c["image_url"])
                _add_to_queue(c)
            if len(urls_i) >= 8:
                break
        pref_by_slide.append(urls_i)

    # 并发下载并去重（超出配额则停）
    downloaded: dict[str, dict] = {}
    used_hashes: list[list[int]] = []
    lock_urls: set[str] = set()

    def _dl_one(item):
        pos, cand = item
        dest = img_dir / f"media_{pos:03d}.jpg"
        return cand["image_url"], _download_one(cand, dest, min_w, min_h, dl_timeout)

    # 分批下载直到拿到足够多不重复的有效图（或候选耗尽）
    batch_size = max(workers, 8)
    for start in range(0, min(len(global_queue), max_dl + 16), batch_size):
        if len(downloaded) >= max_dl:
            break
        batch = [(start + j, c) for j, c in enumerate(global_queue[start:start + batch_size])]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for u, info in ex.map(_dl_one, batch):
                if info is None:
                    continue
                key = info.pop("dedupe_key")
                if _is_visual_dup(key, used_hashes):
                    try:
                        Path(info["image_path"]).unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
                used_hashes.append(key)
                downloaded[u] = info

    # 分配：优先不重复且按优先级靠前的候选；实在不够的页留 None（走纯文字卡片版式）
    assigned: list[dict | None] = [None] * len(slides)
    used_once: set[str] = set()

    # 先满足封面新闻头图
    for u in pref_by_slide[0] if pref_by_slide else []:
        if u in downloaded:
            assigned[0] = downloaded[u]
            used_once.add(u)
            break

    for i in range(1, len(slides)):
        for u in pref_by_slide[i]:
            if u in downloaded and u not in used_once:
                assigned[i] = downloaded[u]
                used_once.add(u)
                break
    # 第二轮：仍有缺图页时，从已下载但未使用的图里补（宁可重复已核验的相关图也不放错图）
    for i in range(len(slides)):
        if assigned[i] is not None:
            continue
        for u in pref_by_slide[i]:
            if u in downloaded:
                assigned[i] = downloaded[u]
                used_once.add(u)
                break

    slides_with_photo = sum(1 for x in assigned if x is not None)
    stats.update({
        "downloaded_unique_images": len(downloaded),
        "slides_with_photo": slides_with_photo,
        "slides_without_photo": len(slides) - slides_with_photo,
        "providers_configured": {
            "news": True,
            "baidu": True,
            "bing": True,
            "pexels": bool(pexels_key),
        },
    })

    extra_items = []
    for i, a in enumerate(assigned, 1):
        if a:
            extra_items.append({
                "asset": f"第 {i} 页配图（{a['provider']} 检索）",
                "source": f"来源页：{a['source_page']} ｜ 图片直链：{a['image_url']}",
                "license": f"{a['credit_label']} —— {a['license']}",
            })
        else:
            extra_items.append({
                "asset": f"第 {i} 页配图",
                "source": "纯文字卡片（该页未找到合格尺寸图片，自动回退原创卡片）",
                "license": "程序原创绘制，无外部图片版权",
            })
    return assigned, stats, extra_items


def post_json_direct(url: str, payload: dict, headers: dict, timeout: float = 90.0) -> dict:
    """POST JSON（默认直连不走代理，适合国内智谱接口）。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": UA, **headers},
        method="POST",
    )
    opener = _DIRECT_OPENER
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise MediaError(f"生图接口 HTTP {e.code}：{detail}") from e
    except Exception as e:
        raise MediaError(f"生图接口请求失败：{e}") from e


def fetch_real_for_requests(ctx, reqs: list[dict], work_dir: Path, news_cands: list[dict]) -> dict[int, dict]:
    """只为指定的真实图片需求页（LLM 给的精准 real_query）搜图并下载去重，返回 {slide_pos: info}。"""
    if not reqs:
        return {}
    mcfg = ctx.cfg.get("media") or {}
    timeout = float(mcfg.get("timeout_sec", 10))
    dl_timeout = float(mcfg.get("download_timeout_sec", 8))
    min_w = int(mcfg.get("min_width", 560))
    min_h = int(mcfg.get("min_height", 380))
    workers = int(mcfg.get("max_workers", 6))
    pexels_key = str(mcfg.get("pexels_api_key") or "").strip()
    img_dir = work_dir / "real_images"
    img_dir.mkdir(parents=True, exist_ok=True)

    src_item = ctx.job["params"].get("source_item") or {}
    topic_title = ctx.job["params"].get("topic") or src_item.get("title") or ""
    topic_q = re.sub(r"[：:，,。！!（(].*$", "", topic_title).strip()[:24] or topic_title[:24]

    def _run_q(q: str):
        b, g, p = [], [], []
        try:
            b = search_baidu_images(q, limit=10, timeout=timeout)
        except Exception:
            pass
        try:
            g = search_bing_images(q, limit=10, timeout=timeout)
        except Exception:
            pass
        if pexels_key:
            try:
                p = search_pexels_images(q, pexels_key, limit=5, timeout=timeout)
            except Exception:
                pass
        return b, g, p

    queries = [r["query"] for r in reqs] + [topic_q]
    with ThreadPoolExecutor(max_workers=min(8, max(2, workers))) as ex:
        results = list(ex.map(_run_q, queries))
    gen_b, gen_g, gen_p = results[-1]

    global_queue: list[dict] = []
    queued_urls: set[str] = set()
    prefs: dict[int, list[str]] = {}

    def _push(c: dict) -> None:
        if c["image_url"] not in queued_urls and len(global_queue) < 72:
            queued_urls.add(c["image_url"])
            global_queue.append(c)

    for c in news_cands[:8]:
        _push(c)

    for i, r in enumerate(reqs):
        b, g, p = results[i]
        if r.get("prefer_news"):
            plist = news_cands[:6] + b[:6] + g[:6] + p[:3] + news_cands[6:10]
        else:
            plist = b[:8] + g[:8] + p[:4] + gen_b[:4] + gen_g[:4]
        ulist = []
        for c in plist:
            if c["image_url"] not in ulist:
                ulist.append(c["image_url"])
                _push(c)
            if len(ulist) >= 10:
                break
        prefs[r["index"]] = ulist

    downloaded: dict[str, dict] = {}
    used_hashes: list[list[int]] = []
    max_dl = min(32, max(16, len(reqs) * 3))

    def _dl_one(item):
        pos, cand = item
        return cand["image_url"], _download_one(cand, img_dir / f"r_{pos:03d}.jpg", min_w, min_h, dl_timeout)

    for start in range(0, min(len(global_queue), max_dl + 18), 8):
        if len(downloaded) >= max_dl:
            break
        batch = [(start + j, c) for j, c in enumerate(global_queue[start:start + 8])]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for u, info in ex.map(_dl_one, batch):
                if info is None:
                    continue
                key = info.pop("dedupe_key")
                if _is_visual_dup(key, used_hashes):
                    try:
                        Path(info["image_path"]).unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
                used_hashes.append(key)
                downloaded[u] = info

    assigned: dict[int, dict] = {}
    used_once: set[str] = set()
    for r in reqs:
        for u in prefs[r["index"]]:
            if u in downloaded and u not in used_once:
                assigned[r["index"]] = downloaded[u]
                used_once.add(u)
                break
    # 补漏：还没分到图的允许复用已下载且在该页候选列表里的图
    for r in reqs:
        if r["index"] in assigned:
            continue
        for u in prefs[r["index"]]:
            if u in downloaded:
                assigned[r["index"]] = downloaded[u]
                break
    return assigned

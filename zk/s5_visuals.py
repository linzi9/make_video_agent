"""阶段 5：B 线画面生产（仅保留 ReelMimic + HyperFrames 外包；A 线模板卡片已删除）。"""
from __future__ import annotations

import json
from pathlib import Path

from .reelmimic_client import _ensure_reelmimic_server, run_reelmimic_outsource  # noqa: F401
from .util import StageError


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
            "source": "zongkong 内置 ReelMimic 极速副本（fast 模式：1 轮镜头审查、0 轮终审）+ HyperFrames 编程式渲染",
            "license": "全部版式、图形、动效与图表由智能体按本条文案程序化原创绘制",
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
    line = (ctx.job["params"].get("visual_line") or ctx.cfg["visuals"].get("line") or "B").upper()
    if line != "B":
        raise StageError(f"A 线已删除，s5_visuals 不支持 visual_line={line}，仅支持 B（ReelMimic）")
    d = ctx.stage_dir("05_visuals")
    out = run_reelmimic_outsource(ctx, d)
    out["asset_manifest"] = str(_write_b_manifest(ctx, d, out.get("media_manifest") or []))
    out["mode"] = "B"
    return out

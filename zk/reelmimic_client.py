"""ReelMimic B 线外包客户端：HTTP 调用 /api/projects、自动核准与素材豁免、跨平台拉起本地 ReelMimic 服务。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

from .util import StageError, http_json, post_multipart

def _kill_stale_rm_server(port: int) -> None:
    """杀掉占用本机 ReelMimic 端口的旧 server/index.ts 进程（防止复用到未加载新服务端钩子的旧进程）。"""
    if os.name != "nt":
        return
    ps = (
        f"$c = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue; "
        "foreach ($x in $c) { $p = Get-CimInstance Win32_Process -Filter \"ProcessId=$($x.OwningProcess)\"; "
        "if ($p -and $p.CommandLine -match 'server[\\\\/]index\\.ts') { taskkill /PID $p.ProcessId /T /F | Out-Null } }"
    )
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], timeout=30,
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(2)
    except Exception:
        pass


def _ensure_reelmimic_server(cfg: dict, base: str) -> None:
    """检查 ReelMimic 服务健康；未运行（或复用中的旧进程无五工具协同能力）时自动拉起/重启。"""
    import subprocess as _sp
    vcfg = cfg["visuals"]
    mt_on = bool(vcfg.get("reelmimic_multitool", True))
    port = int(vcfg.get("reelmimic_port") or base.rstrip("/").rsplit(":", 1)[-1])
    alive, mt_ok = False, False
    try:
        http_json("GET", f"{base}/api/health", timeout=5)
        alive = True
    except Exception:
        alive = False
    if alive and mt_on:
        try:
            cap = http_json("GET", f"{base}/api/collab/capabilities", timeout=5) or {}
            mt_ok = cap.get("collab_multitool") == 1
        except Exception:
            mt_ok = False
    if alive and (not mt_on or mt_ok):
        return
    if alive and mt_on and not mt_ok:
        print("[s5_visuals][B] 检测到 4319 端口运行的是旧版 ReelMimic 进程（缺少五工具协同能力），正在重启加载新流程...", flush=True)
        _kill_stale_rm_server(port)
    if not vcfg.get("reelmimic_auto_start", True):
        raise StageError(f"ReelMimic 服务未运行（{base}），且未开启 reelmimic_auto_start")
    rm_root = Path(vcfg["reelmimic_root"])
    log_dir = Path(cfg.get("zk_root") or rm_root.parent) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    paths = cfg.get("paths") or {}
    extra_env = dict(os.environ)
    extra_env["PORT"] = str(port)
    extra_env["ZONGKONG_ROOT"] = str(cfg.get("zk_root") or rm_root.parent)
    extra_env["MCP_PYTHON"] = sys.executable
    extra_env["PYTHON"] = sys.executable
    extra_env["REELMIMIC_MULTITOOL"] = "1" if mt_on else "0"
    ff_dir = str(Path(paths.get("ffmpeg") or "ffmpeg").parent)
    extra_env["FFMPEG_DIR"] = ff_dir
    extra_env["PATH"] = ff_dir + os.pathsep + extra_env.get("PATH", "")
    extra_env["ZONGKONG_ROOT"] = str(Path(cfg.get("zk_root") or rm_root.parent).resolve())
    extra_env["REELMIMIC_EFFORT"] = extra_env.get("REELMIMIC_EFFORT") or "low"
    extra_env["PRODUCER_EXPERIMENTAL_FAST_CAPTURE"] = "false"
    if paths.get("mcp_python"):
        extra_env["MCP_PYTHON"] = str(paths["mcp_python"])
    if paths.get("node_exe") and Path(str(paths["node_exe"])).parent.is_dir():
        extra_env["PATH"] = str(Path(str(paths["node_exe"])).parent) + os.pathsep + extra_env.get("PATH", "")

    out_f = open(log_dir / "reelmimic_4319.out.log", "ab")
    err_f = open(log_dir / "reelmimic_4319.err.log", "ab")
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        bat = rm_root / "start-zk-fast.bat"
        if not bat.exists():
            raise StageError(f"启动脚本不存在：{bat}")
        _sp.Popen(["cmd.exe", "/c", str(bat)], cwd=str(rm_root), env=extra_env,
                  stdout=out_f, stderr=err_f, creationflags=creationflags, close_fds=True)
    else:
        app_dir = rm_root / "app"
        if not app_dir.is_dir():
            raise StageError(f"ReelMimic app 目录不存在：{app_dir}")
        py_bin = extra_env.get("PYTHON") or paths.get("main_python") or "python3"
        extra_env["PYTHON"] = str(py_bin)
        _sp.Popen([str(paths.get("node_exe") or "node"), "server/index.ts"], cwd=str(app_dir), env=extra_env,
                  stdout=out_f, stderr=err_f, start_new_session=True, close_fds=True)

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

        # 把每页卡片文案（标题/核心数字/要点）用本地规则提炼传给 ReelMimic，供其企划 tool_plan 与 Remotion 镜头段使用（不额外消耗 LLM token）
        try:
            from .s5_visuals import fallback_slide_specs
            specs = fallback_slide_specs(tl.get("slides") or [])
        except Exception as e:
            print(f"[s5_visuals][B] card_specs 规则生成跳过（桥脚本可兜底）：{str(e)[:120]}", flush=True)
            specs = []
        if specs:
            files.append(("inputs", "card_specs.json",
                          json.dumps(specs, ensure_ascii=False, indent=2).encode("utf-8")))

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
            "4. 美术风格由你在风格拆解阶段决定：本项目无参考视频，请先查看 analysis/style_board_A/B/C.jpg 等候选母本与 STYLE.md，"
            "依据这条文案的科技/资讯调性自行判定配色、版式与动效风格。本片采用五工具协同生产：你必须在风格拆解阶段就在 analysis/route.json 写出 "
            "tool_routing（HyperFrames、Remotion、PhotoCraft、VectorCraft、EffectCraft 各自负责什么），在企划阶段在 plan.json 写出 tool_plan "
            "（PhotoCraft 精修页码、VectorCraft 徽章文案、EffectCraft 高潮柔光页、Remotion 镜头窗口页码区间）并给每镜标注 tools；"
            "所有 Craft 调用必须同会话批量执行（或留给服务端建置准备阶段按你的 tool_plan 自动调用 MCP 生成），路径统一正斜杠 /；"
            "严格遵守防频闪硬规则：切镜首帧所有标题/要点/配图/徽章 opacity=1 完整可见，禁止整组从透明慢淡入、禁止数字每次从 0 滚动。\n"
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
            collab_report = {}
            try:
                cr_f = pdir / "out" / "collab_report.json"
                mf_f = pdir / "build" / "collab_tool_manifest.json"
                if cr_f.exists():
                    collab_report = json.loads(cr_f.read_text(encoding="utf-8"))
                elif mf_f.exists():
                    mf = json.loads(mf_f.read_text(encoding="utf-8"))
                    collab_report = {"tools_in_manifest": mf.get("tools", {}), "remotion_windows_count": len(mf.get("remotion_windows") or [])}
            except Exception:
                pass
            return {
                "external_video": str(dest),
                "reelmimic_job_id": rm_id,
                "mode": "B",
                "reelmimic_dir": str(pdir),
                "reelmimic_multitool": bool(vcfg.get("reelmimic_multitool", True)),
                "collab_report": collab_report,
                "media_manifest": media_manifest,
                "outsource_elapsed_sec": round(time.time() - t0, 1),
            }
        time.sleep(15)

    raise StageError(f"ReelMimic B 线超时（>{timeout}s），项目 {rm_id} 仍在后台运行，可到 {base} 查看")

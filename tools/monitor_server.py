#!/usr/bin/env python3
"""zongkong 只读监控看板与事件推送守护（供手机「小豆」定时监控或飞书机器人实时订阅使用）。

- 纯标准库实现，不依赖额外 pip 包，内存占用 < 30MB；
- 只读查询 queue.db 与 systemctl is-active，不修改流水线任何状态；
- 网页路径与接口路径均带随机 token（从环境变量 MONITOR_TOKEN 读取），避免公开泄露生产信息；
- 后台线程每 30s 巡检一次：记录服务掉线、任务长时间无进展、新成片产出事件；如配置了
  MONITOR_WEBHOOK_URL（如飞书自定义机器人 Webhook），立即推送告警/成片通知。
"""
from __future__ import annotations

import html
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ZK_ROOT = Path(os.environ.get("ZK_ROOT_DIR", "/opt/yingshihouqi/zongkong"))
DB_PATH = Path(os.environ.get("ZK_DB_PATH", str(ZK_ROOT / "data" / "queue.db")))
PORT = int(os.environ.get("MONITOR_PORT", "18800"))
TOKEN = os.environ.get("MONITOR_TOKEN", "").strip()
WEBHOOK_URLS = [
    u.strip()
    for u in (
        os.environ.get("MONITOR_WEBHOOK_URLS")
        or os.environ.get("MONITOR_WEBHOOK_URL")
        or ""
    ).split(",")
    if u.strip()
]
STATE_FILE = ZK_ROOT / "logs" / "monitor_events.json"

SERVICES = ["zongkong.service", "zongkong-reelmimic.service", "zongkong-clean.timer"]


def _read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"seen_videos": [], "seen_alerts": [], "recent_events": []}


def _write_state(st: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except Exception:
        pass


def _push_one_webhook(url: str, text: str) -> bool:
    try:
        import urllib.request
        if "open.feishu.cn" in url:
            payload = {"msg_type": "text", "content": {"text": text[:1500]}}
        else:
            payload = {"text": text[:1500], "msgtype": "text", "content": text[:1500]}
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                j = json.loads(body)
                code = j.get("code", j.get("StatusCode", 0))
                if code != 0:
                    print(f"[monitor] webhook {url[-8:]} push rejected: {body[:300]}", flush=True)
                    return False
            except json.JSONDecodeError:
                pass
            print(f"[monitor] webhook {url[-8:]} pushed ok", flush=True)
            return True
    except Exception as e:
        print(f"[monitor] webhook {url[-8:]} push error: {e}", flush=True)
        return False


def _push_webhook(text: str) -> bool:
    urls = list(WEBHOOK_URLS)
    if not urls:
        return False
    results = [_push_one_webhook(u, text) for u in urls]
    return all(results)


def _record_event(st: dict, key: str, dedup_key: str, text: str, push: bool = True) -> None:
    bucket = st.setdefault("seen_alerts", [] if not key.startswith("video:") else st["seen_videos"])
    if dedup_key in bucket:
        return
    bucket.append(dedup_key)
    del bucket[:-200]
    events = st.setdefault("recent_events", [])
    events.insert(0, {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "text": text})
    del events[30:]
    if push:
        _push_webhook(text)


def systemctl_state(unit: str) -> str:
    try:
        r = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=5)
        return (r.stdout or r.stderr).strip() or "unknown"
    except Exception:
        return "unknown"


def collect_status() -> dict:
    now = time.time()
    services = {u: systemctl_state(u) for u in SERVICES}
    db_info: dict = {"running_jobs": [], "recent_jobs": [], "done_today": 0, "total_jobs": 0}
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=3)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 60")]
        # 统一提取 updated_at / finished 时间
        for r in rows:
            for k in list(r.keys()):
                if isinstance(r[k], (bytes, str)) and k in ("params", "artifacts"):
                    try:
                        r[k] = json.loads(r[k])
                    except Exception:
                        pass
        def _ts(r):
            for k in ("updated_at", "finished_at", "started_at", "created_at"):
                v = r.get(k)
                if isinstance(v, (int, float)) and v > 0:
                    return float(v)
            return 0.0
        day0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        for r in rows:
            p = r.get("params") if isinstance(r.get("params"), dict) else {}
            art = r.get("artifacts") if isinstance(r.get("artifacts"), dict) else {}
            s8 = art.get("s8_deliver") or {}
            mp4 = s8.get("video_mp4") or ""
            jid = str(r.get("id") or "")
            status = str(r.get("status") or "")
            stage = str(r.get("stage") or "") or ("最新阶段" if not p else "生产中")
            info = {
                "job_id": jid,
                "status": status,
                "topic": p.get("topic") or "",
                "stage": stage,
                "video_mp4": mp4 if mp4 and Path(mp4).is_file() else "",
                "age_min": round((now - _ts(r)) / 60.0, 1) if _ts(r) else None,
            }
            db_info["total_jobs"] += 1
            if status == "succeeded" and _ts(r) >= day0:
                db_info["done_today"] += 1
            if status not in ("succeeded", "failed", "cancelled", "interrupted"):
                db_info["running_jobs"].append(info)
            if len(db_info["recent_jobs"]) < 8:
                db_info["recent_jobs"].append(info)
        conn.close()
    except Exception as e:
        db_info["db_error"] = str(e)[:200]

    # 已交付成片目录（含 48h 内产出文件）
    videos = []
    out_root = ZK_ROOT / "out"
    if out_root.is_dir():
        for d in sorted(out_root.glob("zk-*"), key=lambda x: x.stat().st_mtime, reverse=True)[:10]:
            for mp4 in list(d.glob("*.mp4"))[:2]:
                st = mp4.stat()
                age_h = round((now - st.st_mtime) / 3600.0, 1)
                videos.append({
                    "name": mp4.name,
                    "dir": d.name,
                    "size_mb": round(st.st_size / 1024 / 1024, 1),
                    "age_hours": age_h,
                    "remain_hours": max(0, round(48 - age_h, 1)),
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
                })
    disk = shutil.disk_usage(str(ZK_ROOT))
    mem_free_mb = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                mem_free_mb = round(int(line.split()[1]) / 1024)
    except Exception:
        pass

    svc_bad = {k: v for k, v in services.items() if v != "active"}
    alerts: list[str] = []
    if svc_bad:
        alerts.append("有服务非 active 状态：" + "、".join(f"{k}({v})" for k, v in svc_bad.items()))
    for rj in db_info["running_jobs"]:
        if rj.get("age_min") is not None and rj["age_min"] > 150:
            alerts.append(f"任务 {rj['job_id']} 超过 {int(rj['age_min'])} 分钟未更新阶段（当前 {rj['stage']}），可能卡住")

    all_ok = not alerts
    svc_str = "、".join(f"{k.split('.')[0]}={v}" for k, v in services.items())
    lines = [
        ("✅ 流水线运行正常" if all_ok else "⚠️ 流水线存在异常"),
        f"后台服务状态：{svc_str}",
        f"今日已完成并质检交付视频：{db_info['done_today']} 条（数据库累计任务 {db_info['total_jobs']} 个）",
        f"正在执行的任务数：{len(db_info['running_jobs'])}",
    ]
    for rj in db_info["running_jobs"][:3]:
        lines.append(f"· 当前任务 {rj['job_id']}：{rj['topic'][:45]}｜阶段 {rj['stage']}｜已运行约 {rj['age_min']} 分钟")
    if videos:
        v = videos[0]
        lines.append(f"最新成片：{v['dir']}/{v['name']}（{v['size_mb']} MB，完成于 {v['mtime']}，剩余保留 {v['remain_hours']} 小时）")
    else:
        lines.append("最新成片：尚未产出完整 MP4（B 线首片通常需 1～2 小时）")
    lines.append(f"磁盘剩余：{round(disk.free / 1024 / 1024 / 1024, 1)} GB｜可用内存：{mem_free_mb} MB")
    for a in alerts:
        lines.append("告警：" + a)

    return {
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "all_ok": all_ok,
        "services": services,
        "done_today": db_info["done_today"],
        "running_jobs": db_info["running_jobs"],
        "recent_jobs": db_info["recent_jobs"],
        "recent_videos": videos,
        "disk_free_gb": round(disk.free / 1024 / 1024 / 1024, 2),
        "mem_available_mb": mem_free_mb,
        "alerts": alerts,
        "summary_text": "\n".join(lines),
    }


def _watchdog_loop() -> None:
    heartbeat_sec = int(os.environ.get("MONITOR_HEARTBEAT_SEC", "7200"))
    last_hb = 0.0
    while True:
        try:
            info = collect_status()
            st = _read_state()
            now = time.time()
            if WEBHOOK_URLS and heartbeat_sec > 0 and (now - float(st.get("last_heartbeat_ts", 0))) >= heartbeat_sec:
                st["last_heartbeat_ts"] = now
                _push_webhook("【zongkong 定时心跳】\n" + info["summary_text"])
            last_hb = now
            for u, s in info["services"].items():
                if s != "active":
                    _record_event(st, f"alert:{u}", f"{u}:down", f"【zongkong 监控】服务 {u} 当前状态为 {s}，systemd 将自动拉起，请留意恢复情况。")
            for a in info["alerts"]:
                if "有服务非 active" in a:
                    continue
                _record_event(st, f"alert:{a[:20]}", f"stuck:{a[:30]}", f"【zongkong 监控告警】{a}")
            for v in info["recent_videos"]:
                vk = f"{v['dir']}/{v['name']}"
                if vk not in st.get("seen_videos", []):
                    _record_event(st, f"video:{vk}", vk,
                                  f"【zongkong 成片通知】新视频已产出！{v['dir']}（{v['size_mb']} MB），"
                                  f"服务器将保留约 {v['remain_hours']} 小时。详情可打开监控看板查看。")
            _write_state(st)
        except Exception:
            pass
        time.sleep(30)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?", 1)[0].rstrip("/")
        base = f"/{TOKEN}" if TOKEN else ""
        if not base or (p != base and p != f"{base}/api" and p != f"{base}/text"):
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        info = collect_status()
        if p == f"{base}/api":
            payload = dict(info)
            payload["recent_events"] = _read_state().get("recent_events", [])[:10]
            self._send(200, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"), "application/json; charset=utf-8")
            return
        if p == f"{base}/text":
            self._send(200, info["summary_text"].encode("utf-8"), "text/plain; charset=utf-8")
            return

        rows = "".join(
            f"<tr><td>{html.escape(v['dir'])}</td><td>{v['size_mb']} MB</td><td>{v['mtime']}</td><td>{v['remain_hours']}h</td></tr>"
            for v in info["recent_videos"][:8]
        ) or '<tr><td colspan="4">暂无已产出成片</td></tr>'
        svc_html = "".join(
            f'<span class="badge {"ok" if v=="active" else "bad"}">{html.escape(k.replace("zongkong-","").replace(".service","").replace(".timer",""))}: {v}</span>'
            for k, v in info["services"].items()
        )
        st = _read_state().get("recent_events", [])[:8]
        ev_html = "".join(f"<li><b>{html.escape(e['time'])}</b> {html.escape(e['text'])}</li>" for e in st)
        color = "#0f9d58" if info["all_ok"] else "#d93025"
        summary_pre = html.escape(info["summary_text"])
        page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>zongkong 服务器视频流水线监控</title>
<style>
body{{font-family:-apple-system,"PingFang SC","Noto Sans CJK SC",sans-serif;background:#f5f6fa;margin:0;padding:16px;color:#222}}
.card{{background:#fff;border-radius:14px;padding:16px;margin-bottom:14px;box-shadow:0 2px 8px rgba(0,0,0,.05)}}
.status{{font-size:22px;font-weight:700;color:{color}}}
pre{{white-space:pre-wrap;font-family:inherit;font-size:15px;line-height:1.65;background:#fafbfc;padding:12px;border-radius:8px}}
.badge{{display:inline-block;padding:5px 10px;border-radius:20px;margin:4px 4px 0 0;font-size:13px}}
.ok{{background:#e6f4ea;color:#0f9d58}} .bad{{background:#fce8e6;color:#d93025}}
table{{width:100%;border-collapse:collapse;font-size:13px}} td,th{{padding:8px 4px;border-bottom:1px solid #eee;text-align:left}}
li{{font-size:13px;margin-bottom:6px}}
</style></head><body>
<div class="card"><div class="status">{ '运行正常' if info['all_ok'] else '存在异常' }</div>
<div style="color:#666;font-size:13px;margin-top:6px">检查时间：{info['checked_at']}（每 30 秒巡检，刷新本页实时更新）</div>
<div style="margin-top:8px">{svc_html}</div></div>
<div class="card"><h3>实时状态摘要</h3><pre id="summary">{summary_pre}</pre></div>
<div class="card"><h3>48 小时内成片</h3><table><tr><th>目录</th><th>大小</th><th>产出时间</th><th>剩余保留</th></tr>{rows}</table></div>
<div class="card"><h3>最近事件记录</h3><ul>{ev_html or '<li>暂无事件</li>'}</ul></div>
</body></html>"""
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")


def main() -> None:
    if not TOKEN:
        raise SystemExit("MONITOR_TOKEN is required")
    t = threading.Thread(target=_watchdog_loop, daemon=True)
    t.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"zongkong monitor listening on 0.0.0.0:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

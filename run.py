"""zongkong 总控入口（CLI / 守护队列与定时器 / HTTP 投递服务）。

常用命令（在 zongkong 目录下，用主虚拟环境 Python 运行）：
  python run.py run --material "你的主题或文字材料" [--ref 参考视频路径或URL] [--line A]
  python run.py run --material-file "材料.txt"
  python run.py run --from-horizon --top-n 1          # 从 Horizon 选 Top N 现场串行出片
  python run.py submit --material "..."               # 只入队
  python run.py worker [--once]                       # 后台队列消费 + 按 config.schedule.times 定时选题
  python run.py serve --host 127.0.0.1 --port 8780     # HTTP 投递 API + 内置 worker/定时器
  python run.py status [--limit 10]
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from zk.config import load_config  # noqa: E402
from zk.db import JobDB  # noqa: E402
from zk.pipeline import execute_job  # noqa: E402
from zk.util import new_job_id, now_str  # noqa: E402


def _job_public(j: dict | None) -> dict | None:
    if not j:
        return None
    out = {k: j[k] for k in ("id", "type", "status", "stage", "retries", "error", "parent_id")}
    out["artifacts"] = j.get("artifacts", {})
    if j.get("status") == "succeeded":
        d = out["artifacts"].get("s8_deliver") or {}
        out["video_mp4"] = d.get("video_mp4") or ""
        out["deliver_dir"] = d.get("out_dir") or ""
        if not out["video_mp4"] and out["artifacts"].get("s2_topics", {}).get("fanout_child_ids"):
            out["fanout_child_ids"] = out["artifacts"]["s2_topics"]["fanout_child_ids"]
    return out


def _apply_ref_params(params: dict, ref: str | None) -> None:
    if ref:
        if ref.startswith(("http://", "https://")):
            params["reference_url"] = ref
        else:
            params["reference_path"] = ref


def _recover_stale_jobs(cfg: dict, db: JobDB) -> None:
    """服务启动时自动恢复上次异常退出遗留的卡死任务（超过 20 分钟未更新心跳）。"""
    from zk.pipeline import VIDEO_STAGES, resume_job

    stale_sec = float((cfg.get("worker") or {}).get("stale_timeout_sec", 1200))
    now = time.time()
    for j in db.list_jobs(limit=50, status="running"):
        if j["type"] == "horizon_batch" or (now - float(j.get("updated_at") or now)) < stale_sec:
            continue
        st = j.get("stage") or "s3_script"
        if st not in VIDEO_STAGES:
            st = "s3_script"
        print(f"[worker] 检测到上次异常中断的任务 {j['id']}（卡在 {st}），自动断点续跑", flush=True)
        try:
            resume_job(cfg, db, j["id"], from_stage=st)
        except Exception as e:
            print(f"[worker] 自动恢复 {j['id']} 异常：{e}", flush=True)


def worker_loop(cfg: dict, db: JobDB, stop_event: threading.Event, once: bool = False) -> None:
    try:
        _recover_stale_jobs(cfg, db)
    except Exception as e:
        print(f"[worker] 启动恢复扫描异常：{e}", flush=True)
    while not stop_event.is_set():
        job = db.claim_next_job()
        if job:
            print(f"[worker] 领取任务 {job['id']} ({job['type']}) at {now_str()}", flush=True)
            execute_job(cfg, db, job)
            continue
        if once:
            break
        stop_event.wait(3.0)


def scheduler_loop(cfg: dict, db: JobDB, stop_event: threading.Event) -> None:
    """每天到达 config.schedule.times 中 HH:MM 时，自动派发一个 horizon_batch 选题任务。"""
    state_path = Path(cfg["data_root"]) / "schedule_state.json"
    while not stop_event.is_set():
        try:
            cfg_now = load_config(cfg["_config_path"])
            times = [t.strip() for t in (cfg_now.get("schedule") or {}).get("times", []) if t.strip()]
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
            today = time.strftime("%Y-%m-%d")
            hm = time.strftime("%H:%M")
            fired_today = set(state.get(today, []))
            for t in times:
                if t == hm and t not in fired_today:
                    jid = new_job_id("zk-batch")
                    db.create_job(jid, {"trigger": f"timer_{hm}", "top_n": int(cfg_now["horizon"]["top_n"])}, job_type="horizon_batch")
                    fired_today.add(t)
                    print(f"[scheduler] 定时触发选题批次 {jid}（{t}）", flush=True)
            state = {today: sorted(fired_today)}
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[scheduler] 异常：{e}", flush=True)
        stop_event.wait(10.0)


def serve_http(cfg: dict, db: JobDB, host: str, port: int, with_worker: bool = True) -> None:
    stop_event = threading.Event()
    if with_worker:
        threading.Thread(target=worker_loop, args=(cfg, db, stop_event), daemon=True).start()
    threading.Thread(target=scheduler_loop, args=(cfg, db, stop_event), daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write(f"[http] {self.address_string()} {fmt % args}\n")

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/health":
                self._send(200, {"ok": True, "service": "zongkong", "time": now_str()})
            elif parsed.path == "/api/jobs":
                qs = {}
                if "?" in self.path:
                    for kv in self.path.split("?", 1)[1].split("&"):
                        if "=" in kv:
                            k, v = kv.split("=", 1)
                            qs[k] = v
                limit = min(100, int(qs.get("limit", 20)))
                self._send(200, {"ok": True, "items": [_job_public(j) for j in db.list_jobs(limit)]})
            elif parsed.path.startswith("/api/jobs/"):
                jid = parsed.path.rsplit("/", 1)[-1]
                j = db.get_job(jid)
                if not j:
                    self._send(404, {"ok": False, "error": "job not found"})
                else:
                    # 若它是选题批次，附带子任务当前状态
                    resp = _job_public(j)
                    child_ids = (j.get("artifacts", {}).get("s2_topics", {}) or {}).get("fanout_child_ids") or []
                    if child_ids:
                        resp["children"] = [
                            {"id": cid, "status": (db.get_job(cid) or {}).get("status"),
                             "video_mp4": (db.get_job(cid) or {}).get("artifacts", {}).get("s8_deliver", {}).get("video_mp4", "")}
                            for cid in child_ids
                        ]
                    self._send(200, {"ok": True, "job": resp})
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/jobs":
                self._send(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except Exception as e:
                self._send(400, {"ok": False, "error": f"JSON 解析失败：{e}"})
                return

            if body.get("source") == "horizon" or (body.get("top_n") and not (body.get("material") or body.get("topic"))):
                params = {
                    "trigger": "http_horizon",
                    "top_n": int(body.get("top_n") or cfg["horizon"]["top_n"]),
                }
                _apply_ref_params(params, body.get("ref") or body.get("reference_url"))
                if body.get("visual_line"):
                    params["visual_line"] = body["visual_line"]
                jid = new_job_id("zk-batch")
                db.create_job(jid, params, job_type="horizon_batch")
                self._send(200, {"ok": True, "job_id": jid, "type": "horizon_batch", "poll_url": f"/api/jobs/{jid}"})
                return

            material = str(body.get("material") or body.get("topic") or "").strip()
            mf = str(body.get("material_file") or "").strip()
            if mf and Path(mf).exists():
                material = Path(mf).read_text(encoding="utf-8")
            if not material:
                self._send(400, {"ok": False, "error": "请提供 material/topic 文本，或 source='horizon' + top_n"})
                return
            params = {
                "trigger": "http_api",
                "material": material,
                "topic": str(body.get("topic") or ""),
            }
            _apply_ref_params(params, body.get("ref") or body.get("reference_url"))
            if body.get("visual_line"):
                params["visual_line"] = body["visual_line"]
            if body.get("title_tag"):
                params["title_tag"] = body["title_tag"]
            jid = new_job_id()
            db.create_job(jid, params, job_type="topic")
            self._send(200, {"ok": True, "job_id": jid, "type": "topic", "poll_url": f"/api/jobs/{jid}"})

    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"[zongkong] HTTP 投递服务已启动：http://{host}:{port}/api/health（内置 worker={'开' if with_worker else '关'}）", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        httpd.shutdown()


def main() -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True, encoding="utf-8")
        sys.stderr.reconfigure(line_buffering=True, encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog="zongkong")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="同步直接运行任务")
    p_run.add_argument("--material", default="", help="主题或文字材料")
    p_run.add_argument("--material-file", default="", help="从 UTF-8 文件读取材料")
    p_run.add_argument("--topic", default="")
    p_run.add_argument("--ref", default="", help="参考视频本地路径或 URL（可选）")
    p_run.add_argument("--line", default="", choices=["A", "B"], help="画面路线：A 量产模板（默认）/ B ReelMimic 外包")
    p_run.add_argument("--title-tag", default="")
    p_run.add_argument("--from-horizon", action="store_true", help="从 Horizon 自动选 Top N 并依次出片")
    p_run.add_argument("--top-n", type=int, default=1)
    p_run.add_argument("--resume", default="", help="断点续跑指定 job_id")
    p_run.add_argument("--from-stage", default="s3_script", help="配合 --resume 指定从哪个阶段续跑")

    p_sub = sub.add_parser("submit", help="投递任务到队列（不立即运行）")
    p_sub.add_argument("--material", default="")
    p_sub.add_argument("--ref", default="")
    p_sub.add_argument("--line", default="")
    p_sub.add_argument("--horizon-batch", action="store_true")
    p_sub.add_argument("--top-n", type=int, default=2)

    p_wk = sub.add_parser("worker", help="后台队列守护进程")
    p_wk.add_argument("--once", action="store_true", help="消费完当前队列即退出")

    p_srv = sub.add_parser("serve", help="启动 HTTP 投递 API（默认同时启动内置 worker 和定时器）")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8780)
    p_srv.add_argument("--no-worker", action="store_true")

    p_st = sub.add_parser("status", help="查看队列任务状态")
    p_st.add_argument("--limit", type=int, default=10)

    a = ap.parse_args()
    cfg = load_config()
    db = JobDB(cfg["db_path"])

    if a.cmd == "run":
        if a.resume:
            from zk.pipeline import resume_job
            job = resume_job(cfg, db, a.resume, from_stage=a.from_stage)
            print(json.dumps(_job_public(job), ensure_ascii=False, indent=2))
            sys.exit(0 if job["status"] == "succeeded" else 1)
        if a.from_horizon:
            bid = new_job_id("zk-batch")
            db.create_job(bid, {"trigger": "cli_horizon", "top_n": a.top_n,
                                "visual_line": a.line or cfg["visuals"]["line"]}, job_type="horizon_batch")
            batch_job = execute_job(cfg, db, db.get_job(bid))
            child_ids = (batch_job.get("artifacts", {}).get("s2_topics") or {}).get("fanout_child_ids") or []
            if batch_job["status"] != "succeeded" or not child_ids:
                print(json.dumps(_job_public(batch_job), ensure_ascii=False, indent=2))
                sys.exit(1)
            results = []
            for cid in child_ids:
                cj = execute_job(cfg, db, db.get_job(cid))
                results.append(_job_public(cj))
                print(json.dumps({"job_id": cj["id"], "status": cj["status"], "video_mp4": (results[-1].get("video_mp4") or "")}, ensure_ascii=False), flush=True)
            (Path(cfg["out_root"]) / f"batch_summary_{bid}.json").write_text(
                json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return
        mat = a.material or a.topic
        if a.material_file:
            mat = Path(a.material_file).read_text(encoding="utf-8")
        if not mat.strip():
            print("请通过 --material / --material-file 提供材料，或加 --from-horizon", file=sys.stderr)
            sys.exit(2)
        params = {"trigger": "cli", "material": mat, "topic": a.topic}
        _apply_ref_params(params, a.ref)
        if a.line:
            params["visual_line"] = a.line
        if a.title_tag:
            params["title_tag"] = a.title_tag
        jid = new_job_id()
        db.create_job(jid, params, job_type="topic")
        job = execute_job(cfg, db, db.get_job(jid))
        print(json.dumps(_job_public(job), ensure_ascii=False, indent=2))
        sys.exit(0 if job["status"] == "succeeded" else 1)

    if a.cmd == "submit":
        jid = new_job_id("zk-batch") if a.horizon_batch else new_job_id()
        if a.horizon_batch:
            db.create_job(jid, {"trigger": "cli_submit_horizon", "top_n": a.top_n}, job_type="horizon_batch")
        else:
            params = {"trigger": "cli_submit", "material": a.material, "top_n": a.top_n}
            _apply_ref_params(params, a.ref)
            if a.line:
                params["visual_line"] = a.line
            db.create_job(jid, params, job_type="topic")
        print(json.dumps({"ok": True, "job_id": jid}, ensure_ascii=False))
        return

    if a.cmd == "worker":
        stop_event = threading.Event()
        threading.Thread(target=scheduler_loop, args=(cfg, db, stop_event), daemon=True).start()
        worker_loop(cfg, db, stop_event, once=a.once)
        return

    if a.cmd == "serve":
        serve_http(cfg, db, a.host, a.port, with_worker=not a.no_worker)
        return

    if a.cmd == "status":
        print(json.dumps([_job_public(j) for j in db.list_jobs(a.limit)], ensure_ascii=False, indent=2))
        return


if __name__ == "__main__":
    main()

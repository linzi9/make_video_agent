"""可选第 9 阶段：通过抖音 CLI（social-auto-upload 的 `sau douyin`）自动投稿抖音。

设计原则：
1. 视频生产与投稿解耦：成片在 s8 已交付，投稿失败绝不触发画面/配音回滚，也不把生产任务判为失败。
2. 防重复投稿：按 (视频文件 SHA256, 账号) 写入 SQLite 台账；超时/崩溃导致结果未知的任务标记 uncertain，默认禁止自动重发。
3. 无人值守守护：账号级跨进程文件锁、单条上传硬超时（杀整棵浏览器进程树）、短信验证码实时 Webhook 告警、Cookie 失效告警。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from .db import JobDB
from .util import http_json

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
AUTH_ERROR_MARKERS = (
    "cookie is missing or expired",
    "cookie_invalid",
    "cookie文件不存在或已失效",
    "cookie 失效",
    "cookie失效",
)


def _sau_config(cfg: dict) -> dict:
    return cfg.get("douyin") or {}


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_sau_exe(cfg: dict) -> str | None:
    """按 环境变量 ZK_SAU_EXE > douyin.sau_exe > 相邻目录自动探测 > PATH 中 sau 的顺序定位 CLI。"""
    dcfg = _sau_config(cfg)
    zk_root = Path(cfg.get("zk_root") or Path(__file__).resolve().parent.parent)
    candidates: list[str] = []
    if os.environ.get("ZK_SAU_EXE"):
        candidates.append(os.environ["ZK_SAU_EXE"])
    for key_val in (dcfg.get("sau_exe") or "", (cfg.get("paths") or {}).get("sau_exe") or ""):
        if key_val and key_val != "sau":
            candidates.append(key_val)

    rel_exe = Path(".venv") / ("Scripts/sau.exe" if os.name == "nt" else "bin/sau")
    candidates.append(str(zk_root.parent / "social-auto-upload" / rel_exe))
    if dcfg.get("sau_root"):
        candidates.append(str(Path(dcfg["sau_root"]) / rel_exe))
    if os.environ.get("ZK_SAU_ROOT"):
        candidates.append(str(Path(os.environ["ZK_SAU_ROOT"]) / rel_exe))
    candidates.append("sau")

    for cand in candidates:
        if not cand:
            continue
        p = Path(cand).expanduser()
        if p.is_absolute() or len(p.parts) > 1:
            if p.is_file():
                return str(p.resolve())
        found = shutil.which(cand)
        if found:
            return str(Path(found).resolve())
    return None


def resolve_sau_root(cfg: dict, sau_exe: str | None = None) -> Path | None:
    dcfg = _sau_config(cfg)
    env_root = os.environ.get("ZK_SAU_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    if dcfg.get("sau_root"):
        return Path(dcfg["sau_root"]).expanduser().resolve()
    exe = sau_exe or resolve_sau_exe(cfg)
    if exe:
        p = Path(exe).resolve()
        # .venv/Scripts/sau.exe 或 .venv/bin/sau -> 上溯两层即 social-auto-upload 根目录
        for cand in (p.parents[2] if len(p.parents) > 2 else p.parent, p.parent.parent):
            if (cand / "sau_cli.py").exists() or (cand / "conf.py").exists():
                return cand
    return None


def account_cookie_path(cfg: dict, account: str, sau_root: Path | None = None) -> str:
    root = sau_root or resolve_sau_root(cfg)
    return str((root / "cookies" / f"douyin_{account}.json")) if root else ""


def parse_tags(*sources) -> list[str]:
    """把逗号分隔字符串或字符串列表合并去重（去掉 # 号与空白）。"""
    out: list[str] = []
    seen: set[str] = set()
    for src in sources:
        if not src:
            continue
        items = src.split(",") if isinstance(src, str) else src
        if not isinstance(items, (list, tuple)):
            items = [str(items)]
        for item in items:
            cleaned = str(item).strip().lstrip("#").replace(",", "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
    return out


def build_publish_metadata(cfg: dict, job: dict, video_mp4: str | Path, *,
                           title: str | None = None, desc: str | None = None,
                           tags=None, credit_file: str | Path | None = None) -> dict:
    dcfg = _sau_config(cfg)
    params = job.get("params") or {}
    s3 = (job.get("artifacts") or {}).get("s3_script") or {}

    raw_title = (
        title if title is not None else
        params.get("douyin_title") or s3.get("title") or params.get("topic") or s3.get("hook") or ""
    )
    clean_title = re.sub(r"\s+", " ", str(raw_title)).replace("#", "").strip()
    title_max = int(dcfg.get("title_max_chars") or 30)
    final_title = clean_title[:title_max].strip() or str(job.get("id") or "科技资讯")[:title_max]

    if desc is not None:
        body = str(desc).strip()
    elif params.get("douyin_desc") is not None:
        body = str(params.get("douyin_desc")).strip()
    else:
        body = str(s3.get("hook") or s3.get("title") or params.get("topic") or clean_title).strip()

    credit_part = ""
    if dcfg.get("include_credit_desc", True):
        cpath = Path(credit_file) if credit_file else Path(video_mp4).resolve().parent / "发布简介署名.txt"
        if cpath.is_file():
            credit_part = cpath.read_text(encoding="utf-8", errors="ignore").strip()

    desc_max = int(dcfg.get("desc_max_chars") or 1000)
    if credit_part and credit_part not in body:
        budget = max(0, desc_max - len(credit_part) - 2)
        head = body[:budget].rstrip()
        body = (head + "\n\n" + credit_part) if head else credit_part
    final_desc = body[:desc_max].strip()

    tag_list = parse_tags(
        tags if tags is not None else params.get("douyin_tags") or params.get("tags"),
        dcfg.get("default_tags"),
    )[: int(dcfg.get("max_tags") or 8)]
    return {"title": final_title, "desc": final_desc, "tags": tag_list}


def _notify_webhook(cfg: dict, message: str, throttle_key: str = "", throttle_sec: float = 3600) -> bool:
    webhook = ((cfg.get("notify") or {}).get("webhook_url") or "").strip()
    if not webhook:
        return False
    data_root = Path(cfg.get("data_root") or Path(cfg.get("zk_root") or ".") / "data")
    state_path = data_root / "douyin_alert_throttle.json"
    try:
        data_root.mkdir(parents=True, exist_ok=True)
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        now = time.time()
        if throttle_key and now - float(state.get(throttle_key) or 0) < throttle_sec:
            return False
        http_json("POST", webhook, {"msgtype": "text", "text": {"content": message[:1800]}}, timeout=15)
        state[throttle_key] = now if throttle_key else now
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _kill_process_tree(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                creationflags=0x08000000,
            )
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_logged(cmd: list[str], timeout: float, log_path: str | Path, *,
               extra_env: dict | None = None, cwd: str | Path | None = None,
               on_log_text: Callable[[str], None] | None = None) -> dict:
    """执行 CLI 并把输出实时落盘；超时后杀掉整棵进程树（避免 sau 留下孤儿 Chromium 继续占用 Cookie）。"""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    })
    if extra_env:
        env.update(extra_env)

    popen_kwargs: dict = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    with open(log_path, "wb") as sink:
        proc = subprocess.Popen(
            [str(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
            env=env, cwd=str(cwd) if cwd else None, **popen_kwargs,
        )
        deadline = time.monotonic() + float(timeout)
        timed_out = False
        offset = 0

        def _drain() -> None:
            nonlocal offset
            try:
                with open(log_path, "rb") as rf:
                    rf.seek(0, os.SEEK_END)
                    size = rf.tell()
                    if size <= offset:
                        return
                    rf.seek(offset)
                    data = rf.read(size - offset)
                    offset = size
                if data and on_log_text:
                    on_log_text(data.decode("utf-8", errors="replace"))
            except Exception:
                pass

        while True:
            rc = proc.poll()
            _drain()
            if rc is not None:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _kill_process_tree(proc)
                try:
                    proc.wait(timeout=15)
                except Exception:
                    pass
                break
            time.sleep(0.5)
        _drain()
        rc = proc.poll()

    raw = log_path.read_bytes()[-65536:] if log_path.exists() else b""
    output = _strip_ansi(raw.decode("utf-8", errors="replace"))
    return {"returncode": -1 if timed_out else int(rc or 0), "timed_out": timed_out, "output": output, "log_file": str(log_path)}


@contextlib.contextmanager
def account_lock(lock_dir: str | Path, account: str, timeout_sec: float):
    """跨进程、跨线程账号锁（OS 级字节锁/ flock，进程崩溃后由操作系统自动释放）。"""
    safe_name = re.sub(r"[^0-9A-Za-z_.-]+", "_", account) or "default"
    lock_dir = Path(lock_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / f"douyin_{safe_name}.lock"
    f = open(lock_file, "a+b")
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    acquired = False
    try:
        if os.fstat(f.fileno()).st_size == 0:
            f.write(b"0")
            f.flush()
        while True:
            f.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待抖音账号 {account} 的上传锁超时（{timeout_sec:.0f}s）")
                time.sleep(0.5)
        yield
    finally:
        if acquired:
            try:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        f.close()


def make_cli_runner(cfg: dict, dcfg: dict, account: str, log_root: Path) -> Callable:
    """构造统一的 runner(cmd, timeout, log_path)；在日志流中实时捕获短信验证提示并推送 Webhook。"""
    verify_code_file = ""
    root = resolve_sau_root(cfg)
    if root:
        verify_code_file = str(root / "verify_code.txt")
    state = {"sms_notified": False}

    def _on_log(text: str) -> None:
        if not state["sms_notified"] and ("短信验证码" in text or "获取验证码" in text):
            state["sms_notified"] = True
            hint_path = verify_code_file or "<social-auto-upload>/verify_code.txt"
            _notify_webhook(
                cfg,
                f"【zongkong 抖音投稿需短信验证】账号 {account} 弹出二次验证。请在 30 分钟超时前把 6 位验证码写入文件：{hint_path}（写纯数字后保存即可），或在抖音创作者中心手动确认。",
                throttle_key=f"sms_{account}",
                throttle_sec=600,
            )

    extra_env = {"DOUYIN_COOKIE_AUTH_HEADLESS": "true" if dcfg.get("headless", True) else "false"}

    def _runner(cmd: list[str], timeout: float, log_path: str | Path) -> dict:
        return run_logged(cmd, timeout, log_path, extra_env=extra_env, on_log_text=_on_log)

    return _runner


def check_cookie(cfg: dict, account: str | None = None, runner: Callable | None = None,
                 log_dir: str | Path | None = None) -> dict:
    dcfg = _sau_config(cfg)
    account = account or str(dcfg.get("account") or "default")
    sau_exe = resolve_sau_exe(cfg)
    base_log = Path(log_dir or cfg.get("log_root") or Path(cfg.get("zk_root") or ".") / "logs") / "douyin"
    if not sau_exe:
        return {"ok": False, "valid": False, "account": account, "status": "cli_missing",
                "error": "未找到 sau CLI，请设置 douyin.sau_exe 或环境变量 ZK_SAU_EXE"}
    runner = runner or make_cli_runner(cfg, dcfg, account, base_log)
    res = runner(
        [sau_exe, "douyin", "check", "--account", account],
        int(dcfg.get("check_timeout_sec") or 360),
        base_log / f"check_{account}_{time.strftime('%Y%m%d_%H%M%S')}.log",
    )
    out = res.get("output") or ""
    lines = {ln.strip().lower() for ln in out.splitlines() if ln.strip()}
    valid = bool(res.get("returncode") == 0 and not res.get("timed_out") and "valid" in lines and "invalid" not in lines)
    return {
        "ok": valid, "valid": valid, "account": account,
        "status": "valid" if valid else "invalid",
        "cookie_file": account_cookie_path(cfg, account),
        "error": "" if valid else ("cookie 校验超时" if res.get("timed_out") else "cookie 缺失或已失效"),
        "log_file": res.get("log_file") or "",
    }


def _is_auth_error(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low or m.lower() in low for m in AUTH_ERROR_MARKERS)


def execute_douyin_upload(cfg: dict, *, video_mp4: str | Path, title: str, desc: str = "",
                          tags: list[str] | None = None, account: str | None = None,
                          job_id: str = "", schedule: str = "", force: bool = False,
                          runner: Callable | None = None, db: JobDB | None = None) -> dict:
    """执行一次防重、防卡死的抖音投稿；返回结构化结果（不抛出上传业务异常）。"""
    dcfg = _sau_config(cfg)
    account = account or str(dcfg.get("account") or "default")
    job_id = job_id or f"manual-{int(time.time())}"
    video = Path(video_mp4).expanduser().resolve()
    base_res = {
        "job_id": job_id, "account": account, "video_mp4": str(video),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if not video.is_file() or video.stat().st_size <= 0:
        return {**base_res, "ok": False, "status": "video_missing", "error": f"成片不存在或为空：{video}"}

    sau_exe = resolve_sau_exe(cfg)
    if not sau_exe:
        return {**base_res, "ok": False, "status": "cli_missing",
                "error": "未找到 sau CLI，请安装 social-auto-upload 并配置 douyin.sau_exe 或 ZK_SAU_EXE"}

    sha = sha256_file(video)
    data_root = Path(cfg.get("data_root") or Path(cfg.get("zk_root") or ".") / "data")
    db = db or JobDB(cfg.get("db_path") or str(data_root / "queue.db"))
    log_dir = Path(cfg.get("log_root") or Path(cfg.get("zk_root") or ".").resolve() / "logs") / "douyin"
    tags = tags or []

    row = db.get_douyin_publish(sha, account)
    if row and row.get("status") == "submitted" and not force:
        return {**base_res, "ok": True, "status": "already_submitted", "deduplicated": True,
                "original_job_id": row.get("job_id"), "video_sha256": sha, "title": row.get("title") or title,
                "submitted_at": row.get("submitted_at"), "error": ""}
    if row and row.get("status") == "uncertain" and not force:
        return {
            **base_res, "ok": False, "status": "uncertain", "video_sha256": sha,
            "error": "上一次该视频上传超时/中断，平台是否已接单不确定。为防止重复发布，已停止自动重发；请先到抖音创作者中心核查，确认未发布后再用 --force 重发。",
        }

    runner = runner or make_cli_runner(cfg, dcfg, account, log_dir)
    max_attempts = int(dcfg.get("max_attempts") or 2)
    upload_timeout = int(dcfg.get("upload_timeout_sec") or 1800)
    check_timeout = int(dcfg.get("check_timeout_sec") or 360)
    backoff = float(dcfg.get("retry_backoff_sec") or 0)
    min_interval = float(dcfg.get("min_interval_sec") or 0)

    def _login_hint() -> dict:
        return {
            "login_command": f"python run.py douyin-login --account {account}",
            "sau_login_command": f"{sau_exe} douyin login --account {account}",
            "cookie_file": account_cookie_path(cfg, account),
        }

    try:
        with account_lock(data_root / "douyin_locks", account, float(dcfg.get("lock_timeout_sec") or 3600)):
            # 持锁后二次检查（防止另一个 worker 在等锁期间已完成投稿）
            row = db.get_douyin_publish(sha, account)
            if row and row.get("status") == "submitted" and not force:
                return {**base_res, "ok": True, "status": "already_submitted", "deduplicated": True,
                        "original_job_id": row.get("job_id"), "video_sha256": sha, "error": ""}

            if min_interval > 0:
                last_ts = db.last_douyin_publish_time(account)
                wait_sec = min_interval - (time.time() - last_ts) if last_ts else 0
                if wait_sec > 0:
                    time.sleep(wait_sec)

            # 上传前先校验 Cookie，失效直接告警，不进入浏览器上传流程
            chk = runner(
                [sau_exe, "douyin", "check", "--account", account],
                check_timeout,
                log_dir / f"precheck_{account}_{job_id}_{int(time.time())}.log",
            )
            chk_lines = {ln.strip().lower() for ln in (chk.get("output") or "").splitlines() if ln.strip()}
            chk_ok = bool(chk.get("returncode") == 0 and not chk.get("timed_out") and "valid" in chk_lines and "invalid" not in chk_lines)
            if not chk_ok:
                msg = f"抖音账号 {account} 登录态无效或校验超时，无法自动上传。请先扫码登录。"
                db.complete_douyin_publish(sha, account, job_id, "auth_required", msg, title=title)
                _notify_webhook(cfg, f"【zongkong 抖音 Cookie 失效】账号 {account} 有视频待发布但登录态已失效，请尽快扫码登录：python run.py douyin-login --account {account}", f"auth_{account}", 3600)
                return {**base_res, "ok": False, "status": "auth_required", "video_sha256": sha, "error": msg, **_login_hint()}

            last_error = ""
            for attempt in range(1, max_attempts + 1):
                begin_state, brow = db.begin_douyin_publish(sha, account, job_id, title, force=force)
                if begin_state == "already_submitted":
                    return {**base_res, "ok": True, "status": "already_submitted", "deduplicated": True,
                            "original_job_id": (brow or {}).get("job_id"), "video_sha256": sha, "error": ""}
                if begin_state in ("uncertain", "in_progress"):
                    msg = f"该视频已有其他上传进程处理中或上次结果未知（{begin_state}），拒绝并发/盲目重发。"
                    return {**base_res, "ok": False, "status": begin_state, "video_sha256": sha, "error": msg}
                cur_attempts = int((brow or {}).get("attempts") or attempt)

                cmd = [
                    sau_exe, "douyin", "upload-video",
                    "--account", account,
                    "--file", str(video),
                    "--title", title,
                    "--desc", desc,
                    "--tags", ",".join(tags),
                    "--headless" if dcfg.get("headless", True) else "--headed",
                ]
                if dcfg.get("declaration"):
                    cmd += ["--declaration", str(dcfg["declaration"])]
                if dcfg.get("collection"):
                    cmd += ["--collection", str(dcfg["collection"])]
                if schedule:
                    cmd += ["--schedule", schedule]
                if dcfg.get("debug"):
                    cmd += ["--debug"]

                res = runner(cmd, upload_timeout, log_dir / f"upload_{account}_{job_id}_a{attempt}_{int(time.time())}.log")
                out = res.get("output") or ""
                if res.get("timed_out"):
                    msg = (
                        f"上传超过 {upload_timeout}s 硬超时已被终止（期间可能正在等待短信验证码或页面卡点）。"
                        "由于平台是否已收到投稿无法确定，已标记 uncertain 并停止自动重发，防止重复作品。"
                    )
                    db.complete_douyin_publish(sha, account, job_id, "uncertain", msg, title=title)
                    _notify_webhook(cfg, f"【zongkong 抖音投稿超时待核查】任务 {job_id}（账号 {account}）上传超时，请到抖音创作者中心核查是否已提交，确认未发后再重试。", f"uncertain_{sha}", 86400)
                    return {
                        **base_res, "ok": False, "status": "uncertain", "video_sha256": sha,
                        "attempts": cur_attempts, "log_file": res.get("log_file") or "", "error": msg,
                        "verify_code_file": str(resolve_sau_root(cfg, sau_exe) / "verify_code.txt") if resolve_sau_root(cfg, sau_exe) else "",
                    }

                if int(res.get("returncode") or 0) == 0:
                    submitted_at = time.time()
                    db.complete_douyin_publish(sha, account, job_id, "submitted", submitted=True, title=title)
                    _notify_webhook(cfg, f"【zongkong 抖音投稿成功】任务 {job_id} 已提交抖音账号 {account}：{title}", f"ok_{job_id}", 0)
                    return {
                        **base_res, "ok": True, "status": "submitted", "deduplicated": False,
                        "video_sha256": sha, "title": title, "desc": desc, "tags": tags,
                        "attempts": cur_attempts, "submitted_at": submitted_at,
                        "submitted_at_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(submitted_at)),
                        "log_file": res.get("log_file") or "", "error": "",
                    }

                last_error = out[-1500:].strip() or f"sau 退出码 {res.get('returncode')}"
                if _is_auth_error(out):
                    db.complete_douyin_publish(sha, account, job_id, "auth_required", last_error, title=title)
                    _notify_webhook(cfg, f"【zongkong 抖音 Cookie 失效】账号 {account} 在上传时提示登录失效，请扫码登录。", f"auth_{account}", 3600)
                    return {
                        **base_res, "ok": False, "status": "auth_required", "video_sha256": sha,
                        "attempts": cur_attempts, "log_file": res.get("log_file") or "", "error": last_error,
                        **_login_hint(),
                    }

                db.complete_douyin_publish(sha, account, job_id, "failed", last_error, title=title)
                if attempt < max_attempts and backoff > 0:
                    time.sleep(backoff)

            _notify_webhook(cfg, f"【zongkong 抖音投稿失败】任务 {job_id} 已重试 {max_attempts} 次仍未成功（视频已正常归档）：{last_error[-200:]}", f"fail_{job_id}", 3600)
            return {
                **base_res, "ok": False, "status": "failed", "video_sha256": sha,
                "attempts": max_attempts, "title": title, "error": last_error,
            }
    except TimeoutError as e:
        return {**base_res, "ok": False, "status": "lock_timeout", "error": str(e)}


def sau_venv_python(sau_exe: str) -> str:
    p = Path(sau_exe).resolve()
    py = p.parent / ("python.exe" if os.name == "nt" else "python")
    return str(py) if py.is_file() else sys.executable


def login_douyin(cfg: dict, account: str | None = None, headless: bool = True,
                 force: bool = False, qr_wait_sec: float = 45) -> dict:
    """启动加固扫码登录并在拿到持久二维码图片后立即返回（后台进程继续等扫码，整体窗口约 3 分钟）。"""
    dcfg = _sau_config(cfg)
    account = account or str(dcfg.get("account") or "default")
    sau_exe = resolve_sau_exe(cfg)
    if not sau_exe:
        return {"ok": False, "status": "cli_missing", "error": "未找到 sau CLI"}

    if not force:
        chk = check_cookie(cfg, account)
        if chk.get("valid"):
            return {"ok": True, "status": "already_valid", "account": account,
                    "cookie_file": chk.get("cookie_file"), "message": "当前 Cookie 仍有效，无需重复扫码"}

    sau_root = resolve_sau_root(cfg, sau_exe)
    if not sau_root or not (sau_root / "uploader" / "douyin_uploader" / "main.py").is_file():
        return {"ok": False, "status": "cli_missing", "error": f"未定位到 sau 根目录（sau_root={sau_root}）"}

    zk_root = Path(cfg.get("zk_root") or Path(__file__).resolve().parent.parent)
    helper_script = zk_root / "tools" / "douyin_qr_login.py"
    data_root = Path(cfg.get("data_root") or zk_root / "data")
    qr_dir = data_root / "douyin_qrcodes"
    log_dir = Path(cfg.get("log_root") or zk_root / "logs") / "douyin"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"login_{account}_{time.strftime('%Y%m%d_%H%M%S')}.log"
    safe_account = re.sub(r"[^0-9A-Za-z_.-]+", "_", account) or "default"
    cookie_file = sau_root / "cookies" / f"douyin_{account}.json"

    cmd = [
        sau_venv_python(sau_exe), str(helper_script),
        "--sau-root", str(sau_root), "--cookie-file", str(cookie_file),
        "--qr-dir", str(qr_dir), "--account", safe_account, "--max-checks", "55",
    ]
    if headless:
        cmd.append("--headless")

    extra_env = os.environ.copy()
    extra_env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                      "DOUYIN_COOKIE_AUTH_HEADLESS": "true" if headless else "false"})

    kwargs: dict = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        base_flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        log_handle = open(log_path, "wb")
        try:
            try:
                proc = subprocess.Popen(cmd, stdout=log_handle, stderr=subprocess.STDOUT, env=extra_env,
                                        cwd=str(sau_root), creationflags=base_flags | 0x01000000, **kwargs)
            except OSError:
                proc = subprocess.Popen(cmd, stdout=log_handle, stderr=subprocess.STDOUT, env=extra_env,
                                        cwd=str(sau_root), creationflags=base_flags, **kwargs)
        finally:
            log_handle.close()
    else:
        kwargs["start_new_session"] = True
        with open(log_path, "wb") as sink:
            proc = subprocess.Popen(cmd, stdout=sink, stderr=subprocess.STDOUT, env=extra_env, cwd=str(sau_root), **kwargs)

    qr_path = ""
    deadline = time.monotonic() + max(5.0, qr_wait_sec)
    while time.monotonic() < deadline:
        time.sleep(1.0)
        txt = _strip_ansi(log_path.read_text(encoding="utf-8", errors="replace")) if log_path.exists() else ""
        m = re.findall(r"^ZONGKONG_QR_READY=(.+)$", txt, flags=re.M)
        if m and Path(m[-1].strip()).is_file():
            qr_path = m[-1].strip()
            break
        if proc.poll() is not None:
            break

    base_ret = {
        "account": account, "pid": proc.pid, "log_file": str(log_path),
        "qr_image_path": qr_path, "cookie_file": str(cookie_file),
        "verify_code_file": str(sau_root / "verify_code.txt"),
    }
    if proc.poll() is not None and not qr_path:
        chk = check_cookie(cfg, account, log_dir=log_dir)
        if chk.get("valid"):
            return {**base_ret, "ok": True, "status": "already_valid", "cookie_file": chk.get("cookie_file")}
        tail = _strip_ansi(log_path.read_text(encoding="utf-8", errors="replace"))[-1500:] if log_path.exists() else ""
        return {**base_ret, "ok": False, "status": "login_failed", "returncode": proc.returncode,
                "error": tail or "登录进程提前退出"}
    if not qr_path:
        return {**base_ret, "ok": False, "status": "qr_timeout", "error": f"{qr_wait_sec:.0f}s 内未生成二维码，请查看 log_file"}

    return {
        **base_ret,
        "ok": True,
        "status": "waiting_scan",
        "message": (
            "后台登录进程正在等待扫码。请用抖音 App 扫描 qr_image_path 中的二维码并在手机上确认"
            "（二维码失效会自动刷新，刷新后会生成新的二维码文件，整体等待窗口约 3 分钟）。扫码后执行 douyin-check 确认。"
            "若弹出短信二次验证，无头模式不便输入，请改用 --headed 在本机重新登录。"
        ),
    }


def s9_publish(ctx) -> dict:
    """流水线第 9 阶段入口：始终返回 dict，不因发布失败抛出导致生产任务回滚或失败。"""
    d = ctx.stage_dir("09_publish")
    dcfg = _sau_config(ctx.cfg)
    params = ctx.job.get("params") or {}
    want = params.get("publish_douyin")
    if want is None:
        want = bool(dcfg.get("enabled", False))
    if not want:
        res = {"ok": True, "skipped": True, "status": "skipped", "message": "未开启抖音自动发布"}
    else:
        s8 = ctx.job.get("artifacts", {}).get("s8_deliver") or {}
        s6 = ctx.job.get("artifacts", {}).get("s6_render") or {}
        video = s8.get("video_mp4") or s6.get("video_mp4") or ""
        try:
            meta = build_publish_metadata(ctx.cfg, ctx.job, video)
            res = execute_douyin_upload(
                ctx.cfg,
                video_mp4=video,
                title=meta["title"],
                desc=meta["desc"],
                tags=meta["tags"],
                account=params.get("douyin_account") or dcfg.get("account"),
                job_id=ctx.job["id"],
                schedule=params.get("douyin_schedule") or "",
                force=bool(getattr(ctx, "force_publish", False) or params.get("force_publish")),
                db=ctx.db,
            )
        except Exception as e:  # 兜底：任何意外都不影响已归档成片
            res = {"ok": False, "status": "internal_error", "error": str(e)[-1500:]}
    (d / "publish_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res

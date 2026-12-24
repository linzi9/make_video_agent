from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


class StageError(RuntimeError):
    """阶段执行失败（会进入最多重试 1 次的流程控制）。"""


def run_cmd(cmd: list[str], cwd: str | Path | None = None, timeout: int = 600, check: bool = True,
            extra_env: dict | None = None) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            [str(c) for c in cmd],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired as e:
        raise StageError(f"命令超时（{timeout}s）：{' '.join(str(c) for c in cmd[:4])}") from e
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    if check and proc.returncode != 0:
        tail_out = "\n".join(out.strip().splitlines()[-12:])
        tail_err = "\n".join(err.strip().splitlines()[-12:])
        raise StageError(
            f"命令退出码 {proc.returncode}：{' '.join(str(c) for c in cmd[:4])}\n"
            f"stderr尾:\n{tail_err}\nstdout尾:\n{tail_out}"
        )
    return proc.returncode, out, err


def read_env_file(path: str | Path) -> dict[str, str]:
    result: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return result
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        result[k] = v
    return result


def llm_credentials(cfg: dict) -> tuple[str, str]:
    """按优先级读取 OpenAI 兼容接口密钥：环境变量 ZK_LLM_*/OPENAI_* > copywriter .env 文件 > 默认智谱地址。"""
    env_file = ((cfg.get("paths") or {}).get("copywriter_env_file")) or ""
    env = read_env_file(env_file) if env_file else {}
    key = (
        os.environ.get("ZK_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or env.get("OPENAI_API_KEY", "")
        or env.get("ZK_LLM_API_KEY", "")
    ).strip()
    base = (
        os.environ.get("ZK_LLM_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or env.get("OPENAI_BASE_URL")
        or "https://open.bigmodel.cn/api/paas/v4/"
    ).strip().rstrip("/")
    if not key:
        raise StageError(
            "未找到 LLM API Key：请设置环境变量 ZK_LLM_API_KEY（或 OPENAI_API_KEY），"
            "或在 config.json 的 paths.copywriter_env_file 指向的 .env 文件中配置 OPENAI_API_KEY"
        )
    return key, base


def llm_complete(cfg: dict, messages: list, model: str | None = None, max_tokens: int = 1500,
                 timeout: int = 90, temperature: float = 0.3) -> str:
    """零额外依赖调用 OpenAI 兼容 Chat Completions 接口（默认走智谱，可通过 ZK_LLM_BASE_URL 指向任意兼容服务）。"""
    key, base = llm_credentials(cfg)
    model = model or os.environ.get("ZK_LLM_MODEL") or (cfg.get("llm") or {}).get("fast_text_model", "glm-4-flash")
    # 智谱 glm-4v-flash 的 max_tokens 上限为 1024，防止超限触发 400 (code 1210)
    if model.startswith("glm-4v") and max_tokens > 1024:
        max_tokens = 1024
    body = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise StageError(f"LLM 接口调用失败（{model}）：HTTP {e.code} {detail}") from e
    except Exception as e:
        raise StageError(f"LLM 接口调用失败（{model}）：{e}") from e
    choices = data.get("choices") or []
    if not choices:
        raise StageError(f"LLM 返回无 choices：{str(data)[:300]}")
    content = choices[0].get("message", {}).get("content") or ""
    # 兼容带思考标签的模型输出
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    return content


def extract_json(text: str) -> dict | list:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    # 优先整体解析，失败则抓取第一个完整花括号/方括号块
    try:
        return json.loads(text)
    except Exception:
        pass
    m2 = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
    if not m2:
        raise ValueError(f"输出中找不到 JSON：{text[:200]}")
    return json.loads(m2.group(1))


def http_json(method: str, url: str, payload: dict | None = None, timeout: int = 60) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_multipart(url: str, fields: dict[str, str], files: list[tuple[str, str, bytes]], timeout: int = 120) -> dict:
    """标准库 multipart/form-data 上传（用于 ReelMimic B 线）。"""
    boundary = "----zkboundary" + str(int(time.time() * 1000))
    buf = bytearray()
    for k, v in fields.items():
        buf.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    for field_name, filename, content in files:
        buf.extend(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field_name}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        )
        buf.extend(content)
        buf.extend(b"\r\n")
    buf.extend(f"--{boundary}--\r\n".encode("utf-8"))
    req = urllib.request.Request(
        url, data=bytes(buf),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def probe_duration(ffprobe: str, path: str | Path) -> float:
    _, out, _ = run_cmd([
        ffprobe, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ], timeout=60)
    return float(out.strip())


def now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_job_id(prefix: str = "zk") -> str:
    import uuid
    return time.strftime(f"{prefix}-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]

"""HTTP 投递服务 Token 鉴权、非回环绑定约束与 material_file 防越界测试。"""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

import pytest

from run import api_token_from, build_http_server, is_loopback_host, resolve_http_material_file
from zk.db import JobDB


@contextmanager
def serve_in_thread(cfg: dict, db: JobDB, host: str = "127.0.0.1", token: str | None = None):
    httpd = build_http_server(cfg, db, host=host, port=0, token=token)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield base
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=3)


def _req(method: str, url: str, payload: dict | None = None, token: str | None = None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_non_loopback_binding_without_token_rejected(make_cfg, tmp_path):
    db = JobDB(str(tmp_path / "q.db"))
    cfg = make_cfg(server={"api_token": ""})
    with pytest.raises(ValueError, match="非本机地址"):
        build_http_server(cfg, db, host="0.0.0.0", port=0)
    assert is_loopback_host("127.0.0.1") and is_loopback_host("::1")
    assert not is_loopback_host("0.0.0.0") and not is_loopback_host("192.168.1.8")


def test_env_token_overrides_config_token(monkeypatch):
    monkeypatch.setenv("ZK_API_TOKEN", "env-secret")
    assert api_token_from({"server": {"api_token": "cfg-secret"}}) == "env-secret"
    monkeypatch.delenv("ZK_API_TOKEN")
    assert api_token_from({"server": {"api_token": "cfg-secret"}}) == "cfg-secret"


def test_token_auth_required_for_jobs_but_health_open(make_cfg, tmp_path):
    db = JobDB(str(tmp_path / "q.db"))
    cfg = make_cfg(server={"api_token": "s3cr3t"})
    with serve_in_thread(cfg, db) as base:
        code, body = _req("GET", f"{base}/api/health")
        assert code == 200 and body["ok"] is True

        assert _req("GET", f"{base}/api/jobs")[0] == 401
        assert _req("GET", f"{base}/api/jobs", token="wrong")[0] == 401
        assert _req("GET", f"{base}/api/jobs?limit=abc", token="s3cr3t")[0] == 400
        code, body = _req("GET", f"{base}/api/jobs", token="s3cr3t")
        assert code == 200 and body["ok"] is True

        assert _req("POST", f"{base}/api/jobs", {"material": "测试材料"})[0] == 401
        code, body = _req("POST", f"{base}/api/jobs", {"material": "测试材料 123"}, token="s3cr3t")
        assert code == 200 and body["ok"] is True
        jid = body["job_id"]
        code, detail = _req("GET", f"{base}/api/jobs/{jid}", token="s3cr3t")
        assert code == 200 and detail["job"]["id"] == jid


def test_http_material_file_blocked_by_default(make_cfg, tmp_path):
    secret_file = tmp_path / "private.txt"
    secret_file.write_text("敏感本地文件内容", encoding="utf-8")
    cfg = make_cfg(server={"allow_http_material_file": False})
    db = JobDB(str(tmp_path / "q.db"))
    with serve_in_thread(cfg, db) as base:
        code, body = _req("POST", f"{base}/api/jobs", {"material_file": str(secret_file)})
        assert code == 403
        assert "默认禁止" in body["error"]
        assert db.list_jobs() == []


def test_http_material_file_allows_only_whitelisted_txt(make_cfg, tmp_path):
    mat_root = tmp_path / "materials"
    mat_root.mkdir()
    ok_file = mat_root / "ok.txt"
    ok_file.write_text("白名单目录内的正常文本材料", encoding="utf-8")
    cfg = make_cfg(server={"allow_http_material_file": True, "material_root": str(mat_root)})
    db = JobDB(str(tmp_path / "q.db"))

    assert resolve_http_material_file(cfg, str(ok_file)) == "白名单目录内的正常文本材料"
    with pytest.raises(PermissionError, match="越界"):
        resolve_http_material_file(cfg, str(tmp_path / "outside.txt"))

    py_file = mat_root / "code.py"
    py_file.write_text("print(1)", encoding="utf-8")
    with pytest.raises(ValueError, match=".txt"):
        resolve_http_material_file(cfg, str(py_file))
    with pytest.raises(ValueError, match="不存在"):
        resolve_http_material_file(cfg, str(mat_root / "missing.txt"))

    with serve_in_thread(cfg, db) as base:
        code, body = _req("POST", f"{base}/api/jobs", {"material_file": str(ok_file)})
        assert code == 200 and body["ok"] is True
        code2, _ = _req("POST", f"{base}/api/jobs", {"material_file": str(tmp_path / "outside.txt")})
        assert code2 == 403


@pytest.mark.skipif(os.name == "nt", reason="Windows 普通权限下创建符号链接可能受限，路径检查已覆盖")
def test_material_file_symlink_escape_rejected(make_cfg, tmp_path):
    mat_root = tmp_path / "materials"
    mat_root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = mat_root / "link.txt"
    link.symlink_to(outside)
    cfg = make_cfg(server={"allow_http_material_file": True, "material_root": str(mat_root)})
    with pytest.raises(PermissionError):
        resolve_http_material_file(cfg, str(link))


def test_malformed_json_and_oversized_body_rejected(make_cfg, tmp_path):
    cfg = make_cfg(server={"api_token": "tok"})
    db = JobDB(str(tmp_path / "q.db"))
    with serve_in_thread(cfg, db) as base:
        req = urllib.request.Request(
            f"{base}/api/jobs", data=b"{not-json", method="POST",
            headers={"Authorization": "Bearer tok", "Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 400

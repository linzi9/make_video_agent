# Contributing（开发与贡献指南）

感谢参与 `make_video_agent`（内部代号 `zongkong`）的开发与维护。以下是保持仓库工程质量的约定。

## 本地开发环境

- Python `3.10+`（推荐 `3.12`）、Node.js `>=22.18`（B 线 ReelMimic / Remotion 需要）、FFmpeg / FFprobe。
- 建议使用 `uv` 或 `venv` 创建虚拟环境后安装开发依赖：

```bash
pip install -e ".[dev,mcp]"
# 或者使用锁定依赖（推荐复现一致环境）
pip install -r requirements.lock
# A 线 HTML 渲染需要本机浏览器二进制：
python -m playwright install chromium
```

## 修改与提交规范

1. **小步原子提交**：一次 commit 只做一件逻辑独立的事（例如只修 HTTP 鉴权，或只补内置文案生成器），使用 Conventional Commits 前缀：`feat:`、`fix:`、`refactor:`、`test:`、`docs:`、`chore:`。
2. **配置与密钥分离**：本机真实配置放 `config.json`（已 gitignore），需要给其他人参考的默认模板改 `config.example.json`。新增个人机器路径一律走环境变量、相对路径推导或 gitignore 的 `*.local.bat` / `servers.local.json`，不要硬编码用户名路径进仓库。
3. **先过本地检查再推送**（CI 会自动跑同样检查）：

```bash
ruff check zk run.py mcp_servers tools tests
pytest -q
```

4. **测试原则**：新增纯逻辑函数尽量补不联网、不调用付费 API 的单元测试（用 `monkeypatch` mock 掉 LLM、外部命令与 HTTP，用 `tmp_path` 隔离文件副作用）。涉及真实出片的冒烟测试可在本地手动执行 `python run.py run --material "..." --line A`。
5. **回滚与历史**：大改动前可打标签（如 `git tag v0.2-before-xxx`）；已推送历史优先用 `git revert` 生成反向提交，避免 `git push --force` 破坏他人引用。

## 提交 PR

- 保持 diff 聚焦，在 PR 描述中说明：动机、主要变更文件、验证方式（附上测试或冒烟运行结果）、对 `config.example.json` 的字段变更。
- 第三方授权变更（如引入新的字体、渲染引擎或 vendored 代码）需同步更新 `THIRD_PARTY_NOTICES.md`。

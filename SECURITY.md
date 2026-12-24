# Security Policy（安全说明与漏洞报告）

## 当前安全基线

本项目从工程层面默认遵循以下安全约束：

1. **HTTP 投递服务默认仅监听本机回环（`127.0.0.1`）**。若绑定到非回环地址（如 `0.0.0.0` 或局域网 IP），必须设置 `ZK_API_TOKEN`（环境变量）或 `server.api_token`（`config.json`），否则服务会**拒绝启动**。
2. **Token 鉴权**：开启 `ZK_API_TOKEN` 后，除 `/api/health` 外的 `/api/*` 请求均需携带请求头 `Authorization: Bearer <token>`（使用常量时间比较防时序侧信道）。公网或跨机部署请配合 HTTPS 反向代理或 SSH 隧道，避免 Token 明文传输。
3. **禁止任意文件读取**：HTTP 接口默认拒绝 `material_file` 参数（403），防止远端读取宿主机任意文件。如确需开启，须显式设置 `server.allow_http_material_file=true` 和 `server.material_root` 白名单目录，且仅允许读取该目录下不超过 2 MB 的 `.txt` / `.md` 文件。本地 CLI 的 `--material-file` 不经过此接口，保持原有行为。
4. **密钥不入库**：`config.json`、`.env`、`secrets.json` 及 `*.local.bat` / `servers.local.json` 均已写入 `.gitignore`。请勿将真实 API Key 硬编码进代码或提交到 issue/PR。
5. **第三方 LLM Agent 权限提示**：B 线 ReelMimic 以自动模式调用外部编码智能体（如豆包 CLI）时，部分智能体默认带高权限绕过参数（例如 `--dangerously-bypass-approvals-and-sandbox`）。请只在可信材料与可信网络环境下运行 B 线，避免把来源不明的网页文本直接作为高权限 shell 指令执行，并为运行用户配置最小文件系统权限。

## 报告安全问题

请通过 GitHub 仓库的 **Security → Report a vulnerability** 提交私密安全报告，或联系仓库所有者。请勿在公开 issue 中直接披露未修复的漏洞利用细节、密钥或敏感路径。

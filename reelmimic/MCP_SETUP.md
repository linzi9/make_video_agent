# zongkong MCP 服务器与技能配置说明（已配给复制份 ReelMimic）

本目录提供 5 个本地 MCP 服务的统一注册表与调用桥，已全部实测握手（tools/list）与真实工具调用通过。

| MCP 名称 | 来源 | 工具数 | 命令 / 脚本 | 对应技能（复制份 `.claude/skills/` 下） |
|---|---|---|---|---|
| `photocraft` | **官方已有 MCP（直接复用，未重写）** | 20 | `PhotoCraft/photocraft-cli.exe mcp` | `photocraft`（本次新写） |
| `vectorcraft` | **官方已有 MCP（直接复用，未重写）** | 34 | `VectorCraft/vectorcraft-cli.exe mcp` | `vectorcraft`（本次新写） |
| `effectcraft` | **官方已有 MCP（直接复用，未重写）** | 27 | `EffectCraft/effectcraft-cli.exe mcp` | `effectcraft`（本次新写） |
| `remotion` | **本次自研本地工具型 MCP** | 4 | `mcp_servers/remotion_mcp.py`（包装本地 `remotion-project` 的 Remotion 4.0.550 CLI） | `remotion-local-mcp`（本次新写）+ 从 `remotion-project` 拷入的 14 个官方 `remotion-*` 技能（含 `remotion-best-practices`） |
| `hyperframes` | **本次自研本地工具型 MCP** | 6 | `mcp_servers/hyperframes_mcp.py`（包装本地已装的 `hyperframes@0.8.80` / `0.10.65`） | `hyperframes-mcp`（本次新写，不覆盖）+ 复制份自带的官方 `hyperframes`、`hyperframes-core`、`hyperframes-cli` 等技能 |

> 关于 GitHub 源码部署：
> - **Remotion**：已把 GitHub 源码做 blobless 稀疏克隆到 `yingshihouqi/remotion`（检出 `packages/cli packages/core docs`），完整可运行工程部署在 `yingshihouqi/remotion-project`（含 `node_modules`，可直接 render/still）。
> - **HyperFrames**：官方 GitHub 为 `heygen-com/hyperframes`，直连整仓 zip（约 130 MB）因当前网络仅约 23 KB/s 多次超时，改用官方发布的 **npm 运行包本地部署**：`yingshihouqi/hyperframes-runtime`（`0.10.65`）与 `yingshihouqi/hyperframes-runtime-088`（`0.8.80`，与 b8wu2 成片和 `hf_frames.py` 完全同款），离线可直接 `snapshot` / `render`，绝不走 `npx` 联网下载版本。

## 已写入复制份的配置
- `zongkong/reelmimic/.mcp.json`：标准 MCP 配置（Claude Code 在项目目录会自动加载；也可导入任何支持标准 `mcpServers` JSON 的宿主）。
- `zongkong/reelmimic/.claude/skills/` 与 `.agents/skills/`：已放入 5 个新技能与全部官方技能。

## 在豆包 CLI 智能体中调用 MCP 的方式
本地发布的豆包 CLI 不支持 `--mcp-config`（该选项仅限开发构建）。为保证复制份里的豆包 agent 在 Bash 工具中也能稳定调用 MCP，所有新技能都写明了用 `call_mcp.py` 桥接调用（走 MCP 官方 Python SDK 的 STDIO 握手，等同真实调用 MCP 工具）：

```powershell
$py = "C:\Users\MECHREVO\Desktop\yingshihouqi\ai-copywriter-agent\.venv\Scripts\python.exe"
$caller = "C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong\mcp_servers\call_mcp.py"

# 1. 列出某 MCP 的全部工具与 JSON 参数说明
& $py $caller --server photocraft --list-tools

# 2. 调用某个工具（--args 传 JSON 对象）
& $py $caller --server hyperframes --tool hf_snapshot --args '{"project_dir":"C:/.../build","at":"1,5,12"}'
& $py $caller --server remotion --tool remotion_still --args '{"composition_id":"Demo","output_path":"C:/tmp/a.png","frame":30}'
```

## 实测中踩掉的关键坑（已在代码里永久修好）
1. **HF CLI 子进程继承 MCP 管道 `stdin` 导致永久卡死**：`hyperframes_mcp.py` 与 `remotion_mcp.py` 的子进程统一传 `stdin=subprocess.DEVNULL`，截图从超时降到 **7 秒**。
2. **HF 默认尝试联网下载 `chrome-headless-shell`（国内慢网卡死）**：已设环境变量 `PRODUCER_HEADLESS_SHELL_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe` 指向本机已装 Chrome，写入 `hyperframes_mcp.py`、`env.ts` 与 `start-zk-fast.bat`。
3. **HF 0.8.80 的 `experimental-fast-capture`（`drawElement` 抓帧）在桌面版 Chrome 报 `DrawElementImage requires the canvas to have the content=drawable attribute`**：已强制 `--experimental-fast-capture=false` 与 `PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false`（回退为稳定 screenshot 抓帧，4 秒 1080p 测试片 29 秒渲染完成，ffprobe 验证 1920×1080 / 30fps 通过）。

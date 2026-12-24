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
$py = "<你的同级工作目录>\ai-copywriter-agent\.venv\Scripts\python.exe"
$caller = "<你的同级工作目录>\zongkong\mcp_servers\call_mcp.py"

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

## B 线内嵌五工具协同（当前默认：`visuals.line = "B"` 且 `visuals.reelmimic_multitool = true`）
默认路线保留 ReelMimic 原生“风格拆解（`analysis/route.json` 写 `tool_routing` + `STYLE.md`）→ 企划（`plan.json` 写 `tool_plan` 与 `shots[].tools`）→ 建置 → 组装”思考机制，并在流程内部落地五个 MCP：
1. **提示词与技能**：`reelmimic/app/server/prompts.ts` 在 `REELMIMIC_MULTITOOL=1` 时向 style/plan/setup/build_chunk/fix_chunk/assemble 注入五工具分工与防频闪硬规则；技能文档位于 `reelmimic/.claude/skills/multi-tool-collab/SKILL.md`（另同步 `.agents/skills`）。
2. **建置准备执行桥**：`production.ts` 在 `setup` 后调用 `collabBridge.ts` → `python mcp_servers/reelmimic_collab.py prepare --project <项目>`，按导演的 `tool_plan` 经 `session_client` 持久 MCP 会话真实调用 PhotoCraft（精修配图）、VectorCraft（矢量徽章 PNG/SVG）、EffectCraft（首尾 alpha=0 的双斜向柔光束透明序列，峰值不透明度 22%/16%）与 Remotion（`ZKCollab` 镜头段 MP4），写入 `build/collab_tool_manifest.json` 和 `build/COLLAB_ASSETS.md`。
3. **组装桥**：组装阶段导演把 HyperFrames 主基底渲染到 `out/hf_base.mp4`（不再直接出 `out/video.mp4`）；桥脚本 `assemble` 子命令幂等地按页边界帧号切拼 Remotion 段，并用 PTS 偏移叠加 EffectCraft 柔光序列生成 `out/video.mp4`（libx264 / crf18 / 30fps），同时写 `out/collab_report.json`。agent 组装回合若未完成，服务端会用已有基底兜底拼装。
4. **防频闪**：所有引擎（HF HTML 提示词约束 + `ZKCollab.tsx`）切镜首帧标题/要点/数字/配图/徽章一律 `opacity:1`，禁止整组 `fromTo opacity:0` 慢淡入与数字从 0 计数滚动；EffectCraft 弃用高不透明突入彩带，改为首尾 0 透明度平滑呼吸柔光。
5. **服务拉起与环境**：`start-zk-fast.bat`（默认 `REELMIMIC_MULTITOOL=1`）与 `start-zk-fast.local.bat`（本机 `PYTHON`/`MCP_PYTHON`/`FFMPEG_DIR`）注入正确 Python；`reelmimic_client.py` 通过 `/api/collab/capabilities` 探测旧进程并自动重启。

## C 线（旧外部预编排兼容线，非默认）
旧 C 线由 `zk/collab_visuals.py` 在总控 Python 进程内直接驱动 5 个 MCP 并用 FFmpeg 拼装，绕过了 ReelMimic 思考链，仅保留兼容：
- **PhotoCraft**：`--headless --automation-read-root/--automation-write-root`（`call_mcp.py` / `session_client.py` 会自动补齐，默认根为 `zongkong`）+ 正斜杠路径，同一持久会话内 `doc_open → command_batch（调色/锐化）→ doc_export`；
- **VectorCraft**：绘制矢量徽章/星标 → `command_run` 执行 `artboard.fitToArt` 紧边 → `export` 透明 PNG（scale=2）+ 轮廓化 SVG（`outlineText=true`）；
- **EffectCraft**：`execute_command comp.new`（`open:true` 确保激活当前合成）→ `run_script` 在 `app.project.activeItem` 上做纯色图层关键帧（中文文字层在该引擎有字距重叠，因此只画几何色条/扫光/方块）→ `render_frame`（`transparent:true, max_side:0`）批量导出 RGBA PNG 序列；
- **Remotion**：`ZKCollab` 组件（位于 `remotion-project/src/ZKCollab.tsx`）按精确 `frames` 渲染数据动效 MP4；`remotion_mcp.py` 支持 `public_dir`（只拷贝该镜头素材，避免每次复制默认 ~450MB `public`）且中文 `props` 自动写临时 JSON 以 `--props=<路径>` 传给 CLI；
- **HyperFrames**：本地 `0.8.80` 主时间轴工程（嵌入 PhotoCraft 精修图与 VectorCraft 徽章），先 `hf_lint` 后 `hf_render`；
- 最终 FFmpeg 按 `trim=start_frame:...` 精确帧号切片拼接 Remotion 段与 HF 基底，并用帧号 `between(n,...)` 叠加 EffectCraft RGBA 序列。产出 `05_visuals/collab/tool_collab_report.json`（含每个 MCP 调用次数、各工具成功状态、`all_five_tools_contributed` 标志与 `SKILL.md` SHA256）。下游 `s6_render` 继续走 B 线分支混入锁定配音、原创 BGM 与 ASS 硬字幕。

## `call_mcp.py` 批量模式（修复跨进程丢 Craft 文档）
单次 `call_mcp.py --tool` 每次会新起 MCP 进程，Craft 文档状态随进程退出丢失。现支持 `--batch` 与 `--args-file`：

```powershell
# steps.json 内可省略 server（由 --server 指定），同一 server 的连续步骤在同一个 MCP 会话内执行
& $py $caller --server photocraft --batch steps.json

# 复杂参数从文件读（UTF-8）
& $py $caller --server photocraft --tool doc_open --args-file args.json
```
`mcp_servers/session_client.py` 提供 `run_in_session` 供 Python 代码在单个持久 MCP 会话中执行完整 async 工作流（并设置 `read_timeout_seconds=3600` 支持长渲染）。

---
name: remotion-local-mcp
description: 本地 Remotion MCP 调用：查询合成 ID、渲染指定帧定帧（PNG）与渲染 MP4 成片（离线调用本地 remotion-project 的 Remotion 4.0.550，无需联网）。写 Remotion/React 代码前先配合 remotion-best-practices 技能。
---

# remotion-local-mcp

本技能对应本地 MCP（服务器名 `remotion`，脚本位于总控目录 `mcp_servers/remotion_mcp.py`，工程目录由环境变量 `REMOTION_BASE` 指定）。
官方 Remotion 14 个创作规范技能（`remotion-best-practices` 等）也已放入本项目 `.claude/skills/`，写 Remotion React 组件时**先读 `remotion-best-practices` 技能**遵守动画与延迟规则。

## 工具一览
- `remotion_info()`：检查本地 Remotion 版本与入口文件（默认入口 `<项目>/src/index.ts`）。
- `remotion_compositions(entry_point="", props=null)`：列出工程可用的 composition ID、时长、宽高、fps。
- `remotion_still(composition_id="...", output_path="C:/.../frame.png", entry_point="", frame=0, props=null, scale=1.0)`：渲染单帧 PNG 做定帧审查（**定稿前先 still 抽 3 个时间点检查版式，再 render 成片，避免盲目整片渲染返工**）。
- `remotion_render(composition_id="...", output_path="C:/.../out.mp4", entry_point="", props=null, codec="h264", crf=18, concurrency=4, frames="")`：渲染 MP4（可用 `frames="0-150"` 只渲局部验证），返回结果自带 ffprobe 规格信息。

## 两种调用方式（任选其一，豆包 CLI 环境下方式 B 百分百可用）
- **方式 A（原生 MCP 客户端，如 Claude Code / 已导入豆包桌面的连接器）**：复制份根目录 `.mcp.json` 已注册 `photocraft`、`vectorcraft`、`effectcraft`、`remotion`、`hyperframes` 五个服务器，客户端直接以工具调用。
- **方式 B（任何带终端/Bash 的智能体通用调用桥，推荐豆包 CLI 使用）**：用 Python 运行 `call_mcp.py`。
  - 脚本路径：总控仓库根目录下的 `mcp_servers/call_mcp.py`。若环境变量 `ZONGKONG_ROOT` 存在，完整路径为 `<ZONGKONG_ROOT>/mcp_servers/call_mcp.py`；也可从 ReelMimic 根目录用 `../mcp_servers/call_mcp.py`（先转成绝对路径）。
  - 解释器：优先用环境变量 `MCP_PYTHON`（需已安装 `mcp` 包）；未设置时若系统 Python 已装 `mcp`（`pip install "mcp>=1.12,<2"`）则直接用 `python`。
  ```bash
  "<MCP_PYTHON或python>" "<ZONGKONG_ROOT>/mcp_servers/call_mcp.py" --server <photocraft|vectorcraft|effectcraft|remotion|hyperframes> --tool <工具名> --args '<JSON 参数对象>'
  ```
  首次不确定工具参数时先执行 `--list-tools` 查看 inputSchema（Windows PowerShell 注意双引号转义，或把 `--args` 写成 JSON 文件再读入后传入）。所有路径参数用**绝对路径**。

## 实测修正与批量会话规范（2026-12-24，必读）

通用规则（覆盖上面旧的逐条 `--tool` 示例中的陷阱）：
- **路径一律用正斜杠 `/`**：PhotoCraft 等 MCP 会拒绝反斜杠路径（`alternate separators are not allowed`）。
- **状态型 Craft 绝不能分进程逐条调 `call_mcp.py --tool`**：每次单工具调用都会新起 MCP 进程并退出，文档/工程状态随之清空（实测第二条进程 `doc_inspect` 返回 `document: null`）。必须改用 `--batch`，同一 server 的连续步骤会在**同一个持久 MCP 会话**里顺序执行。
- 批量文件写法（UTF-8 保存为 `steps.json`，避免 PowerShell 引号转义）：
  ```bash
  python "<ZONGKONG_ROOT>/mcp_servers/call_mcp.py" --batch "<ZONGKONG_ROOT>/.../steps.json"
  ```
- 单工具复杂参数可用 `--args-file params.json` 传参（避免 Windows 命令行 JSON 转义失败）。

### Remotion MCP 新参数（2026-12-24 更新）
- `remotion_render` / `remotion_still` / `remotion_compositions` 新增 `public_dir`（可选）：指定本次渲染专用的素材目录（里面放该镜头要用的图片/徽章副本），避免默认每次复制整个 ~450MB 的 `public` 目录。
- 复杂中文 `props` 已由服务端自动写入临时 JSON 文件并以 `--props=<路径>` 传给 CLI，彻底规避 Windows `cmd.exe` 引号截断问题。
- 协同画面默认复用 `remotion-project` 中的 `ZKCollab` 合成（在 `src/Root.tsx` 注册）：传 `props.pages`（每页含 `heading/stat/unit/points/frames/imageFile/badgeFile`，`frames` 之和精确控制总帧数）即可批量渲染数据动效段。
- 批量独立渲染任务通过 `--batch` 串行调度或各自单工具调用均可（Remotion 单次渲染本身无跨步骤内存状态）。

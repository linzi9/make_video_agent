---
name: hyperframes-mcp
description: 本地 HyperFrames MCP 调用：用本地已安装的 HyperFrames（0.8.80 / 0.10.65）做工程 lint/check 校验、多时间点截图（snapshot）与离线 MP4 渲染。与官方 hyperframes / hyperframes-core 技能配合使用。
---

# hyperframes-mcp

本技能对应本地 MCP（服务器名 `hyperframes`，脚本位于总控目录 `mcp_servers/hyperframes_mcp.py`），直接调用本地 `node hyperframes.mjs`（路径由环境变量 `HYPERFRAMES_088_BIN` 或同级 `hyperframes-runtime-088` 目录提供），**绝不通过 npx 联网下载版本**。
创作 HTML/GSAP 合成前请先阅读官方 `hyperframes` 与 `hyperframes-core` 技能（本项目 `.claude/skills/` 已自带）。

## 工具一览
- `hf_doctor(version="0.8.80")`：检查运行环境依赖。`version` 可填 `"0.8.80"`（项目默认，与 hf_frames.py 缓存兼容）或 `"0.10.65"`。
- `hf_lint(project_dir="C:/.../build")` / `hf_check(project_dir="C:/.../build")`：渲染前快速静态/运行时检查，提前发现时间轴与语法错误。
- `hf_compositions(project_dir="C:/.../build")`：列出子合成信息。
- `hf_snapshot(project_dir="C:/.../build", at="0,2.5,8.0", output_dir="C:/.../out/check/snap")`：按逗号分隔秒数批量截全分辨率 PNG（自动加 `--no-end --describe=false`，不会把 Gemini 描述当依赖），返回 PNG 路径列表，直接用 Read 打开检查。
- `hf_render(project_dir="C:/.../build", output_path="C:/.../out/video.mp4", fps=30, quality="delivery", workers=0)`：离线渲染 MP4 并用 ffprobe 回读时长/分辨率/fps。

## 提示
- 大量时间点截图或需要裁切/联络表时，本仓库内置 `python .claude/skills/video-clone/scripts/hf_frames.py` 更省资源（带全局并发锁与磁盘缓存）。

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

### HyperFrames 子合成硬性格式（本地 0.8.80 `hf_lint` 实测）
- 根页面 `index.html` 必须注册 `window.__timelines["main"]`（`gsap.timeline({paused:true})` 且 `tl.to({}, {duration: total}, 0)`），并加载本地 `<script src="assets/gsap.min.js"></script>`；若不注册则必须加 `data-no-timeline`（否则 producer 空等 45 秒超时）。
- 子合成文件 `<template>` 内根元素必须自带属性：`<div id="S1-root" data-composition-id="S1" data-width="1920" data-height="1080">`，且注册 `window.__timelines['S1'] = tl`；缺 `data-composition-id` 或宽高会被 pre-flight 拒绝渲染。
- 时间轴槽位元素加稳定 `id`（如 `id="slot-S1"`），`data-start`/`data-duration` 与 `timeline.json` 对齐；所有动画必须通过 `window.__timelines` 可寻址（seek-safe），禁止依赖实时时钟或随机数。

---
name: remotion-local-mcp
description: 本地 Remotion MCP 调用：查询合成 ID、渲染指定帧定帧（PNG）与渲染 MP4 成片（离线调用本地 remotion-project 的 Remotion 4.0.550，无需联网）。写 Remotion/React 代码前先配合 remotion-best-practices 技能。
---

# remotion-local-mcp

本技能对应自研本地 MCP（服务器名 `remotion`，脚本 `C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong\mcp_servers\remotion_mcp.py`，默认工程目录 `C:\Users\MECHREVO\Desktop\yingshihouqi\remotion-project`）。
官方 Remotion 14 个创作规范技能（`remotion-best-practices` 等）也已放入本项目 `.claude/skills/`，写 Remotion React 组件时**先读 `remotion-best-practices` 技能**遵守动画与延迟规则。

## 工具一览
- `remotion_info()`：检查本地 Remotion 版本与入口文件（默认入口 `<项目>/src/index.ts`）。
- `remotion_compositions(entry_point="", props=null)`：列出工程可用的 composition ID、时长、宽高、fps。
- `remotion_still(composition_id="...", output_path="C:/.../frame.png", entry_point="", frame=0, props=null, scale=1.0)`：渲染单帧 PNG 做定帧审查（**定稿前先 still 抽 3 个时间点检查版式，再 render 成片，避免盲目整片渲染返工**）。
- `remotion_render(composition_id="...", output_path="C:/.../out.mp4", entry_point="", props=null, codec="h264", crf=18, concurrency=4, frames="")`：渲染 MP4（可用 `frames="0-150"` 只渲局部验证），返回结果自带 ffprobe 规格信息。

## 两种调用方式（任选其一，豆包 CLI 环境下方式 B 百分百可用）
- **方式 A（原生 MCP 客户端，如 Claude Code / 已导入豆包桌面的连接器）**：复制份根目录 `.mcp.json` 已注册 `photocraft`、`vectorcraft`、`effectcraft`、`remotion`、`hyperframes` 五个服务器，客户端直接以工具调用。
- **方式 B（任何带终端/Bash 的智能体通用调用桥，推荐豆包 CLI 使用）**：用 Python 运行 `call_mcp.py`（位于 `C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong\mcp_servers\call_mcp.py`，解释器用 `C:\Users\MECHREVO\Desktop\yingshihouqi\ai-copywriter-agent\.venv\Scripts\python.exe`）：
  ```bash
  "C:\Users\MECHREVO\Desktop\yingshihouqi\ai-copywriter-agent\.venv\Scripts\python.exe" "C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong\mcp_servers\call_mcp.py" --server <photocraft|vectorcraft|effectcraft|remotion|hyperframes> --tool <工具名> --args '<JSON 参数对象>'
  ```
  首次不确定工具参数时先执行 `--list-tools` 查看 inputSchema（Windows PowerShell 注意双引号转义，或把 `--args` 写成 JSON 文件再读入后传入）。所有路径参数用**绝对路径**。


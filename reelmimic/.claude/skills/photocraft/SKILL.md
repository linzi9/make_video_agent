---
name: photocraft
description: PhotoCraft 图像精修与合成：用本地 PhotoCraft MCP（20 个工具）做新闻图/配图调色锐化、抠图合成、文字海报排版、图层处理并导出 PNG/JPG/WebP/PSD。当需要处理平面照片素材、制作证据卡片配图或精修视觉资产时使用。
---

# photocraft

官方 MCP 已存在（不重写）：环境变量 `PHOTOCRAFT_BIN` 指向的 `photocraft-cli.exe mcp`（服务器名 `photocraft`；本机路径写在未入库的 `mcp_servers/servers.local.json`）。可后台会话持续打开文档操作。

## 常用工具（已经过 MCP tools/list 实测）
- `command_list(compact=true, filter="...")`：先搜索可用命令 ID（所有 Photoshop 式功能都通过 `command_run` / `command_batch` 驱动）。
- `command_run(id="...", params={...}, wait=true)` 与 `command_batch(steps=[{"id": "...", "params": {...}}, ...], stop_on_error=true)`：执行单条或批量编辑步骤（裁剪、亮度对比、曲线、色相、高斯模糊、锐化、叠加文字层等命令 ID 由 command_list 查得）。
- `doc_new(width=1920, height=1080, ...)` / `doc_open(path="...")` / `doc_place(path="...", fit="contain")`：新建画布、打开图片、置入素材。
- `doc_inspect()` / `render_preview(max_side=1600)` / `doc_export_layers(dir="...")`：检查文档结构、渲染预览、导出图层。
- `doc_export(path="C:/.../out.png", format="png", quality=92)`：导出最终图片（path 必给绝对路径；export 后用 Read 打开图片肉眼检查）。

## 推荐流程
1. `doc_open` 打开目标图（或 `doc_new` 建 1920×1080 画布后 `doc_place` 贴素材）。
2. `command_list(filter="关键词")` 找到所需命令 ID，用 `command_batch` 一次性执行调色/锐化/文字标注步骤（比逐条调快得多）。
3. `render_preview` 或导出后 Read 图片确认无穿帮、文字无乱码，最后 `doc_export` 到镜头资产目录。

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

### PhotoCraft 正确批量配方（同一进程内开图→精修→导出）
`steps.json` 示例：
```json
{"server": "photocraft", "steps": [
  {"tool": "doc_open", "args": {"path": "C:/Users/MECHREVO/Desktop/yingshihouqi/zongkong/.../src.png"}},
  {"tool": "command_batch", "args": {"stop_on_error": false, "steps": [
    {"id": "image.adjustments.brightnessContrast", "params": {"brightness": 10, "contrast": 14}},
    {"id": "filter.sharpen.sharpen", "params": {}}
  ]}},
  {"tool": "doc_export", "args": {"path": "C:/Users/MECHREVO/Desktop/yingshihouqi/zongkong/.../out.png", "format": "png"}}
]}
```
权限根已通过启动参数 `--headless --automation-read-root --automation-write-root` 开启（默认指向 zongkong 目录，`call_mcp.py` 会自动补齐）；导出失败先看路径是否在授权根下及是否用了正斜杠。

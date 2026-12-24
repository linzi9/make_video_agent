---
name: vectorcraft
description: VectorCraft 矢量绘制：用本地 VectorCraft MCP（34 个工具）绘制矢量图标、徽章印章、Logo、箭头路径、数据图表与文字，并导出 SVG/PNG/PDF。当画面需要精致矢量图形、印章徽标、图表或图形图标时使用。
---

# vectorcraft

官方 MCP 已存在（不重写）：环境变量 `VECTORCRAFT_BIN` 指向的 `vectorcraft-cli.exe mcp`（服务器名 `vectorcraft`；本机路径写在未入库的 `mcp_servers/servers.local.json`）。

## 常用工具（已经过 MCP tools/list 实测）
- `draw_shape(shape="rect|ellipse|polygon|...", x=..., y=..., width=..., height=..., fill="#...", stroke="#...", strokeWidth=...)`（先 `command_list`/`list_commands` 或参考 schema 传具体参数）：画基础矢量形状。
- `draw_path(d="M ... L ... Z", fill="none", stroke="#F26039", strokeWidth=6, closed=false)`：按 SVG path `d` 语法画任意路径/线条/箭头。
- `add_text(text="...", size=48, font="Noto Sans SC", color="#1C2333")`：添加矢量文字（中文务必指定系统已装黑体字体）。
- `create_graph(x=..., y=..., width=..., height=..., type="bar", ...)`：直接生成柱状图/数据图表矢量对象。
- `set_paint` / `transform(dx, dy, rotate, scale)` / `pathfinder(operation="unite|subtract|...")`：改色、移动旋转缩放、布尔运算。
- `export(path="C:/.../badge.svg", format="svg|png", scale=2)` 与 `screenshot(path="...", scale=1)`：导出矢量文件或预览 PNG。

## 建议
做印章/徽标/流程图时优先用 `draw_path` + `draw_shape` + `add_text` 组合导出 SVG/PNG，再放进 HyperFrames 的 `assets/` 目录引用（SVG 在 HTML 中无损缩放，效果极佳）。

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

### VectorCraft 正确批量配方（绘制→紧边→透明导出）
`steps.json` 示例（每次独立绘制一枚徽章时最干净；若画多枚请分批运行或新建画板，避免旧图形留在同一画板）：
```json
{"server": "vectorcraft", "steps": [
  {"tool": "draw_shape", "args": {"shape": "rectangle", "x": 8, "y": 10, "width": 340, "height": 94, "radius": 20, "fill": "#F26039", "stroke": "none"}},
  {"tool": "add_text", "args": {"text": "核心突破", "x": 40, "y": 76, "size": 48, "font": "Noto Sans SC", "color": "#FFFFFF"}},
  {"tool": "command_run", "args": {"id": "artboard.fitToArt", "params": {}}},
  {"tool": "export", "args": {"path": "C:/Users/MECHREVO/Desktop/yingshihouqi/zongkong/.../badge.png", "format": "png", "scale": 2, "options": {"useArtboards": true}}},
  {"tool": "export", "args": {"path": "C:/Users/MECHREVO/Desktop/yingshihouqi/zongkong/.../badge.svg", "format": "svg", "outlineText": true}}
]}
```
`command_run` 执行 `artboard.fitToArt` 会把画板裁到内容紧边，配合 `scale:2` 导出透明高清 PNG；SVG 传 `outlineText: true` 可转成轮廓避免字体缺失。

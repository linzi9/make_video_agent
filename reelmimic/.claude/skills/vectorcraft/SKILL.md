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


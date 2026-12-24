---
name: effectcraft
description: EffectCraft 合成动效：用本地 EffectCraft MCP（27 个工具）驱动 AE 类合成工程（图层、表达式、关键帧、内置特效）并批量执行脚本与导出预览帧。当需要复杂合成动效、关键帧曲线或 AE 式特效时使用。
---

# effectcraft

官方 MCP 已存在（不重写）：环境变量 `EFFECTCRAFT_BIN` 指向的 `effectcraft-cli.exe mcp`（服务器名 `effectcraft`；本机路径写在未入库的 `mcp_servers/servers.local.json`）。

## 常用工具（已经过 MCP tools/list 实测）
- `list_commands(compact=true, filter="...")` / `describe_command(id="...")` / `execute_command(command="..." 或 id="...", params={...})`：查询与执行内部命令（时间轴、合成、图层、导出等）。
- `run_script(code="...", name="...")`：直接运行扩展脚本批量建图层/改属性（复杂动效一次性脚本化最高效）。
- `get_project()` / `get_comp(comp="...")` / `get_layer(comp="...", layer=..., depth=2)`：读取当前工程/合成/图层树结构。
- `set_property(comp="...", layer=..., path="...", value=..., time=...)` / `add_keyframe(comp="...", layer=..., path="...", value=..., time=..., interpolation="bezier")`：设置属性与关键帧。
- `add_effect(comp="...", layer=..., effect="...", values={...})` / `list_effects(compact=true, filter="...")`：添加特效。
- `render_frame(path="C:/.../frame.png", time=1.5, max_side=1920)` / `render_preview(times=[0,1,2], columns=3)`：渲染指定时间点预览帧并核对效果。
- `open_project(path="...")` / `save_project(path="...")`：打开或保存工程文件。

## 建议
用 `render_preview(times=[...])` 多时间点拼图核对动效节奏；导出的透明序列或预览图可放入 HyperFrames 资产目录复用。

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

### EffectCraft 正确批量配方（建合成→关键帧动效→透明帧序列）
- 先用 `execute_command` 调 `comp.new`（参数 `{"name":"FX","width":1920,"height":1080,"frameRate":30,"duration":2.0,"open":true}`）：只调脚本 `addComp` 不会设为当前活动合成，后续 `layer.newSolid` 会报 `no composition is open`。
- `run_script` 操作 `app.project.activeItem` 对纯色 solid 图层做 `position` / `scale` / `opacity` 的 `setValueAtTime` 关键帧定位准确；**中文文字层在该引擎存在字形重叠问题**，中文标题请交给 VectorCraft / HyperFrames / Remotion，EffectCraft 专注几何动效与光效。
- 透明序列用 `render_frame`（参数 `{"path":".../frame_0000.png","time":0.033333,"max_side":0,"transparent":true,"inline":false}`）逐时间点渲染 PNG，再用 FFmpeg 合成带 alpha 的视频或叠加到主画面。

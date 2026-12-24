# 五工具协同（ReelMimic 工作流内嵌 MCP 分工与防频闪规范）

本工作流在 ReelMimic 原生流程（风格拆解 → 企划 → 建置 → 审查 → 组装）中使用五个本地 MCP 协同出画面。五个 MCP 均已在 `../mcp_servers/servers.local.json` 注册，通过桥脚本 `../mcp_servers/call_mcp.py` 调用（工作目录为 repo 根目录 `reelmimic/` 时，路径用 `../mcp_servers/call_mcp.py`）。

## 1. 五个 MCP 各自最擅长什么（分工原则）

| 工具 / MCP server | 职责与优势 | 典型产出 |
|---|---|---|
| **hyperframes**（MCP `hyperframes` / 本地 HF CLI） | 主时间轴编排、信息图版面合成、GSAP 子合成镜头语言 | `build/compositions/*.html`、`build/index.html`、HF 主基底 |
| **remotion**（MCP `remotion`） | 数据冲击、核心数字图表、复杂关键帧的 React 组件镜头段 | 独立镜头段 MP4（本项目 `ZKCollab` 组件） |
| **photocraft**（MCP `photocraft`） | 图片调色、对比度、锐化、裁切精修 | 精修 PNG 配图（供 HTML 与 Remotion 共用） |
| **vectorcraft**（MCP `vectorcraft`） | 矢量徽章、星标印章、分类标签、SVG 图标 | 紧边透明 PNG + 轮廓化 SVG |
| **effectcraft**（MCP `effectcraft`） | AE 式光效、扫光、关键帧几何动效叠加层 | RGBA 透明 PNG 帧序列 |

## 2. 调用铁律（不遵守必失败）

1. **同一会话批量执行**：Craft 是状态型进程，`doc_open` → 编辑 → `doc_export` 必须在同一个 MCP 进程会话内完成。禁止分多条独立的 `call_mcp.py --tool` 命令逐步编辑 Craft 文档！
   - 命令行批量方式（同 server 连续步骤共用同一持久会话）：
     ```bash
     python ../mcp_servers/call_mcp.py --server photocraft --batch steps.json
     ```
     `steps.json` 示例：`[{"tool":"doc_open","args":{"path":"D:/.../in.jpg"}},{"tool":"doc_export","args":{"path":"D:/.../out.png"}}]`
   - 参数复杂时用 `--args-file args.json` 从 UTF-8 文件读入。
2. **路径全部用正斜杠 `/` 绝对路径**：PhotoCraft 拒绝反斜杠 `\` 路径；根目录已默认授予 `zongkong` 内读写权限，所有素材读写放在当前项目目录 `projects/<id>/` 内。
3. **PhotoCraft 推荐精修配方**：
   - `doc_open` `{"path": ".../in.jpg"}`
   - `command_batch` `{"steps":[{"id":"image.adjustments.brightnessContrast","params":{"brightness":8,"contrast":14}},{"id":"filter.sharpen.sharpen","params":{}}],"stop_on_error":false}`
   - `doc_export` `{"path": ".../out.png", "format": "png"}`
4. **VectorCraft 徽章配方**：绘制形状（rectangle radius 20 填充 accent + 白字 Noto Sans SC，或 star 五角星）→ `command_run` `{"id":"artboard.fitToArt","params":{}}` 紧边 → `export` PNG（`scale:2`）与 SVG（`outlineText:true`）。一个画板只画一个徽章，多个徽章分批次/独立会话。
5. **EffectCraft 铁律**：先用 `execute_command` 执行 `comp.new`（`open:true`）激活合成，再用 `run_script` 在 `app.project.activeItem` 上建图层，最后 `render_frame`（`transparent:true`）。EffectCraft 中文文字层有字形重叠问题，**禁止在 EffectCraft 里放中文文字**（文字交给 VectorCraft / HyperFrames / Remotion）。叠加光效必须首尾 `opacity` 为 0、峰值透明度 ≤ 22%，全片最多 1 处高潮使用，禁止铺多段彩色飞带。
6. **Remotion 调用**：`remotion_render` 必传 `composition_id`、`output_path`、`entry_point`，并传 `public_dir`（指向该镜头专用小素材目录，避免复制整个 public）与 dict `props`。本仓已内置防频闪组件 `ZKCollab`（位于总控 `remotion-project/src/ZKCollab.tsx`）。

## 3. 防频闪动效硬规则（所有镜头 HTML 与 Remotion 通用）

观众感知的“频闪”往往不是整屏黑白闪，而是切镜后主要内容从透明慢慢淡入、徽章闪变、数字每次从 0 滚动、或多段叠层突然出现又消失。严格执行：

1. **切镜首帧信息完整在位**：每个镜头 `localT = 0` 时，主标题、正文要点、数据卡、配图、角标徽章的 `opacity` 必须为 `1`（或 `>= 0.95`）。**禁止**对整组主要内容使用 `gsap.fromTo(el, {opacity: 0}, ...)` 慢淡入。
2. **入场动效只做小幅位移/局部强调**：允许 0.2s 内 `translateY(<=12px)` / `translateX(<=14px)` 归位、图片 `scale(1.03 -> 1.0)` 微缩放、底部进度条或下划线推进、局部关键词换色高亮。不得在 `localT = 0.2–1.0s` 期间才逐条弹出正文卡片导致切镜后画面半空。
3. **数字直接显示真实值**：不要每次切页从 `0` 滚到目标数字。可用进度环/高亮条表达增长，数字本身静态清晰显示。
4. **转场干净不闪屏**：镜头之间直接硬切（或 ≤0.15s 的局部色块划场），禁止全屏白闪、全屏黑场淡入淡出作为常规切镜（`peaks.json` 刻意设计的唯一 climax 瞬间除外，且白闪不超过 3 帧）。
5. **字幕安全区**：`y > 820px` 不放标题、数字、卡片或徽章主体，留给总控后期 ASS 硬字幕。

# make_video_agent（zongkong）— 短视频全自动生产总控

> GitHub 仓库名为 **`make_video_agent`**，代码内部与配置里的项目代号沿用 **`zongkong`**，两者指同一个项目。

本项目是一个按 **8 阶段流水线**组织的无人值守短视频生产总控：把热点选题、AI 口播稿、TTS 配音与时间轴、混合素材检索/生成、画面生产（A 线参数化模板 / B 线内置 ReelMimic 智能体）、FFmpeg 混音字幕合成、自动质检（ffprobe + OCR + 视觉大模型）和归档交付串成一条可断点续跑的产线。

- 默认输出：`1920×1080`、`30fps`、横屏 16:9 MP4（含硬字幕、配音、BGM）与完整素材来源清单 `ASSETS.md`。
- 文字生成、卡片要点提炼、AI 插画、VLM 审片默认走**智谱 OpenAI 兼容免费接口**（`glm-4-flash` / `cogview-3-flash` / `glm-4v-flash`），可通过 `.env` 换成其他 OpenAI 兼容模型服务。
- 真实配图检索**优先免 Key、国内可直连**（新闻原图 → 百度/必应 → 可选免费 Pexels Key），不依赖任何需外币卡付费的图库接口。
- 只做视频文件生产与交付（`out/<job_id>/video.mp4`），**不包含自动发布抖音账号**（避免平台风控）。

---

## 目录

- [1. 流水线架构](#1-流水线架构)
- [2. 依赖库清单](#2-依赖库清单)
- [3. 部署环境要求](#3-部署环境要求)
- [4. 外部子项目与可选依赖（重要）](#4-外部子项目与可选依赖重要)
- [5. 从零安装步骤（Windows 详细版）](#5-从零安装步骤windows-详细版)
- [6. 首次运行与验证](#6-首次运行与验证)
- [7. 配置说明（config.json）](#7-配置说明configjson)
- [8. Linux 服务器部署与 systemd](#8-linux-服务器部署与-systemd)
- [9. 常见问题 FAQ](#9-常见问题-faq)
- [10. 版本回滚](#10-版本回滚)

---

## 1. 流水线架构

```text
[1 触发] 命令行 / HTTP API / 定时器 / SQLite 队列投递（主题材料 或 Horizon 热点）
   ▼
[2 热点选题] 解析 Horizon 中文日报 或 调 horizon-mcp 抓取打分，Top N 扇出子任务并去重（s12_trigger_topics.py）
   │   ※ 直接传 --material 主题材料时不依赖 Horizon
   ▼
[3 口播稿] ai-copywriter-agent（CLI 或 MCP 生成口播稿）→ 汉字字数校验/LLM 微调 → 锁定 script.txt + sha256（s3_script.py）
   ▼
[4 配音与时间轴] edge-tts 并发配音（WordBoundary 词边界）→ timeline.json + ASS 圆角字幕 + voice_full.wav（s4_tts.py）
   ▼
[4b 混合素材] AI 插画（CogView）+ 真实网络图（新闻原图 / 百度 / 必应 / 可选 Pexels）同片混排，失败跨类型回退（hybrid_material.py）
   ▼
[5 画面生产] 按 visual_line 分流（s5_visuals.py）：
   │  A 线（--line A）：HTML/CSS 信息卡片 + Playwright 截图（可选 motion_visuals.py 动效逐帧渲染）
   └─ B 线（默认）：内置复制份 ReelMimic（reelmimic/，端口 4319，fast 极速模式）+ AI 导演 CLI 生成精良动效画面
   ▼
[6 合成混音] FFmpeg：画面 tpad/trim 对齐 timeline.total + voice_full.wav + 原创 BGM 侧链压低 + loudnorm(-16 LUFS) + 烧录 ASS 硬字幕（s6_render.py）
   ▼
[7 自动质检] ffprobe 分辨率/时长 + blackdetect 黑帧 + volumedetect 音量 + RapidOCR 字幕识别 + VLM 六宫格审片（s7_qc.py）
   │  失败最多回退重试 `qc.max_retry_rounds` 次（默认 1 次）
   ▼
[8 交付归档] out/<job_id>/：video.mp4 + script.txt + script.md + subtitles.ass + timeline.json + ASSETS.md + qc_report.json（s8_deliver.py）
```

### 代码目录结构

```text
make_video_agent/                 # 克隆下来的仓库根目录（本机开发代号 zongkong）
├─ run.py                         # 总入口：run / submit / worker / serve / status
├─ config.example.json            # 配置模板（克隆后复制为 config.json，config.json 已被 gitignore）
├─ requirements.txt               # 主控 Python 依赖清单
├─ zk/                            # 8 阶段流水线核心模块与状态机
├─ templates/                     # A 线 HTML 卡片与信息图渲染模板
├─ library/b8wu2/                 # A 线动效资产库（字体、纸纹贴图、音效及授权台账 CREDITS.json）
├─ mcp_servers/                   # Remotion / HyperFrames 本地 MCP 包装与统一调用桥
├─ tools/mcp_call.py              # 通用 MCP STDIO 客户端调用脚本（由 paths.mcp_python 执行）
├─ reelmimic/                     # B 线内置的 ReelMimic 极速模式复制份（端口 4319，含 app/ 与 .claude/skills）
│  ├─ app/package.json            # ReelMimic 后端服务（Node >=22.18）
│  ├─ requirements.txt            # ReelMimic 自身的 Python 依赖（抽帧/分析/whisper 等）
│  └─ start-zk-fast.bat           # B 线 Windows 自启动脚本（含需修改的本机路径变量，见 5.7）
├─ zongkong.service               # Linux systemd 服务模板
└─ 启动总控服务.bat                # Windows 一键启动 HTTP 服务脚本（含需修改的本机路径，见 5.7）
```

---

## 2. 依赖库清单

### 2.1 Python 依赖库

主控运行在 **Python 3.11 / 3.12** 环境（作者实测 `Python 3.12.10`）。根目录已提供 `requirements.txt`：

| 包名（requirements.txt 约束） | 本机实测版本 | 用途 | 用在哪个环节 |
|---|---|---|---|
| `edge-tts==7.4.2` | 7.4.2 | 微软 Edge 在线 TTS 配音、词级时间戳 | s4 配音（需联网访问微软服务） |
| `playwright>=1.50,<2` | 1.66.1 | 驱动 Chromium 渲染 HTML 卡片 / 动效页面 | A 线画面、s4b/s5 预览 |
| `Pillow>=10.4,<12` | 11.3.0 | 图片下载校验、缩放转码、字宽测量、审片拼图 | s4 / s4b / s5 / s7 |
| `numpy>=1.26,<3` | 2.5.5 | 音频 PCM 拼接、原创 BGM 合成、混音与图像矩阵 | s4 / s6 / s7 |
| `rapidocr-onnxruntime>=1.3,<2` | 1.4.4 | 本地 OCR 识别成片字幕区文字（无需联网） | s7 字幕质检 |
| `onnxruntime>=1.17` | 1.32.0 | RapidOCR 的 ONNX 推理后端 | s7 字幕质检 |
| `mcp==1.12.4` | 由 MCP 环境提供 | MCP STDIO 客户端与 MCP Server 桥接 | `tools/mcp_call.py`、`mcp_servers/` |

**内置 ReelMimic（`reelmimic/`）的 Python 依赖**（写在 `reelmimic/requirements.txt`，建议在独立虚拟环境中安装）：
`numpy`、`opencv-python`、`scenedetect`、`librosa`、`scipy`、`Pillow`、`yt-dlp`、`faster-whisper`、`opencc-python-reimplemented`、`pytest`。
> 要求 **Python >= 3.10**（作者本机 ReelMimic 环境为 `Python 3.13.16`）。

### 2.2 Node.js / 前端依赖

| 组件 | 依赖与版本要求 | 安装方式 |
|---|---|---|
| ReelMimic 后端（`reelmimic/app/`） | Node **`>=22.18`**（代码直接 `node server/index.ts` 运行 TS，依赖原生类型擦除；实测 `v22.23.2`）；运行依赖 `express ^4.21.2`、`multer ^2.0.2`、`opencc-js ^1.4.2`；开发/构建依赖 `vite ^6`、`react ^18.3`、`typescript` 等 | 进入 `reelmimic/app` 执行 `npm ci`（仓库已跟踪 `package-lock.json`） |
| HyperFrames 渲染 CLI | 本地安装 **`hyperframes@0.8.80`**（正式渲染不走 `npx` 联网临时下载；与 `start-zk-fast.bat` 中 PATH 对应） | 在单独目录 `npm install hyperframes@0.8.80`，把 `node_modules/.bin` 加入 `PATH`（见 5.5） |
| Remotion（可选 MCP） | 仅当你要额外使用 `mcp_servers/remotion_mcp.py` 时需要本地 Remotion 工程 | 默认流水线不强制依赖，可按 `mcp_servers/README.md` 选配 |

### 2.3 外部系统工具与程序

| 工具 | 是否必需 | 要求 / 说明 |
|---|---|---|
| **FFmpeg + ffprobe** | 必需 | 必须带 `libx264`、`libass`（烧录 ASS 字幕）、`loudnorm`；实测 `ffmpeg 6.1.1`。解压后在 `config.json` 里写 `ffmpeg.exe` / `ffprobe.exe` 的绝对路径 |
| **Google Chrome / Chromium** | B 线必需 / A 线推荐 | Playwright 可自动下载 Chromium；B 线 HyperFrames 截图强烈推荐直接指定本机 Chrome（设 `CHROME_PATH` 与 `PRODUCER_HEADLESS_SHELL_PATH`，避免联网下载 `chrome-headless-shell` 卡住） |
| **Node.js** | B 线必需 | >=22.18（见上）；A 线若参考视频开启 video-deconstructor 分析也用它 |
| **Git** | 推荐 | 克隆仓库与版本管理 |
| **yt-dlp** | 可选 | 仅当 `--ref` 传入抖音/B站等**在线视频 URL** 下载参考片时需要；传本地视频文件或直接传主题不需要 |
| **中文字体（阿里普惠体 3.0）** | 必需 | 代码固定从 `paths.fonts_dir` 读取 3 个文件：`AlibabaPuHuiTi-3-105-Heavy.ttf`、`AlibabaPuHuiTi-3-85-Bold.ttf`、`AlibabaPuHuiTi-3-55-Regular.ttf`（阿里巴巴官方免费商用字体）。ASS 字幕、A 线卡片模板与字宽测量都依赖它们 |

---

## 3. 部署环境要求

| 维度 | 最低 / 推荐配置 |
|---|---|
| 操作系统 | **Windows 10 / 11（作者实测主力环境，开箱程度最高）**；Linux（Ubuntu 22.04/24.04 等，需手动改配置与脚本，见第 8 节） |
| CPU / 内存 | 建议 **4 核 16GB 起步**；A 线动效并行 Chromium 默认 `motion.workers=4`（内存紧张改 2）；B 线由智能体+Chromium 渲染多镜，内存建议 16–32GB |
| 磁盘 | 预留 **30GB+** 空闲空间（Python/Node 依赖、Playwright 浏览器、ReelMimic 每单帧序列与 MP4 工程文件较占空间） |
| 网络 | 需联网访问：① 微软 `edge-tts` 服务；② OpenAI 兼容 LLM/绘图 API（默认智谱 `open.bigmodel.cn`）；③ 百度/必应图片与新闻原站；④ 若 B 线使用豆包/Claude/Codex CLI，需对应模型服务可达 |
| API Key / 账号 | ① 一个 OpenAI 兼容 Key（默认智谱免费模型即可，写进 `.env`）；② B 线需要一个**已登录可用的 AI 编程智能体 CLI**（默认豆包 CLI `doubao`，也支持 Claude Code `claude` 或 Codex `codex`） |
| 代理注意 | 若开启系统代理/VPN，需保证 `edge-tts`、百度/必应国内图片接口和 LLM API 域名连接稳定，避免长连接被中途重置 |

---

## 4. 外部子项目与可选依赖（重要）

**本仓库已包含** `zk/`、`templates/`、`library/` 和完整的 `reelmimic/` 极速版复制份源码。
以下外部项目在**原作者工作流中配合使用，但未打包进本仓库**，别人部署时按需求准备：

| 外部项目 / 能力 | 什么时候需要 | 不用它会怎样 / 如何跳过 |
|---|---|---|
| **ai-copywriter-agent**（口播文案生成器，含 `mcp_server.py`） | **默认流水线 s3 阶段需要**（把 `--material` 主题材料改写成 240–320 字口播稿） | 当前代码 s3 固定调用它。请先将该项目部署好（含它自己的 `.env` 模型配置），并在 `config.json` 填好 `paths.copywriter_dir`、`copywriter_mcp`、`mcp_python`。如果你有自己的文案生成脚本，只要实现下方“替换接口契约”也可直接替换 `paths.copywriter_mcp` |
| **LLM `.env` 文件**（智谱或其他 OpenAI 兼容 Key） | **必需**（卡片要点提炼、文案字数微调、s4b 绘图路由、s7 VLM 审片统一读取它） | 没有 Key 会在 `llm_credentials` 报 `未找到 OPENAI_API_KEY`。文件内容：`OPENAI_API_KEY=你的Key` 和 `OPENAI_BASE_URL=https://open.bigmodel.cn/api/paas/v4/`（默认智谱地址，可不写第二行）。`.env` 路径由 `paths.copywriter_env_file` 指向，**不要提交进 Git** |
| **B 线 AI 智能体 CLI**（`doubao` / `claude` / `codex` 三选一） | 默认 B 线（`visuals.line="B"`）画面生产必需 | 默认 `visuals.reelmimic_agent = "doubao"`：安装 `npm i -g @bytedance/doubao-cli` 后运行 `doubao` 完成登录授权。若改用 Claude Code 或 Codex，把 `visuals.reelmimic_agent` 改成 `"claude"` 或 `"codex"` 并保证对应命令已登录且在 PATH 中 |
| **Horizon**（热点抓取，目录名如 `xinwenhuoqu`，含 `horizon-mcp`） | 仅 `--from-horizon`、`--horizon-batch`、HTTP `source:"horizon"` 和定时自动选题需要 | 只用 `--material` 手动投递主题时**完全不需要 Horizon** |
| **video-deconstructor** | 可选：传 `--ref` 参考视频时提取镜头节奏指标 | 路径不存在或执行失败会**自动跳过不阻断**，仅用本地 FFmpeg 抽帧提色板 |
| **Pexels API Key** | 可选 | `media.pexels_api_key` 留空即可，只用免费的新闻原图 + 百度/必应图片 |

### 自定义文案生成器的替换接口契约（方便接你自己的 Agent）

s3 在 `copywriter.method="cli"`（默认）时，用 `paths.mcp_python` 执行：

```bash
<paths.mcp_python> <paths.copywriter_mcp> --cli-file <输入材料txt绝对路径>
```

工作目录为 `paths.copywriter_dir`。脚本向 **stdout** 输出一段 JSON（代码会取第一个 `{` 起解析），结构满足：

```json
{
  "ok": true,
  "script_markdown": "标题：...\n选用钩子：...\n口播正文：\n这里写正文（建议 210–345 汉字，最佳 240–320）",
  "file_path": "可选：文案归档路径"
}
```

只要任何本地脚本（或直接调你自己的大模型）满足这个输出格式，就能替代 `ai-copywriter-agent` 接入整条产线。

---

## 5. 从零安装步骤（Windows 详细版）

以下步骤假设你是第一次在新电脑上部署。PowerShell 中执行：

### 5.1 克隆代码

```powershell
cd C:\path\to\where-you-want
git clone https://github.com/linzi9/make_video_agent.git
cd make_video_agent
```

### 5.2 安装系统工具

可以用 `winget` 一键安装基础软件（FFmpeg 建议下载 gyan.dev 的 `release-full` 或 `essentials` 完整包并解压）：

```powershell
winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
winget install --id OpenJS.NodeJS.LTS -e --source winget --accept-package-agreements --accept-source-agreements
# Node 官方 LTS 若低于 22.18，请到 https://nodejs.org 安装 >=22.18 的版本（当前推荐 22.x）
winget install --id Google.Chrome -e --source winget --accept-package-agreements --accept-source-agreements
```

手动准备：
1. **FFmpeg**：下载含 `libx264`/`libass` 的完整版解压（例如 `D:\tools\ffmpeg\bin`），确认里面有 `ffmpeg.exe` 和 `ffprobe.exe`。
2. **阿里普惠体 3.0 字体**：从阿里巴巴官方字体平台下载普惠体 3.0 免费商用版，把下面 3 个文件放到同一个文件夹（如 `D:\fonts`）：
   - `AlibabaPuHuiTi-3-105-Heavy.ttf`
   - `AlibabaPuHuiTi-3-85-Bold.ttf`
   - `AlibabaPuHuiTi-3-55-Regular.ttf`
3. **Node 版本确认**：重开 PowerShell，运行 `node --version`，确保 `>= v22.18.0`。

### 5.3 安装 Python 主环境

```powershell
cd C:\path\to\make_video_agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -r requirements.txt
playwright install chromium
```

> 若 `Activate.ps1` 提示执行策略限制，用 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` 后重试，或不激活而直接用 `.\.venv\Scripts\python.exe` 调用。

如果你部署了 `ai-copywriter-agent`：
- **省事方案（推荐）**：把 `ai-copywriter-agent` 的依赖也装进上面这同一个 `.venv`（或保证它的 `.venv` 可用），然后在 `config.json` 里把 `paths.mcp_python` 指向这个 `.venv`（或 copywriter 专用 venv）的 `python.exe`。
- `paths.mcp_python` 指向的解释器**必须能 `import mcp`**（`requirements.txt` 里已含 `mcp==1.12.4`），并且能运行 `copywriter_mcp` 指向的 `mcp_server.py`。

准备 `.env`（存放大模型 Key，可复用 `ai-copywriter-agent\.env`，也可单独建一个如 `D:\secrets\zk.env`）：

```dotenv
OPENAI_API_KEY=在这里填你的智谱或其他OpenAI兼容Key
OPENAI_BASE_URL=https://open.bigmodel.cn/api/paas/v4/
```

### 5.4 安装内置 ReelMimic 依赖（B 线需要）

仓库**没有**上传 `node_modules` 和 `.venv`，克隆后必须安装：

```powershell
cd C:\path\to\make_video_agent\reelmimic\app
npm ci

# 如果网络下载 npm 包较慢，可切国内镜像：
# npm ci --registry=https://registry.npmmirror.com
cd ..
```

创建 ReelMimic 专用的 Python 环境（供分析脚本、截图抓帧等使用）：

```powershell
cd C:\path\to\make_video_agent\reelmimic
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 5.5 安装本地 HyperFrames CLI 并登录 AI 智能体

B 线的 ReelMimic 极速模式默认用本地 `hyperframes@0.8.80` 渲染 HTML 画面，不走在线 `npx` 下载：

```powershell
# 在仓库外建一个独立的 runtime 目录安装固定版本
mkdir D:\tools\hyperframes-088 -Force
cd D:\tools\hyperframes-088
npm init -y
npm install hyperframes@0.8.80
# 安装后确认 D:\tools\hyperframes-088\node_modules\.bin\hyperframes.cmd 存在
```

安装并登录默认的豆包 CLI（或者改用你已登录的 Claude Code / Codex）：

```powershell
npm install -g @bytedance/doubao-cli
doubao   # 首次进入按提示登录授权，然后退出交互界面即可
```

### 5.6 生成并修改 `config.json`

`config.json` 不入库（保护本机路径和 Key），从模板复制一份：

```powershell
cd C:\path\to\make_video_agent
Copy-Item config.example.json config.json
```

用编辑器打开 `config.json`，**重点修改 `paths` 下所有路径为你机器上的真实绝对路径**（路径里的反斜杠 `\` 写成双反斜杠 `\\`，或者统一用正斜杠 `/`）：

```json
{
  "project_root": "C:/work/make_video_agent",
  "paths": {
    "main_python": "C:/work/make_video_agent/.venv/Scripts/python.exe",
    "mcp_python": "C:/work/make_video_agent/.venv/Scripts/python.exe",
    "copywriter_dir": "C:/tools/ai-copywriter-agent",
    "copywriter_mcp": "C:/tools/ai-copywriter-agent/mcp_server.py",
    "copywriter_env_file": "D:/secrets/zk.env",
    "horizon_dir": "C:/tools/xinwenhuoqu",
    "horizon_mcp_exe": "C:/tools/xinwenhuoqu/.venv/Scripts/horizon-mcp.exe",
    "horizon_summaries_dir": "C:/tools/xinwenhuoqu/data/summaries",
    "video_deconstructor_cli": "",
    "node_exe": "node",
    "yt_dlp": "yt-dlp",
    "ffmpeg": "D:/tools/ffmpeg/bin/ffmpeg.exe",
    "ffprobe": "D:/tools/ffmpeg/bin/ffprobe.exe",
    "fonts_dir": "D:/fonts"
  },
  "visuals": {
    "line": "B",
    "reelmimic_root": "C:/work/make_video_agent/reelmimic",
    "reelmimic_agent": "doubao"
  }
}
```

> 提示：`fonts_dir` 目录下必须直接放阿里普惠体 3.0 的 `AlibabaPuHuiTi-3-105-Heavy.ttf`、`AlibabaPuHuiTi-3-85-Bold.ttf`、`AlibabaPuHuiTi-3-55-Regular.ttf` 三个文件。
>
> - 只手动传 `--material` 主题且不用 Horizon 时，`horizon_*` 路径随便保留不存在的路径也不会触发（代码只在 `--from-horizon` 时才访问）。
> - `video_deconstructor_cli` 留空 `""` 即关闭节奏指标分析（可选功能，不影响出片）。
> - `reelmimic_root` 改成你克隆目录下的 `reelmimic` 绝对路径。

### 5.7 修改两个 `.bat` 启动脚本里的本机路径（Windows）

仓库里的 `.bat` 保留了作者电脑的路径，**新机器上必须改下面两处**，否则 B 线自动拉起或双击启动会失败：

**① `reelmimic/start-zk-fast.bat`**（B 线服务启动脚本）：

| 变量名 | 改成什么 |
|---|---|
| `PYTHON` | 改成 `5.4` 给 ReelMimic 建的 `reelmimic\.venv\Scripts\python.exe` 绝对路径 |
| `FFMPEG_DIR` | 改成你 `ffmpeg.exe` 所在目录，如 `D:\tools\ffmpeg\bin` |
| `CHROME_PATH` 和 `PRODUCER_HEADLESS_SHELL_PATH` | 改成你本机 `chrome.exe` 路径（一般 `C:\Program Files\Google\Chrome\Application\chrome.exe`） |
| `PATH` 中 `C:\Users\MECHREVO\...\hyperframes-runtime-088\node_modules\.bin` | 改成 `5.5` 你安装 `hyperframes@0.8.80` 的 `node_modules\.bin` 路径；确认 `C:\Program Files\nodejs` 也在 PATH 中 |
| `PORT` | 默认 `4319`，若被占用可改端口，同时把 `config.json` 的 `visuals.reelmimic_base_url` 改成对应端口 |

**② `启动总控服务.bat`**（总控 HTTP 常驻服务双击启动脚本）：

- 把 `cd /d "..."` 改为你的仓库根目录。
- 把 `set "FFMPEG_DIR=..."` 改为你的 FFmpeg `bin` 目录。
- 把最后一行的 `"C:\Users\MECHREVO\...\.venv\Scripts\python.exe"` 改为你主环境 `.venv\Scripts\python.exe`。

> 不改 `启动总控服务.bat` 也可以直接在命令行运行 `.venv\Scripts\python.exe run.py serve --host 0.0.0.0 --port 8780` 启动总控；但 B 线自动拉起依赖 `start-zk-fast.bat`，那个一定要改对。

### 5.8 安装自检（可选但强烈建议）

```powershell
# 1. 检查主控 Python 依赖能否正常导入
.\.venv\Scripts\python.exe -c "import edge_tts, playwright, PIL, numpy, rapidocr_onnxruntime, mcp; print('main python deps OK')"

# 2. 检查 FFmpeg 编码与字幕滤镜
& "D:\tools\ffmpeg\bin\ffmpeg.exe" -hide_banner -encoders 2>&1 | Select-String "libx264"
& "D:\tools\ffmpeg\bin\ffmpeg.exe" -hide_banner -filters 2>&1 | Select-String "subtitles|loudnorm"

# 3. 检查 ReelMimic 运行环境与依赖诊断
cd reelmimic\app
npm run doctor
cd ..\..
```

---

## 6. 首次运行与验证

建议**先用 A 线静态卡片跑通“配音→素材→合成→质检”主链路**（不依赖 ReelMimic 和智能体 CLI，5–10 分钟级别更稳），再开 B 线：

### 方式 A：命令行同步出片

```powershell
cd C:\path\to\make_video_agent
$py = ".\.venv\Scripts\python.exe"

# 1) 最小冒烟测试：A 线模板（关掉动效最稳，走参数化卡片）
& $py run.py run --line A --material "主题：2026年人形机器人量产加速，对普通打工人意味着什么"

# 2) 默认 B 线：内置 ReelMimic 精良动效画面 + 总控配音混音硬字幕（首次会自动拉起 4319 服务）
& $py run.py run --line B --material "主题：AI 眼镜明年会不会爆发"

# 3) 带参考视频（本地路径直接给；在线 URL 需配置好 yt_dlp）
& $py run.py run --material "..." --ref "D:\refs\reference.mp4"

# 4) 从 Horizon 日报自动选 Top N（需已部署 Horizon）
& $py run.py run --from-horizon --top-n 1

# 5) 断点续跑指定任务（从指定阶段开始）
& $py run.py run --resume <job_id> --from-stage s5_visuals
```

成功后成片与物料位于：`out/<job_id>/video.mp4`（失败则在 `out/<job_id>_FAILED/error_report.md`）。

### 方式 B：启动常驻服务（HTTP 投递 + 队列 worker + 定时器）

```powershell
& $py run.py serve --host 0.0.0.0 --port 8780
```

投递与查询任务：

```powershell
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{"material": "主题：AI 眼镜明年会不会爆发"}'
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{"source": "horizon", "top_n": 2}'
curl.exe "http://127.0.0.1:8780/api/jobs/<job_id>"
```

其他子命令：
- `python run.py submit --material "..."`：只写入 SQLite 队列（`data/queue.db`），由 `python run.py worker` 消费。
- `python run.py status --limit 10`：查看最近任务状态、重试次数和成片路径。
- 定时自动出片：修改 `config.json` 的 `schedule.times`（如 `["08:00", "16:00"]`），常驻 `serve` / `worker` 到点自动派发 `horizon_batch`（依赖 Horizon 和选题去重记录 `data/schedule_state.json`）。

---

## 7. 配置说明（config.json）

| 字段 | 默认值（模板） | 说明 |
|---|---|---|
| `video.width/height/fps` | 1920×1080 / 30 | 横屏 16:9；字幕 PlayRes 与字号按高度自适应 |
| `video.min_duration/max_duration` | 25 / 180 | 质检允许的总时长范围（秒） |
| `video.crf/preset/encoder` | 20 / veryfast / libx264 | 最终合成编码参数 |
| `paths.mcp_python` | 指向 `.venv` python | 用于执行 `tools/mcp_call.py` 和 `copywriter_mcp` 的 Python（需装 `mcp` 及文案项目依赖） |
| `paths.copywriter_env_file` | 指向 `.env` | 读取 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 的位置（不直接写进 config.json） |
| `paths.fonts_dir` | 字体目录 | 必须含阿里普惠体 3.0 的 Heavy / Bold / Regular 三个 ttf |
| `copywriter.method` | `"cli"` | `"cli"` 走 `mcp_server.py --cli-file`（纯 JSON 最稳）；也可设 `"mcp"` 走 STDIO MCP |
| `copywriter.min_cjk/max_cjk` | 210 / 345 | 汉字数超出范围时调用一次 LLM 保事实调整；目标区间 `target_min/max` 240–320 |
| `llm.fast_text_model` / `llm.vlm_model` | `glm-4-flash` / `glm-4v-flash` | 文本提炼/审片模型；VLM 的 `max_tokens` 已自动钳制 ≤1024 防 400 |
| `tts.voice/rate` | `zh-CN-YunxiNeural` / `+24%` | edge-tts 音色与语速 |
| `hybrid.image_model` | `cogview-3-flash` | s4b AI 插画生成模型（智谱免费接口） |
| `visuals.line` | `"B"` | `"B"` 默认走内置 ReelMimic；`"A"` 走参数化卡片备用线 |
| `visuals.reelmimic_root` | 仓库内 `reelmimic` 路径 | B 线 ReelMimic 根目录（含 `start-zk-fast.bat`） |
| `visuals.reelmimic_agent` | `"doubao"` | B 线画面制作智能体 CLI：`"doubao"` / `"claude"` / `"codex"`（需对应 CLI 已登录） |
| `visuals.reelmimic_base_url` | `http://127.0.0.1:4319` | ReelMimic 服务地址（与原 ReelMimic 默认 4318 隔离） |
| `visuals.reelmimic_auto_start` | `true` | 仅 Windows 下通过 `cmd.exe /c start-zk-fast.bat` 自启；Linux 请设为 `false` 并手动启动 ReelMimic（见第 8 节） |
| `visuals.reelmimic_quality` / `reelmimic_timeout_sec` | `"fast"` / `5400` | fast 模式：审查 1 轮、终审 0 轮、低推理强度；单轮超时上限 5400 秒 |
| `media.pexels_api_key` | `""` | 可选免费 Pexels Key，留空自动只用新闻原图与百度/必应 |
| `motion.enabled` / `motion.workers` | `true` / `4` | A 线精良动效开关（动效模板针对 1080×1920 设计，静态卡片支持横屏）与并行 Chromium 数 |
| `qc.max_retry_rounds` | `1` | 失败/质检不过线最多重试次数 |
| `qc.vlm_enabled` / `qc.ocr_check` | `true` / `true` | 是否开启 VLM 看图审片与 RapidOCR 字幕识别；`vlm_required=false` 时接口超时不误杀整片 |
| `horizon.mode` | `"report"` | `"report"` 读最新本地中文日报（零 API 成本）；`"mcp"` 现场调 `horizon-mcp` 抓新资讯打分（失败自动回退日报） |
| `notify.webhook_url` | `""` | 可选企业微信/通用 webhook，任务彻底失败时推送文本告警 |

---

## 8. Linux 服务器部署与 systemd

仓库主代码跨平台（`s4_tts.py` 已自动兼容 Linux 的 `ffmpeg` 无 `.exe` 后缀可执行文件），但**自动拉起 B 线用的是 Windows `.bat`**，Linux 部署按下面差异处理：

1. **系统包**：安装 `git curl ffmpeg fonts-noto-cjk`（FFmpeg 需含 `libx264` 与 `libass`，Ubuntu 官方包默认已带），并安装 **Node.js >= 22.18**（推荐 NodeSource 22.x 或官方二进制包）。
2. **Python 环境**：`python3.12 -m venv .venv` → `.venv/bin/pip install -r requirements.txt` → `.venv/bin/playwright install --with-deps chromium`。给 ReelMimic 单独建 `reelmimic/.venv` 安装 `reelmimic/requirements.txt`。
3. **HyperFrames 与 Chrome**：本地安装 `hyperframes@0.8.80` 并把 `node_modules/.bin` 加入 PATH；服务器无桌面 Chrome 时安装 Chromium/Google Chrome 并把路径传给 `CHROME_PATH`。
4. **`config.json` 调整（Linux 重点）**：
   - `paths.ffmpeg` / `paths.ffprobe` 指向 `/usr/bin/ffmpeg`、`/usr/bin/ffprobe`；`paths.node_exe` 填 `"node"` 或 `which node` 的绝对路径；`horizon_mcp_exe` 改为不带 `.exe` 的 Linux 可执行文件路径；`paths.*` 下所有路径改成 Linux 绝对路径。
   - **`visuals.reelmimic_auto_start` 设为 `false`**（避免代码去执行 `cmd.exe`）。
   - 手动后台启动 ReelMimic 4319 服务（在 `reelmimic/app` 目录，按 Linux shell 写法）：
     ```bash
     cd /opt/make_video_agent/reelmimic/app
     PORT=4319 \
     REELMIMIC_PROJECTS=/opt/make_video_agent/reelmimic/projects \
     REELMIMIC_EFFORT=low \
     PYTHON=/opt/make_video_agent/reelmimic/.venv/bin/python \
     FFMPEG_DIR=/usr/bin \
     CHROME_PATH=/usr/bin/google-chrome \
     PRODUCER_HEADLESS_SHELL_PATH=/usr/bin/google-chrome \
     PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false \
     AUTO_RESUME=0 \
     PATH="/usr/bin:/path/to/hyperframes-088/node_modules/.bin:$PATH" \
     nohup node server/index.ts > /opt/make_video_agent/logs/reelmimic.log 2>&1 &
     # 验证：curl http://127.0.0.1:4319/api/health
     ```
     （把 HyperFrames 路径、Chrome 路径、Python 路径换成你机器的真实路径。）
5. **字体**：下载阿里普惠体 3.0 的 3 个指定 TTF 放到服务器目录，把 `paths.fonts_dir` 指过去（仅装系统 Noto 字体不够，因为代码按固定文件名找普惠体）。
6. **注册 systemd 总控服务**：先编辑仓库里的 `zongkong.service` 模板，把 `WorkingDirectory`、`ZK_CONFIG`、`ExecStart` 里的路径改成你的真实部署目录与 `.venv/bin/python`：

   ```bash
   sudo cp zongkong.service /etc/systemd/system/zongkong.service
   sudo nano /etc/systemd/system/zongkong.service   # 确认路径无误
   sudo systemctl daemon-reload
   sudo systemctl enable --now zongkong
   sudo systemctl status zongkong
   ```

   `data/queue.db`（SQLite）建议放在本地 SSD 目录，不要放 NFS/网络挂载盘。

---

## 9. 常见问题 FAQ

- **`ModuleNotFoundError: No module named 'mcp'`**：MCP 桥接脚本是用 `config.json` 里 `paths.mcp_python` 指向的解释器跑的，不是主 `python`。请在那个 venv 里执行 `pip install "mcp==1.12.4"`（若主控和 MCP 共用同一个 venv 则只需装一次 `requirements.txt`）。
- **B 线提示 `ReelMimic 服务未运行` / `start-zk-fast.bat` 报错**：99% 是 `start-zk-fast.bat` 里的 `PYTHON`、`FFMPEG_DIR`、`CHROME_PATH` 或 HyperFrames `PATH` 还是别人电脑路径，按 5.7 修改；也可以手动运行该 `.bat` 看具体报错窗口输出。
- **HyperFrames 卡死或下载 `chrome-headless-shell` 失败**：已在 `start-zk-fast.bat` 里内置了 `PRODUCER_HEADLESS_SHELL_PATH` 和 `PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false` 规避这两个坑；换机器时确保里面的 Chrome 路径指向真实存在的 `chrome.exe`。
- **中文乱码 / 字幕方块字**：检查 `paths.fonts_dir` 下三个阿里普惠体文件名是否一字不差；B 线自带技能模板默认使用 Noto Sans SC（思源黑体），Linux 服务器请同时安装 `fonts-noto-cjk` 以防 HTML 画面中文缺字。
- **图片配不齐全、部分变成文字卡**：s4b 有跨类型回退护栏（AI 插画 ↔ 真实图 ↔ 纯文字卡片兜底），网络波动时单页回退是设计行为，不是卡死。可在日志里看 `media_report.json` 统计。
- **重启服务时上次 `running` 的任务怎么办**：常驻 worker / `serve` 启动时会自动扫描超过 20 分钟未更新心跳的遗留视频任务并断点续跑；也可手动执行 `python run.py run --resume <job_id> --from-stage s5_visuals`（可选阶段：`s3_script / s4_tts / s4b_hybrid / s5_visuals / s6_render / s7_qc / s8_deliver`）。
- **日志实时写入**：`run.py` 强制 stdout/stderr 行缓冲 UTF-8，用 `> logs\xxx.log 2>&1` 重定向也会逐行实时写入。
- **本地文件与目录体积**：`jobs/`、`out/`、`data/`、`logs/` 都在运行时自动创建且已被 `.gitignore` 忽略，可放心清理旧任务目录释放磁盘（清理前先确认 `queue.db` 里没有正在运行的任务）。
- **第三方素材与字体授权**：A 线资产库内字体（Noto Sans SC SIL OFL）与音效授权清单见 `library/b8wu2/CREDITS.json`；阿里普惠体 3.0 遵循阿里巴巴官方免费商用条款；内置 `reelmimic/` 遵循其原项目许可（见 `reelmimic/` 内 LICENSE 说明）。

---

## 10. 版本回滚

本仓库已完成 Git 初始化并推送云端，详细命令见根目录 [`GIT_GUIDE.md`](./GIT_GUIDE.md)。最常用的几条：

```powershell
git log --oneline -10              # 查看最近历史提交
git restore .                      # 放弃尚未 commit 的代码修改（不影响 config.json 和运行产物）
git revert <提交号>                 # 安全撤销某个已提交的改动
git reset --hard v0.1-initial      # 直接退回到最初基线版本（未推送的本地提交会被覆盖）
```

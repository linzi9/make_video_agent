# make_video_agent（zongkong）— 短视频全自动生产总控

[![CI](https://github.com/linzi9/make_video_agent/actions/workflows/ci.yml/badge.svg)](https://github.com/linzi9/make_video_agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](./pyproject.toml)

> GitHub 仓库名为 **`make_video_agent`**，代码内部与配置里的项目代号沿用 **`zongkong`**，两者指同一个项目。

本项目是一个按 **8 个生产阶段 + 可选第 9 阶段抖音投稿**组织的无人值守短视频生产总控：把热点选题、AI 口播稿、TTS 配音与时间轴、混合素材检索/生成、画面生产（A 线参数化模板 / B 线内置 ReelMimic 智能体）、FFmpeg 混音字幕合成、自动质检（ffprobe + OCR + 视觉大模型）、归档交付和可选抖音 CLI 投稿串成一条可断点续跑的产线。

- 默认输出：`1920×1080`、`30fps`、横屏 16:9 MP4（含硬字幕、配音、BGM）与完整素材来源清单 `ASSETS.md`。
- 文字生成、卡片要点提炼、AI 插画、VLM 审片默认走**智谱 OpenAI 兼容免费接口**（`glm-4-flash` / `cogview-3-flash` / `glm-4v-flash`），可通过环境变量 `ZK_LLM_API_KEY` / `OPENAI_API_KEY`（及 `ZK_LLM_BASE_URL` / `OPENAI_BASE_URL`）或 `.env` 换成任意 OpenAI 兼容模型服务（DeepSeek、通义、Ollama 本地接口等）。
- **文案生成已解耦外部项目**：内置 OpenAI 兼容 LLM 口播稿生成器（`builtin` 模式），无 `ai-copywriter-agent` 也能开箱写稿；有外部文案智能体时可自动调用并在失败时自动回退（`auto` 模式）。
- **安全与工程质量**：Pydantic 启动配置校验、HTTP Token 鉴权（非本机监听强制开启）、`material_file` 目录白名单防越界、pytest 单元测试 + GitHub Actions CI（ruff + pytest）、锁定依赖 `requirements.lock` 与 MIT LICENSE。
- 真实配图检索**优先免 Key、国内可直连**（新闻原图 → 百度/必应 → 可选免费 Pexels Key），不依赖任何需外币卡付费的图库接口。
- 支持通过抖音投稿 CLI（`social-auto-upload` 的 `sau douyin`）在出片后**自动扫码登录与无人值守上传**（`s9_publish`，模板默认关闭 `douyin.enabled=false`，扫码登录后开启；带成片哈希防重、账号互斥锁、硬超时与失败不连带重跑保护）。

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
- [11. 测试、代码检查与 CI](#11-测试代码检查与-ci)
- [12. Docker 部署（核心控制面 + A 线）](#12-docker-部署核心控制面--a-线)
- [13. 开源许可与第三方授权](#13-开源许可与第三方授权)

---

## 1. 流水线架构

```text
[1 触发] 命令行 / HTTP API / 定时器 / SQLite 队列投递（主题材料 或 Horizon 热点）
   ▼
[2 热点选题] 解析 Horizon 中文日报 或 调 horizon-mcp 抓取打分，Top N 扇出子任务并去重（s12_trigger_topics.py）
   │   ※ 直接传 --material 主题材料时不依赖 Horizon
   ▼
[3 口播稿] 内置 LLM 文案生成器（builtin）或外部 ai-copywriter-agent（cli/mcp/auto）→ 汉字字数校验/LLM 微调 → 锁定 script.txt + sha256（s3_script.py）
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
   ▼
[9 抖音投稿] 可选（s9_publish.py）：sau douyin 预检 Cookie → 自动附带 CC 署名简介/AI 声明 → upload-video 投稿；结果写入 SQLite 台账与 douyin_publish.json，投稿失败不影响成片交付
```

### 代码目录结构

```text
make_video_agent/                 # 克隆下来的仓库根目录（本机开发代号 zongkong）
├─ run.py                         # 总入口：run / submit / worker / serve / status
├─ config.example.json            # 配置模板（克隆后复制为 config.json，config.json 已被 gitignore）
├─ requirements.txt               # 主控 Python 依赖清单（范围约束）
├─ requirements.lock              # uv 编译生成的全传递精确锁定版本（可复现安装）
├─ pyproject.toml                 # PEP 621 项目元数据、依赖与 ruff/pytest 配置
├─ Dockerfile / docker-compose.yml # 容器化部署配置
├─ LICENSE / THIRD_PARTY_NOTICES.md # MIT 许可证与第三方组件/字体授权说明
├─ .github/workflows/ci.yml       # GitHub Actions CI（ruff + pytest，Python 3.10/3.12）
├─ tests/                         # 离线 Mock pytest 测试（无需真实 API Key）
├─ zk/                            # 8 阶段流水线核心模块与状态机
│  ├─ card_text.py                # 色板提取与卡片语义要点纯函数（自 s5 拆出）
│  └─ reelmimic_client.py         # B 线 ReelMimic HTTP 外包客户端与跨平台拉起逻辑
├─ templates/                     # A 线 HTML 卡片与信息图渲染模板
├─ library/b8wu2/                 # A 线动效资产库（字体、纸纹贴图、音效及授权台账 CREDITS.json）
├─ mcp_servers/                   # Remotion / HyperFrames 本地 MCP 包装与统一调用桥
├─ tools/mcp_call.py              # 通用 MCP STDIO 客户端调用脚本（由 paths.mcp_python 执行）
├─ reelmimic/                     # B 线内置的 ReelMimic 极速模式复制份（端口 4319，含 app/ 与 .claude/skills）
│  ├─ app/package.json            # ReelMimic 后端服务（Node >=22.18）
│  ├─ requirements.txt            # ReelMimic 自身的 Python 依赖（抽帧/分析/whisper 等）
│  └─ start-zk-fast.bat           # B 线 Windows 自启动脚本（通用默认值 + 可选 .local.bat 覆盖，见 5.7）
├─ zongkong.service               # Linux systemd 服务模板
└─ 启动总控服务.bat                # Windows 一键启动 HTTP 服务脚本（默认 127.0.0.1，支持 ZK_API_TOKEN）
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
| `pydantic>=2.7,<3` | 2.14.4 | 启动配置结构、类型与范围校验（`zk/config.py`） | 所有子命令加载 `config.json` 时 |
| `mcp>=1.12,<2`（可选 / extra `[mcp]`） | 1.12.4（作者外部 MCP venv） | MCP STDIO 客户端与 MCP Server 桥接；**内置 `builtin` 文案模式不需要它** | `tools/mcp_call.py`、`mcp_servers/` |

开发与测试依赖（`pip install -e ".[dev]"` 或 `pip install pytest ruff`）：`pytest>=8`、`ruff>=0.8`。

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
| **ai-copywriter-agent**（可选外部文案生成器，含 `mcp_server.py`） | **可选**：想用你自己的博主风格库/文案智能体时启用（`copywriter.method="cli"` 或 `"mcp"`） | 仓库**内置了 `builtin` LLM 口播稿生成器**（直接调 OpenAI 兼容接口生成 240–320 汉字口播稿并提取标题/钩子/正文），不部署 `ai-copywriter-agent` 也能完整跑通 `s3`。推荐保持默认 `"method": "auto"`：配置了真实存在的外部文案脚本就优先用它（失败自动回退内置），未配置则直接用内置生成器。 |
| **LLM API Key**（智谱或其他 OpenAI 兼容 Key） | **必需**（内置口播稿、卡片要点提炼、文案字数微调、s4b 绘图路由、s7 VLM 审片统一读取） | 读取顺序：环境变量 `ZK_LLM_API_KEY`（或 `OPENAI_API_KEY`）> `paths.copywriter_env_file` 指向的 `.env` 文件。Base URL 同理支持 `ZK_LLM_BASE_URL`（或 `OPENAI_BASE_URL`），默认 `https://open.bigmodel.cn/api/paas/v4/`，模型可用 `ZK_LLM_MODEL` 覆盖。`.env` **不要提交进 Git** |
| **B 线 AI 智能体 CLI**（`doubao` / `claude` / `codex` 三选一） | 默认 B 线（`visuals.line="B"`）画面生产必需 | 默认 `visuals.reelmimic_agent = "doubao"`：安装 `npm i -g @bytedance/doubao-cli` 后运行 `doubao` 完成登录授权。若改用 Claude Code 或 Codex，把 `visuals.reelmimic_agent` 改成 `"claude"` 或 `"codex"` 并保证对应命令已登录且在 PATH 中 |
| **Horizon**（热点抓取，目录名如 `xinwenhuoqu`，含 `horizon-mcp`） | 仅 `--from-horizon`、`--horizon-batch`、HTTP `source:"horizon"` 和定时自动选题需要 | 只用 `--material` 手动投递主题时**完全不需要 Horizon** |
| **video-deconstructor** | 可选：传 `--ref` 参考视频时提取镜头节奏指标 | 路径不存在或执行失败会**自动跳过不阻断**，仅用本地 FFmpeg 抽帧提色板 |
| **Pexels API Key** | 可选 | `media.pexels_api_key` 留空即可，只用免费的新闻原图 + 百度/必应图片 |

### 自定义文案生成器的替换接口契约（方便接你自己的 Agent）

`copywriter.method` 支持 4 种取值：
- `"builtin"`：直接调用内置 OpenAI 兼容 LLM 文案生成器，零外部子项目依赖。
- `"auto"`（模板默认）：外部 `paths.copywriter_mcp` 等配置齐全且文件存在时按 `cli` 调用，异常时自动回退 `builtin`；否则直接用 `builtin`。
- `"cli"`（或 `"mcp"`）：强制使用外部文案项目，不自动回退（出错即报 `StageError`）。

s3 在 `copywriter.method="cli"` 时，用 `paths.mcp_python` 执行：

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
# 方式一：按精确锁定版本安装（最可复现，推荐）
pip install -r requirements.lock
# 方式二：按 pyproject.toml 范围约束安装（不带 mcp 外部桥接则不用 extra）
# pip install -e ".[dev,mcp]"
playwright install chromium
```

> 若 `Activate.ps1` 提示执行策略限制，用 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` 后重试，或不激活而直接用 `.\.venv\Scripts\python.exe` 调用。

如果你选择部署了外部 `ai-copywriter-agent`（`method="cli"` 或 `"mcp"`）：
- 把它的依赖装进上面的 `.venv`（或保证它自己的 venv 可用），并在 `config.json` 里把 `paths.mcp_python` 指向含 `mcp` 包与文案依赖的 `python.exe`，同时填好 `paths.copywriter_dir` 和 `paths.copywriter_mcp`。
- 仅用内置 `builtin` 文案生成器时无需安装 `mcp` 包，只需配置好 `OPENAI_API_KEY`（或 `ZK_LLM_API_KEY`）。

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

### 5.7 启动脚本与 `.local` 私有路径覆盖（Windows）

**仓库里的 `.bat` 已经不再包含任何个人电脑硬编码路径**，默认按仓库位置自动推导：

- `启动总控服务.bat`：以脚本所在目录 `%~dp0` 为根目录；优先使用环境变量 `PYTHON`（未设置时依次探测 `.venv\Scripts\python.exe`、上级目录 `.venv\Scripts\python.exe`、系统 `python`）；默认 `--host 127.0.0.1 --port 8780`（可用 `ZK_HOST`、`ZK_PORT` 覆盖）。若绑定非本机地址（如 `ZK_HOST=0.0.0.0`），**必须先设置环境变量 `ZK_API_TOKEN`**，否则代码会拒绝启动。
- `reelmimic/start-zk-fast.bat`：默认 `PORT=4319`、fast 低推理强度、`PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false`，自动探测 Chrome（也可设 `CHROME_PATH`），并支持环境变量 `FFMPEG_DIR` 和 `HYPERFRAMES_BIN_DIR`（指向你本地 `hyperframes@0.8.80` 的 `node_modules\.bin`，例如 `D:\tools\hyperframes-088\node_modules\.bin`）。

如果你的 FFmpeg、HyperFrames 或虚拟环境不在默认位置，**推荐新建私有覆盖脚本（已加入 `.gitignore`，不会被提交）**，而不去改仓库跟踪的脚本：

```bat
@echo off
rem 文件名：仓库根目录 start-zk-server.local.bat（纯 ASCII 内容）
set "FFMPEG_DIR=D:\tools\ffmpeg\bin"
set "PYTHON=D:\path\to\make_video_agent\.venv\Scripts\python.exe"
```

同理，B 线可新建 `reelmimic/start-zk-fast.local.bat`（纯 ASCII 内容）设置 `PYTHON`、`FFMPEG_DIR`、`CHROME_PATH`、`HYPERFRAMES_BIN_DIR`，两个通用 `.bat` 会自动加载它们。

> 同理，MCP 工具路径可通过环境变量 `PHOTOCRAFT_BIN`、`VECTORCRAFT_BIN`、`EFFECTCRAFT_BIN`、`HYPERFRAMES_088_BIN`、`REMOTION_BASE` 提供，或写入未入库的 `mcp_servers/servers.local.json`（`mcp_servers/call_mcp.py` 会自动合并此文件作为最高优先级覆盖，并支持配置中的 `${VAR}` 环境变量展开）。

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

# 4) 从新闻选 1 条串行跑完到审核质检与交付（不走 sau；默认复用最新日报或加现场爬取由 horizon-loop 执行）
& $py run.py run --from-horizon
# 串行单条循环：每轮只选/爬 1 条，视频审核质检与交付完成后才爬下一条；--cycles 1 跑一轮退出，--cycles 0 持续循环（以后全天候用）
& $py run.py horizon-loop --cycles 1            # 默认现场调用 Horizon 爬取新闻
& $py run.py horizon-loop --cycles 1 --no-crawl # 补跑/测试：直接读最新一份 Horizon 日报

# 5) 断点续跑指定任务（从指定阶段开始）
& $py run.py run --resume <job_id> --from-stage s5_visuals
```

成功后成片与物料位于：`out/<job_id>/video.mp4`（失败则在 `out/<job_id>_FAILED/error_report.md`）。

### 方式 B：启动常驻服务（HTTP 投递 + 队列 worker + 定时器）

```powershell
# 本机回环监听（开发默认，无需 Token，但只有本机进程能访问）
& $py run.py serve --host 127.0.0.1 --port 8780

# 局域网 / 公网暴露时必须设置 Token（否则拒绝启动），推荐同时配 HTTPS 反向代理
$env:ZK_API_TOKEN = "请换成一段足够长的随机字符串"
& $py run.py serve --host 0.0.0.0 --port 8780
```

投递与查询任务（设置 `ZK_API_TOKEN` 后所有非 `/api/health` 接口需带 Bearer Token）：

```powershell
# 纯文本材料投递（推荐）
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{"material": "主题：AI 眼镜明年会不会爆发"}'
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{"source": "horizon", "top_n": 2}'
curl.exe "http://127.0.0.1:8780/api/jobs/<job_id>" -H "Authorization: Bearer $env:ZK_API_TOKEN"
```

> **关于 `material_file` 参数的安全变更**：HTTP 接口**默认拒绝读取 `material_file`**（返回 403），以防远端越权读取宿主机任意文件；请直接通过 `material` 字段传文本，或本地运行 `python run.py run --material-file 材料.txt`（本地 CLI 不受此限制）。若确需在受控内网开启 HTTP 文件读取，在 `config.json` 设 `server.allow_http_material_file=true` 和 `server.material_root` 白名单目录，仅允许读取该目录内不超过 2 MB 的 `.txt`/`.md` 文件。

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
| `paths.copywriter_env_file` | 指向 `.env` 或留空 | 读取 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 的位置；若设置了环境变量 `ZK_LLM_API_KEY` / `OPENAI_API_KEY` 则优先用环境变量 |
| `server.host/port/api_token` | `127.0.0.1` / `8780` / `""` | HTTP 监听与 Bearer Token；非回环 host 无 token 拒绝启动；建议用环境变量 `ZK_API_TOKEN` 注入 |
| `server.allow_http_material_file` / `server.material_root` | `false` / `""` | 是否允许 HTTP 请求用 `material_file` 读白名单目录内文本（默认关闭） |
| `paths.fonts_dir` | 字体目录 | 必须含阿里普惠体 3.0 的 Heavy / Bold / Regular 三个 ttf |
| `copywriter.method` | `"auto"`（模板）/ `"cli"`（兼容旧配置） | `"builtin"` 内置 LLM 直写（解耦外部文案项目）；`"auto"` 外部可用则优先用、失败回退内置；`"cli"`/`"mcp"` 强制外部 |
| `copywriter.min_cjk/max_cjk` | 210 / 345 | 汉字数超出范围时调用一次 LLM 保事实调整；目标区间 `target_min/max` 240–320 |
| `llm.fast_text_model` / `llm.vlm_model` | `glm-4-flash` / `glm-4v-flash` | 文本提炼/审片模型；VLM 的 `max_tokens` 已自动钳制 ≤1024 防 400 |
| `tts.voice/rate` | `zh-CN-YunxiNeural` / `+24%` | edge-tts 音色与语速 |
| `hybrid.image_model` | `cogview-3-flash` | s4b AI 插画生成模型（智谱免费接口） |
| `visuals.line` | `"B"` | `"B"` 默认走内置 ReelMimic；`"A"` 走参数化卡片备用线 |
| `visuals.reelmimic_root` | 仓库内 `reelmimic` 路径 | B 线 ReelMimic 根目录（含 `start-zk-fast.bat`） |
| `visuals.reelmimic_agent` | `"doubao"` | B 线画面制作智能体 CLI：`"doubao"` / `"claude"` / `"codex"`（需对应 CLI 已登录） |
| `visuals.reelmimic_base_url` | `http://127.0.0.1:4319` | ReelMimic 服务地址（与原 ReelMimic 默认 4318 隔离） |
| `visuals.reelmimic_auto_start` | `true` | Windows 下通过 `start-zk-fast.bat` 自启；Linux/macOS 下直接后台拉起 `node server/index.ts`（见第 8 节） |
| `visuals.reelmimic_quality` / `reelmimic_timeout_sec` | `"fast"` / `5400` | fast 模式：审查 1 轮、终审 0 轮、低推理强度；单轮超时上限 5400 秒 |
| `media.pexels_api_key` | `""` | 可选免费 Pexels Key，留空自动只用新闻原图与百度/必应 |
| `motion.enabled` / `motion.workers` | `true` / `4` | A 线精良动效开关（动效模板针对 1080×1920 设计，静态卡片支持横屏）与并行 Chromium 数 |
| `qc.max_retry_rounds` | `1` | 失败/质检不过线最多重试次数 |
| `qc.vlm_enabled` / `qc.ocr_check` | `true` / `true` | 是否开启 VLM 看图审片与 RapidOCR 字幕识别；`vlm_required=false` 时接口超时不误杀整片 |
| `horizon.mode` | `"report"` | `"report"` 读最新本地中文日报（零 API 成本）；`"mcp"` 现场调 `horizon-mcp` 抓新资讯打分（失败自动回退日报） |
| `notify.webhook_url` | `""` | 可选企业微信/通用 webhook，任务彻底失败时推送文本告警 |
| `douyin.enabled` | `false`（模板） | 开启后所有出片任务（CLI、HTTP、定时选题批次）在 `s8_deliver` 后自动进入 `s9_publish` 上传抖音 |
| `douyin.sau_exe` / `douyin.sau_root` | `"sau"` / `""` | `sau.exe` 路径与 `social-auto-upload` 根目录；也可用环境变量 `ZK_SAU_EXE` / `ZK_SAU_ROOT` 覆盖 |
| `douyin.account` | `"default"` | 抖音账号别名，Cookie 存为 `<sau_root>/cookies/douyin_<account>.json`，可多账号隔离 |
| `douyin.headless` | `true` | 投稿与 Cookie 预检使用无头浏览器；本机调试或需手动二次验证时可临时改 `false` |
| `douyin.title_max_chars` / `desc_max_chars` | `30` / `1000` | 标题自动截断至 30 字（完整标题/钩子保留在简介）；`include_credit_desc=true` 时自动把 `发布简介署名.txt` 追加到简介末尾且不被截断 |
| `douyin.default_tags` / `declaration` | `["AI","人工智能","科技"]` / `"内容由AI生成"` | 默认话题标签与抖音作品声明（AIGC 声明） |
| `douyin.max_attempts` / `upload_timeout_sec` | `2` / `1800` | 非认证类明确失败的重试次数上限；单次上传硬超时（超时杀整棵浏览器进程树，并标记 `uncertain` 停止盲重发） |
| `douyin.min_interval_sec` | `120` | 同一账号相邻两次投稿的最小间隔（防短时间连发触发风控） |

#### 7.1 抖音自动发布配置与命令

**为什么用 `sau` 而不是抖音官方 CLI？** 抖音开放平台官方 CLI 最新 `1.0.12`（2026-12-05 发布）已撤下投稿命令，只保留数据查询/互动管理；`social-auto-upload`（MIT 许可）提供专门的 `sau douyin login/check/upload-video` 命令，支持扫码登录、Cookie 校验、无头投稿、AI 声明、合集与定时发布。注意 Cookie 是浏览器会话，平台可能要求不定期重新扫码，**无法承诺一次登录永久免登录**，所以本集成加入了失效告警与断点重发。

**1）安装 CLI（本仓库已在本机装好；换机/服务器一键安装用下面脚本）**

```powershell
python tools/install_douyin_cli.py
# 安装器会输出 sau_exe 与 sau_root，把它们填进 config.json 的 douyin 节点；也可用环境变量 ZK_SAU_EXE、ZK_SAU_ROOT
```

安装器固定克隆 `social-auto-upload` 并锁定到实测 commit（可用 `--ref` 覆盖），在目标目录创建独立 `.venv`（Python 3.10–3.12）安装 `sau` 与 Patchright Chromium，不污染 zongkong 主环境。

**2）扫码登录（只需登录一次；Cookie 失效后再扫）**

- 双击根目录 **`抖音扫码登录.bat`**（弹出有头浏览器窗口，用手机抖音扫码并在手机上确认，窗口内自动轮询校验 Cookie，最长等 150 秒）。
- 或命令行无头登录（立即返回持久保存的二维码图片路径，不会在上游超时/退出时被删图）：

```powershell
python run.py douyin-login --account default             # 默认无头，返回 qr_image_path 后打开图片扫码
python run.py douyin-login --account default --wait-sec 150  # 生成二维码后继续轮询直到扫码成功或超时
python run.py douyin-check --account default             # 校验 Cookie：输出 valid 退出码 0，invalid 退出码 1
python run.py douyin-login --account default --force      # Cookie 仍有效但想换号/强制重登时
```

- 二维码图片保存在 `data/douyin_qrcodes/`，登录进程整体等待窗口约 3 分钟（二维码过期自动刷新并生成新文件）。**若抖音弹出短信/安全二次验证**，无头模式不便输入，请用 `--headed` 在本机重新登录。
- Cookie 文件位于 `<sau_root>/cookies/douyin_<account>.json`，**请妥善保管、不要提交 Git 或外传**。服务器迁移时只需同步该文件（同一账号先在服务器完成首次登录最稳）。

**3）自动投稿与日常控制**

本机 `config.json` 已将 `douyin.enabled` 设为 `false`（**为避免抖音风控，流水线末端默认不走 `sau` 自动上传**；`s9_publish` 默认跳过，任务在 `s7_qc` 审核质检与 `s8_deliver` 交付后结束）。串行新闻模式（`run.py horizon-loop` 或 `run --from-horizon`）更是强制给任务写入 `publish_douyin=False`，确保每轮视频审核质检/交付完成后直接爬下一条新闻，绝不触发 `sau`：

- 串行单条循环：`python run.py horizon-loop --cycles 1`（跑一轮后退出）或 `python run.py horizon-loop --cycles 0`（持续循环，每轮严格等上一轮 QC/交付结束后才爬下一条）。每轮只选 1 条未做过的新闻（数据库 `topic_history` 去重）。
- 单次手动材料任务仍可用 `--no-publish` / `--publish` 显式控制；但出于风控考虑，日常不建议开启自动上传，需要发布时由本人审核成片后手动执行下面的 `douyin-publish` 命令，或直接在抖音 App / 创作者中心上传。
- HTTP `POST /api/jobs` 请求体支持 `"publish_douyin": true/false`（默认 `douyin.enabled=false`，不传即不上传）。

**4）手动补发、重试与防重复保护**

```powershell
# 用已有任务的文案/简介（自动附带发布简介署名.txt）和成片重新投稿
python run.py douyin-publish --job-id <job_id>
# 只从第 9 阶段断点续跑（绝不重跑画面与配音；可加 --force-publish 仅用于人工确认平台未发布的情况）
python run.py run --resume <job_id> --from-stage s9_publish
# 单独上传任意 MP4；可选 --schedule "2026-12-25 12:00" 定时发布
python run.py douyin-publish --file "C:\path\to\video.mp4" --title "作品标题" --tags "AI,科技"
```

防重复与全天候安全机制：
1. **SQLite 台账去重**：按 `(视频文件 SHA256, 账号)` 记录上传状态，相同成片字节即使换了新 job_id 也只投一次（返回 `already_submitted` 并指向原任务）。
2. **结果未知不盲重发（`uncertain`）**：上传超时或进程崩溃时平台可能已收到稿件，程序杀光残留浏览器并标记 `uncertain`，拒绝自动重发；必须人工去抖音创作者中心确认未发布后，才用 `--force`（或 `--force-publish`）重发。
3. **账号级跨进程文件锁 + 最小投稿间隔**：避免多个 worker 同时写同一个 Cookie 文件或并发发布；上传前后双重检查台账。
4. **Webhook 实时告警**：配置 `notify.webhook_url` 后，Cookie 失效（节流 1 小时/次）、上传弹出短信验证码（提供 `verify_code.txt` 路径，把 6 位数字写入该文件即可自动填入，超时上限内有效）、超时待核查和投稿失败都会推送提醒。

---

## 8. Linux 服务器部署与 systemd

仓库主代码跨平台（Windows 与 Linux/macOS 均可运行；B 线自动拉起在 Windows 走 `start-zk-fast.bat`，在 Linux/macOS 直接拉起 `node server/index.ts`），Linux 部署按下面差异处理：

1. **系统包**：安装 `git curl ffmpeg fonts-noto-cjk`（FFmpeg 需含 `libx264` 与 `libass`，Ubuntu 官方包默认已带），并安装 **Node.js >= 22.18**（推荐 NodeSource 22.x 或官方二进制包）。
2. **Python 环境**：`python3.12 -m venv .venv` → `.venv/bin/pip install -r requirements.txt` → `.venv/bin/playwright install --with-deps chromium`。给 ReelMimic 单独建 `reelmimic/.venv` 安装 `reelmimic/requirements.txt`。
3. **HyperFrames 与 Chrome**：本地安装 `hyperframes@0.8.80` 并把 `node_modules/.bin` 加入 PATH；服务器无桌面 Chrome 时安装 Chromium/Google Chrome 并把路径传给 `CHROME_PATH`。
4. **`config.json` 调整（Linux 重点）**：
   - `paths.ffmpeg` / `paths.ffprobe` 指向 `/usr/bin/ffmpeg`、`/usr/bin/ffprobe`；`paths.node_exe` 填 `"node"` 或 `which node` 的绝对路径；`horizon_mcp_exe` 改为不带 `.exe` 的 Linux 可执行文件路径；`paths.*` 下所有路径改成 Linux 绝对路径。
   - `visuals.reelmimic_auto_start` 默认 `true` 即可（Linux 下代码直接用 `node` 拉起 `server/index.ts`，并自动把 `paths.mcp_python`、`paths.node_exe` 等环境变量传给它）；若想手动用 systemd/tmux 托管 ReelMimic，可设为 `false` 后按下面命令手动启动。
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
     （把 HyperFrames 路径、Chrome 路径、Python 路径换成你机器的真实路径。若配置了 `MCP_PYTHON` 环境变量并指向装有 `mcp` 包的 Python，B 线内部 `call_mcp.py` 调用桥也能正常工作。）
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
7. **Linux 服务器的抖音自动投稿**：
   - 运行 `python3.12 tools/install_douyin_cli.py`（或装到指定目录 `--dir /opt/social-auto-upload`）安装独立 `sau` 环境，并把输出的 `sau_exe` 与 `sau_root` 写进服务器 `config.json` 的 `douyin` 节点，`douyin.headless` 保持 `true`。
   - 首次登录建议在服务器上执行 `python run.py douyin-login --account default`（或 `--headed` 配合 `xvfb-run`/VNC）扫码；登录态文件保存在 `<sau_root>/cookies/douyin_<account>.json`，重启 `systemd` 不会丢失（请把 `sau_root/cookies` 放在持久盘，且容器/系统服务的 `User=` 要有读写权限）。
   - 若遇到上传中的短信二次验证，系统会通过 Webhook 推送提醒；把 6 位验证码写入 `<sau_root>/verify_code.txt` 即可由 `sau` 自动读取（文件用完自动删除）。
   - 抖音 Cookie 属于浏览器会话，官方无任何永久免登录接口；遇到风控强制重新扫码时，本流水线会安全挂起投稿（视频照常归档交付），扫码恢复后执行 `python run.py run --resume <job_id> --from-stage s9_publish` 即可补发。

---

## 9. 常见问题 FAQ

- **`ModuleNotFoundError: No module named 'mcp'`**：只有使用外部 MCP（`copywriter.method="mcp"`）或 `mcp_servers/` 调用桥时才需要 `mcp` 包，请在对应解释器（`paths.mcp_python` 或环境变量 `MCP_PYTHON`）里安装 `"mcp>=1.12,<2"`；若用内置 `builtin` 文案生成器则完全不需要 `mcp`。
- **B 线提示 `ReelMimic 服务未运行` / `start-zk-fast.bat` 报错**：请检查虚拟环境 `PYTHON`、环境变量 `FFMPEG_DIR`、`CHROME_PATH` 和 `HYPERFRAMES_BIN_DIR` 是否指向本机真实路径（建议写到 gitignore 的 `reelmimic/start-zk-fast.local.bat` 中），也可手动运行该 `.bat` 看具体报错窗口输出。
- **HyperFrames 卡死或下载 `chrome-headless-shell` 失败**：已在 `start-zk-fast.bat` 里内置了 `PRODUCER_HEADLESS_SHELL_PATH` 和 `PRODUCER_EXPERIMENTAL_FAST_CAPTURE=false` 规避这两个坑；换机器时确保里面的 Chrome 路径指向真实存在的 `chrome.exe`。
- **中文乱码 / 字幕方块字**：检查 `paths.fonts_dir` 下三个阿里普惠体文件名是否一字不差；B 线自带技能模板默认使用 Noto Sans SC（思源黑体），Linux 服务器请同时安装 `fonts-noto-cjk` 以防 HTML 画面中文缺字。
- **图片配不齐全、部分变成文字卡**：s4b 有跨类型回退护栏（AI 插画 ↔ 真实图 ↔ 纯文字卡片兜底），网络波动时单页回退是设计行为，不是卡死。可在日志里看 `media_report.json` 统计。
- **重启服务时上次 `running` 的任务怎么办**：常驻 worker / `serve` 启动时会自动扫描超过 20 分钟未更新心跳的遗留视频任务并断点续跑；也可手动执行 `python run.py run --resume <job_id> --from-stage s5_visuals`（可选阶段：`s3_script / s4_tts / s4b_hybrid / s5_visuals / s6_render / s7_qc / s8_deliver / s9_publish`）。
- **抖音自动发布提示 Cookie 失效或 `uncertain`**：Cookie 失效时先跑 `抖音扫码登录.bat`（或 `python run.py douyin-login`），再用 `python run.py douyin-publish --job-id <job_id>` 补发；`uncertain` 表示上次上传超时、平台可能已收到，请先去创作者中心确认没发，再 `python run.py douyin-publish --job-id <job_id> --force`。
- **浏览器下载 `chromium-1208` 镜像 404 / 官方 CDN 慢**：安装器在 Windows 会自动回退到本机已缓存的 Chromium（目录联接）；Linux 服务器若下载过慢可设置代理后重跑 `<sau_dir>/.venv/bin/patchright install --with-deps chromium`。
- **日志实时写入**：`run.py` 强制 stdout/stderr 行缓冲 UTF-8，用 `> logs\xxx.log 2>&1` 重定向也会逐行实时写入。
- **本地文件与目录体积**：`jobs/`、`out/`、`data/`、`logs/` 都在运行时自动创建且已被 `.gitignore` 忽略，可放心清理旧任务目录释放磁盘（清理前先确认 `queue.db` 里没有正在运行的任务）。
- **第三方素材与字体授权**：根目录已附 MIT `LICENSE`，第三方组件、Remotion 商业授权提示与字体授权说明见 `THIRD_PARTY_NOTICES.md`；A 线资产库授权台账另见 `library/b8wu2/CREDITS.json`。

---

## 10. 版本回滚

本仓库已完成 Git 初始化并推送云端，详细命令见根目录 [`GIT_GUIDE.md`](./GIT_GUIDE.md)。最常用的几条：

```powershell
git log --oneline -10              # 查看最近历史提交
git restore .                      # 放弃尚未 commit 的代码修改（不影响 config.json 和运行产物）
git revert <提交号>                 # 安全撤销某个已提交的改动
git reset --hard v0.1-initial      # 直接退回到最初基线版本（未推送的本地提交会被覆盖）
```

---

## 11. 测试、代码检查与 CI

仓库自带不依赖真实 API Key、不联网出片的 `pytest` 单元测试（覆盖 Pydantic 配置校验、口播稿提取与字数锁定、内置文案生成回退、HTTP Token 鉴权与 `material_file` 路径防越界、SQLite 任务队列与回滚索引、Horizon 日报解析、色板/语义要点纯函数以及 s5 A 线回归流程）。

```powershell
pip install -e ".[dev,mcp]"
ruff check zk run.py mcp_servers tools tests
pytest -q
```

GitHub Actions 工作流（`.github/workflows/ci.yml`）会在每次 push 到 `main`、创建 PR 时自动在 Ubuntu 上用 Python `3.10` 和 `3.12` 跑 ruff 静态检查、JSON 配置合法性校验和 pytest（含符号链接越界安全用例）。

## 12. Docker 部署（核心控制面 + A 线）

仓库提供基础 `Dockerfile` 和 `docker-compose.yml`，覆盖核心 HTTP 控制面、文案/配音/合成/A 线 Playwright 模板渲染。注意：**B 线依赖交互登录授权的豆包 CLI 与外部 HyperFrames 运行时，不建议塞进容器里跑**，生产 B 线请使用宿主机部署（第 5 / 8 节）。

```bash
cp config.example.json config.json   # 修改 config.json，建议 visuals.line 设为 "A" 用于纯容器 A 线，配置好字体挂载
export ZK_API_TOKEN="请换成强随机Token"   # 容器内监听 0.0.0.0 非回环地址，代码强制要求 Token
export OPENAI_API_KEY="你的APIKey"
docker compose up -d --build
curl http://127.0.0.1:8780/api/health
docker compose logs -f zongkong
```

若容器内需要阿里普惠体 TTF 字体，请在挂载 `config.json` 的同时挂载 `fonts/` 目录并把 `config.json` 中 `paths.fonts_dir` 设为 `/app/fonts`。

如需在容器内开启抖音自动投稿，额外叠加 `docker-compose.douyin.yml`（会构建带 `sau` 与 Patchright 的镜像并把 Cookie 存进命名卷 `douyin_cookies`）：

```bash
docker compose -f docker-compose.yml -f docker-compose.douyin.yml build
docker compose -f docker-compose.yml -f docker-compose.douyin.yml run --rm zongkong python run.py douyin-login --account default
docker compose -f docker-compose.yml -f docker-compose.douyin.yml up -d
```

容器内 `config.json` 的 `douyin` 建议写 `"sau_exe": "sau"`、`"sau_root": "/opt/social-auto-upload"`、`"headless": true`。容器内首次扫码可把生成的 `data/douyin_qrcodes/*.png` 拷出扫描；也可先在宿主机登录后把 `cookies/douyin_<account>.json` 拷入命名卷。

## 13. 开源许可与第三方授权

- 本仓库原创代码以 **MIT License** 发布（见 [`LICENSE`](./LICENSE)）。
- 内置 `reelmimic/`、Remotion、字体与第三方技能的授权各自适用原许可证，具体说明与商用注意事项请阅读 [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md)。
- 安全政策与漏洞报告渠道见 [`SECURITY.md`](./SECURITY.md)；贡献代码与提交规范见 [`CONTRIBUTING.md`](./CONTRIBUTING.md)。

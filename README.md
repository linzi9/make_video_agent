# zongkong — 视频全自动生产总控（最小可用闭环 MVP）

本工程按 8 阶段流水线把目录下已有的工具与智能体串成一条无人值守的视频生产线：

```text
[1 触发] 定时器 / 外部 HTTP 投递主题或材料 / 参考视频链接或本地路径
   ▼
[2 热点选题] Horizon（读日报解析 Top N / 调 horizon-mcp 现场抓取），自动去重防重复出片
   │  批次任务会把 Top N 拆成 N 个独立子任务进入 SQLite 队列
   ▼
[3 口播稿] ai-copywriter-agent（mcp_server.py CLI 或 MCP 工具 generate_douyin_script）
   │  产出 240–320 字稿 → 代码校验字数 → 锁定 script.txt + sha256（下游哈希校验禁改）
   ▼
[4 配音与时间轴] edge-tts 分页配音（WordBoundary 词级时间戳）→ timeline.json + 横屏 1920×1080 圆角 ASS 字幕 + voice_full.wav
   ▼
[4b 混合素材]（s4b_hybrid，画面生产前新增）AI 插画 + 真实网络图片【同片混合】
   │  轻量模型按每页台词选择：具体品牌/产品/事件 → 搜真实网图（新闻原图 → 百度/必应国内版免Key → 可选 Pexels）；
   │  抽象原理/比喻/趋势 → 智谱免费 CogView-3-Flash 生成实物隐喻插画（敏感词清洗 + glm-4v-flash 乱码体检 + 串行限速退避）。
   │  数量护栏保证两类素材都有（默认 AI 3–7 页、真实 ≥2 页）；某页素材失败自动跨类型回退，最差退回纯文字卡片。
   │  配置：config.json 的 hybrid.*（enabled、min_ai_slides、max_ai_slides、vlm_text_check 等）；断点续跑支持 `--from-stage s4b_hybrid`。
   ▼
[5 画面生产] 按任务 visual_line 分流（默认 B 线 ReelMimic 精良画面，A 线保留为可选备用）：
   │  A（可选量产备用，--line A 时启用，b8wu2 动效引擎 motion_visuals.py，仅 1080×1920 生效）：
   │     · 资产库：library/b8wu2/（迁移自 reelmimic 工程 20261222-b8wu2 的 STYLE.md 配色/母题参数、
   │       Noto Sans SC Black/Bold SIL OFL 字体、米黄纸纹/深蓝纸纹/颗粒贴图、Freesound 7 个授权音效、CREDITS.json 授权台账）
   │     · 动态效果：back.out 回弹卡片错峰弹入、标题逐字/词打出、大数字滚动后停住+冲击环+纸屑外散、
   │       深色流程光点引导、双线斜盖印章砸下（含 4 帧纸面震颤）、明↔暗色彩弧线（中段 ~22% 深蓝暗场后回温米黄）
   │     · 字幕：b8wu2 同款白字粗黑描边+深蓝圆角底条+数字/英文品牌橙红高亮（直接在模板内绘制，与口播毫秒级对齐）
   │     · 所有 s4b 分配到的 AI 插画与真实图 100% 出镜（真实图 contain 完整显示不裁 logo/文字，AI 图明确标注「AI生成插画」）
   │     · 多 worker 并行逐帧渲染（默认 4 个独立 Chromium 实例）→ 分页 MP4；若异常自动回退原静态卡片模板，绝不卡死产线
   │  可选参考片：给参考视频时仍自动抽帧提色板供页面要点层参考
   └─ B（默认主线）：调用 zongkong 内置复制份 ReelMimic（zongkong/reelmimic，端口 4319，fast 极速模式）
        · 无参考片：种子脚本按锁定文案生成风格基线 report.json + 3 套候选风格母本视觉板，由 AI 导演自主判定并撰写
          完整 STYLE.md / peaks.json / route.json（原风格拆解模板与 6 节契约完整保留，仅追加文案驱动分支）
        · 上传锁定 script.txt、timeline.json、voice.wav 以及 s4b 的 AI 插画 + 真实网图（附 media_manifest.json）；
          自动 approve 企划、自动 waive/ resume 处理 needs_input，质检回退时复用已完成外包画面不重复外包
        · 极速参数：castRounds=1、chunkRounds=1（每段一次整体合并审查）、finalRounds=0（终审直接跳过）、
          DOUBAO_EFFORT=low（覆盖系统级注册表 DOUBAO_EFFORT=max）、单回合 35 分钟超时保护、关闭单镜 watcher
        · ReelMimic 只输出 1920×1080 纯画面 MP4（不烧底部字幕、不做 TTS 混音）
   ▼
[6 合成混音] FFmpeg（B 线默认）：取 ReelMimic 画面（tpad+trim 精确对齐 timeline.total）+ zongkong voice_full.wav 配音
             + 原创程序 BGM（侧链压低）+ loudnorm(-16 LUFS) + 烧录 zongkong ASS 硬字幕 → 音画字幕严丝合缝；
             A 线沿用原动效拼接 / 静态 zoompan + ASS 烧录合成
   ▼
[7 自动质检] ffprobe 规格(1920×1080)/时长(与 timeline.total 偏差≤1s) + blackdetect 黑帧 + volumedetect 音量
             + RapidOCR 字幕区识别 + 智谱 glm-4v-flash 看 6 宫格拼图（B 线混音合成后全项检查，不再跳过）
   │  不过线 → 回退对应环节修（默认最多重试 1 次，绝不无限返工）
   ▼
[8 交付归档] out/<job_id>/：video.mp4 + script.txt + script.md + subtitles.ass + timeline.json + ASSETS.md（素材来源与授权清单）+ qc_report.json
             + 发布简介署名.txt；失败时 out/<job_id>_FAILED/error_report.md + 可选 webhook 推送
```

---

## 1. 本机目录与运行环境

- 工程目录：`C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong`
- 主解释器（运行 `run.py`）：`C:\Users\MECHREVO\Desktop\yingshihouqi\.venv\Scripts\python.exe`
  （复用根 `.venv` 已有的 `edge-tts 7.4.2`、`playwright`、`Pillow`、`numpy`、`rapidocr_onnxruntime`）
- MCP / 文案解释器：`ai-copywriter-agent\.venv\Scripts\python.exe`（装好了 `mcp==1.12.4`，并配好智谱 Key 于 `.env`）
- API Key 来源：`zongkong` **不把 Key 写进 config.json**，每次从 `config.json` 的 `paths.copywriter_env_file`（默认指向 `ai-copywriter-agent\.env`）读取 `OPENAI_API_KEY` 和 `OPENAI_BASE_URL`。卡片要点文字提炼用 `llm.fast_text_model`（默认 `glm-4-flash`，纯文本免费且支持大输出）；VLM 看图审片用 `llm.vlm_model`（默认 `glm-4v-flash`，代码已自动将其 `max_tokens` 钳制在 ≤1024 防止 400）。

---

## 2. 快速开始（本机）

### 方式 A：命令行同步出片

打开 PowerShell：

```powershell
$py = "C:\Users\MECHREVO\Desktop\yingshihouqi\.venv\Scripts\python.exe"
cd "C:\Users\MECHREVO\Desktop\yingshihouqi\zongkong"

# 1) 外部投递主题/材料直跑出片（默认 B 线：内置 ReelMimic 出画面 + 总控配音混音字幕，1920×1080）
& $py run.py run --material "主题：新能源车价格战对普通买车人的影响"

# 2) 从 Horizon 最新日报自动选评分最高的 Top N 出片（走完整 8 阶段，含 s2 选题去重）
& $py run.py run --from-horizon --top-n 1

# 3) 带参考视频（提配色/节奏覆盖模板；给本地路径或抖音/B站链接均可）
& $py run.py run --material "..." --ref "C:\path\to\reference.mp4"
& $py run.py run --material "..." --ref "https://www.bilibili.com/video/BVxxxx"
```

### 方式 B：启动常驻服务（HTTP 投递 + 队列 worker + 定时器）

双击 `启动总控服务.bat`（监听 `0.0.0.0:8780`），或命令行启动：

```powershell
& $py run.py serve --host 0.0.0.0 --port 8780
```

外部系统或其他智能体投递任务（纯 JSON）：

```powershell
# 投递一段文字材料
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{\"material\": \"主题：AI 眼镜明年会不会爆发\"}'

# 触发 Horizon 自动选 Top N
curl.exe -X POST "http://127.0.0.1:8780/api/jobs" -H "Content-Type: application/json" -d '{\"source\": \"horizon\", \"top_n\": 2}'

# 查询任务进度与成片路径
curl.exe "http://127.0.0.1:8780/api/jobs/<job_id>"
```

其他入口：
- `python run.py submit --material "..."`：只写入 SQLite 队列（`data/queue.db`），由 `python run.py worker` 消费。
- `python run.py status --limit 10`：查看最近任务状态、重试次数和成片路径。

### 定时自动出片

编辑 `config.json` 的 `schedule.times`（24 小时制，支持多个时间点）：

```json
"schedule": { "times": ["08:00", "16:00"] }
```

`serve` 进程和 `worker` 进程内置的定时器到点会自动派发一个 `horizon_batch` 任务：读取 Horizon Top N（跳过 `topic_history` 表里已经做过的选题），拆成 N 个子任务依次生产成片。已触发日期记录在 `data/schedule_state.json`，重启服务不会同一天重复触发同一时间槽。

---

## 3. 配置说明（`config.json`）

| 字段 | 默认 | 说明 |
|---|---|---|
| `video.width/height/fps` | 1920×1080 / 30 | 横屏 16:9 默认（字幕 PlayRes 与字号按高度自适应） |
| `video.min_duration/max_duration` | 25 / 180 | 质检允许的总时长范围（秒） |
| `copywriter.min_cjk/max_cjk` | 210 / 345 | 汉字数超出范围时调一次保事实字数调整；目标区间 `target_min/max` 240–320 |
| `copywriter.method` | `"cli"` | 默认走 `mcp_server.py --cli-file`（纯 JSON 返回最稳），也可设 `"mcp"` 走 STDIO 调 `generate_douyin_script` |
| `tts.voice/rate` | `zh-CN-YunxiNeural` / `+24%` | edge-tts 音色与语速；字幕按 WordBoundary 词边界切分高亮 |
| `visuals.default_preset` | `paper_tech` | 另有 `dark_tech` 可选；给参考视频时会覆盖强调色 `accent`/`accent2` |
| `media.enabled` | `true` | A 线是否检索真实配图；设为 `false` 则全部回到纯文字信息卡片 |
| `media.pexels_api_key` | `""` | 可选 Pexels 免费 API Key（邮箱注册即送，图片免费可商用）；留空则自动只用前两层免费来源，代码不含任何需外币付费的图库/搜索接口 |
| `visuals.line` | `"B"` | 默认走内置复制份 ReelMimic 出精良画面；`"A"` 可切回旧参数化模板备用 |
| `visuals.reelmimic_base_url` | `http://127.0.0.1:4319` | 复制份 ReelMimic 服务地址（与原 ReelMimic 4318 完全隔离） |
| `visuals.reelmimic_root` | `zongkong/reelmimic` | 复制份根目录（独立 `projects/`，共用原 `.venv` 的 Python 依赖） |
| `visuals.reelmimic_auto_start` | `true` | s5 发现 4319 未运行时自动后台启动 `start-zk-fast.bat` 并等待健康检查 |
| `visuals.reelmimic_quality` | `"fast"` | fast 极速模式：审查 1 轮、终审 0 轮、`REELMIMIC_EFFORT=low` |
| `visuals.reelmimic_timeout_sec` | `5400` | 单次外包超时上限（秒）；超时或失败走状态机重试（最多 1 次） |
| `motion.enabled` | `true` | A 线精良动效总开关（仅 1080×1920 生效）；设 `false` 回退静态卡片模板；动效异常也会自动回退 |
| `motion.brand_label` / `motion.creator_name` | `"每日 AI 科技快报"` / `"霖子"` | 左上常驻深蓝胶带栏目名、结尾关注胶囊账号名 |
| `motion.workers` | `4` | 并行逐帧渲染的 Chromium 实例数（CPU/内存紧张可调为 2） |
| `motion.dark_arc_enabled` | `true` | 是否启用「暖米黄 → 中段深蓝暗场 → 回温米黄」色彩情绪弧线 |
| `qc.max_retry_rounds` | `1` | **失败/质检不过线最多重试 1 次**；重试后仍不过线则标记 `failed` 并写错误报告 |
| `qc.vlm_enabled` / `qc.vlm_required` | `true` / `false` | VLM 审片开启；`vlm_required=false` 表示视觉接口临时超时不误杀整条片（明确判 `pass:false` 仍会触发 1 次回退重做画面） |
| `horizon.mode` | `"report"` | `"report"`：直接解析 `data/summaries/horizon-*-zh.md` 最新日报（零 API 成本）；`"mcp"`：现场调 `horizon-mcp.exe` 抓 24h 新资讯→LLM 打分→过滤出条目（耗时数分钟，失败自动回退日报） |
| `notify.webhook_url` | `""` | 可选企业微信/通用 webhook URL，任务彻底失败时推送文本告警 |

### A 线（量产线）与 B 线（ReelMimic 精品线）说明

- **A 线**（已实测端到端跑通）：画面为参数化信息卡片（上半区圆角大图框带右下角/右上角大数字浮标与来源角标，下半区 01/02/03 要点条；未配到图的页走原版大数字/大要点卡），底部深底圆角字幕条与上方卡片留有安全间距；字幕 100% 取自锁定 `script.txt`。
- **三层配图与版权标注**：① 选题原文 `og:image` / 正文图（若为 HackerNews 讨论页会自动解析原站链接）→ ② 百度图片 `acjson` + 必应 `images/async`（免 Key、国内直连，支持百度 CDN 回退与 Bing 缩略图回退）→ ③ 可选 Pexels API。下载图片统一 PIL 校验尺寸并转 RGB JPEG、感知哈希去重，所有配图的来源页、图片直链与授权说明自动写入 `05_visuals/asset_manifest.json` 并汇总到最终交付的 `ASSETS.md`，检索统计写入 `05_visuals/media_report.json`。
- **B 线（默认主线：zongkong 内置复制份 ReelMimic 极速模式，已按 16:9 改造）**：
  1. **零参考片可用**：直接按文案识别并设计美术风格（`seed_style_board.py` 生成基线测量、三套候选母本视觉板与版式母题图供 AI 看板定风格）；不强制上传参考视频。
  2. **全自动无人值守**：服务未启动自动拉起 `start-zk-fast.bat`（4319 端口）；创建任务时传入 `no_reference=1` 和 `castRounds=1 / chunkRounds=1 / finalRounds=0`；到 `plan_review` 自动核准并自动 `waive` 非必要开放素材，遇 `needs_input` 自动 `waive` + `resume`/`accept`。
  3. **音画字幕职责分离**：ReelMimic 专注做精良的 HTML/GSAP/HyperFrames 动效画面（1920×1080 纯画面，对齐 `timeline.json` 页边界与 `total`，画面下方 `y > 820 px` 留空不画字幕）；s6 由 zongkong 混入锁定的 `voice_full.wav`、侧链压低原创 BGM 与 loudnorm，并烧录 `subtitles.ass`（避免双字幕、配音改词或时长错位）。
  4. **MCP 与技能生态**：复制份已配置 PhotoCraft / VectorCraft / EffectCraft 三个官方 MCP（不重复造）与 Remotion / HyperFrames 两个本地自研 MCP，配套技能与 `call_mcp.py` 调用桥见 `mcp_servers/README.md`（复制份内也有 `MCP_SETUP.md`）。原参考片复刻模式在原 ReelMimic 目录完整保留、未作改动。

---

## 3b. 外部智能体如何调用 zongkong 的 ReelMimic 画面能力

`zongkong/reelmimic` 已配有标准 `.mcp.json` 与 5 个技能的说明；如需把 `photocraft`、`vectorcraft`、`effectcraft`、`remotion`、`hyperframes` 也导入豆包桌面端作为连接器，可使用 `mcp_servers/servers.json` 里的 `command` / `args` / `env` 直接填写。

---

## 4. 迁到 Linux 服务器部署清单

1. 安装系统依赖：`ffmpeg`（需含 `libx264`、`libass` 的完整编译版，如 Ubuntu/Debian `apt install ffmpeg` 即可）、`node`（≥20）、Playwright Chromium 依赖（`npx playwright install-deps chromium`）、`yt-dlp`。
2. Python 环境：建一个 Python 3.11/3.12 venv，安装：
   `pip install "edge-tts==7.4.2" playwright pillow numpy rapidocr-onnxruntime openai python-dotenv agno chromadb "mcp==1.12.4"`（若把 `ai-copywriter-agent` 和 `zongkong` 放同一 venv，一个环境就够）。
   安装浏览器：`playwright install chromium`。
3. 拷入子项目：`ai-copywriter-agent`（含已建好的 `tmp/chroma` 向量库、`.env` 和 `transcriptions.json`）、`xinwenhuoqu`（Horizon）、`video-deconstructor`（可选）。
4. 复制 `config.example.json` 为 `config.json`，修改 `paths` 下所有路径为 Linux 路径，并把 `ffmpeg` / `ffprobe` 指向 `/usr/bin/ffmpeg`、`/usr/bin/ffprobe`；把 `horizon.mode` 按需设为 `mcp`（服务器上没有旧日报也能抓新热点，注意 `horizon-mcp.exe` 改为该 venv 的 `horizon-mcp` 二进制）。
5. 上传中文字体到服务器目录并在 `paths.fonts_dir` 指向（阿里普惠体 3.0 的 3 个 TTF 文件直接拷过去即可，ASS 用 `fontsdir` 自动加载，HTML 用本地 `file://` 加载）。
6. 用 `zongkong.service` 注册为 systemd 服务（`cp zongkong.service /etc/systemd/system/ && systemctl enable --now zongkong`），`Restart=always` 可崩溃自拉起；把数据库 `data/queue.db` 放在本地 SSD 目录（不要放 NFS）。

## 5. 常见问题

- **重启服务时上次 `running` 的任务怎么办**：常驻 worker（或 `serve`）启动时会自动扫描超过 20 分钟未更新心跳的遗留视频任务，调用断点续跑逻辑从当前阶段接着做（不会重跑前序已完成阶段，也不会重复写入防重复选题记录）；也可手动断点续跑：
  ```powershell
  & $py run.py run --resume <job_id> --from-stage s5_visuals
  ```
  `--from-stage` 可选 `s3_script / s4_tts / s4b_hybrid / s5_visuals / s6_render / s7_qc / s8_deliver`。
- **日志重定向到文件**：`run.py` 已强制 stdout/stderr 行缓冲 UTF-8，使用 `> logs\xxx.log 2>&1` 重定向时日志也会实时逐行写入。
- **想关自动字幕 OCR 或 VLM**：`config.json` → `qc.ocr_check=false` / `qc.vlm_enabled=false`。
- **成品要发抖音吗**：本工程交付到 `out/<job_id>/video.mp4`，不包含自动发布抖音账号（发布需要单独走抖音开放平台或人工上传，避免风控）。

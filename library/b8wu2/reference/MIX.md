# 共用混音规格（build/MIX.md）— 全片锁定，镜头档只读

三条音轨都已经烘焙成 48 kHz／双声道／16-bit WAV、精确 75.000 s，直接挂在 `build/index.html` 的 host 层：

| `<audio>` id | 文件 | track-index | 内容 |
|---|---|---|---|
| `a-vo` | `build/assets/audio/voiceover.wav` | 10 | 旁白（`inputs/voiceover.mp3`），−16.0 LUFS，真峰值 −4.0 dBTP，+0.2 dB 增益，尾部补静音到 75.0 s |
| `a-bgm` | `build/assets/audio/bgm_ducked.wav` | 11 | 配乐（`inputs/bgm.mp3` 25.496–100.496 s），已做旁白闪避、P1/P2 屏息压低、P1 低通、印章让位、72.8–75.0 s（2.2 s）淡出 |
| `a-sfx` | `build/assets/audio/sfx.wav` | 12 | 全部镜头 SFX cue（来源 `build/assets/sfx/*.wav`，不动原始档）已按 `plan.json` 的时间与 dB 烘焙在这条轨道 |

- 重新生成：`C:\Users\MECHREVO\Desktop\yingshihouqi\reelmimic\.venv\Scripts\python.exe projects\20261222-b8wu2\build\tools\build_audio.py`（脚本在 `build/tools/build_audio.py`；需要 ffmpeg，脚本使用 `C:\Users\MECHREVO\Desktop\jiaoyu\runtime\ffmpeg\bin\ffmpeg.exe`）。
- 实测报告：`out/check/mix_report.json`。
- **镜头档不要自己加 `<audio>` 或写音量动画**；组装修剪音量只动 host 三条轨或回到 `build_audio.py` 重烘。

## 实测（本机 ffmpeg 6.1.1 ebur128 / numpy RMS）

| 项目 | 结果 |
|---|---|
| 旁白 | I = −16.0 LUFS，LRA 2.3 LU，True peak = −4.0 dBTP |
| 配乐（ducked 全段） | I = −27.8 LUFS，LRA 4.7 LU，True peak = −14.3 dBTP |
| 旁白波形下配乐相对旁白（10–20 s RMS 差） | 旁白比配乐高 13.16 dB（目标 10–14 dB） |
| 配乐在旁白空档 RMS（05: 57.22–57.50 s） | −26.25 dBFS（目标 −24 ～ −28） |
| 配乐在旁白空档 RMS（04: 62.62–63.00 s） | −25.95 dBFS |
| 成片混音（三轨相加） | I = −15.8 LUFS，LRA 2.2 LU，True peak = −2.9 dBTP |
| 片尾 VO 结束后的静场 RMS（73.10–73.55 s，含 2.2 s 淡出起点） | −24.04 dBFS |
| SFX 轨峰值 | −9.68 dBFS（P1 爆点提到 −7 dB 后；全部 cue 仍压在旁白之下） |

> 备注：55.66–55.80 s 不是真静音，旁白实际尾音延续到约 55.8 s（EBU R128 的 C26 字幕从 55.82 s 开始），所以不拿来量配乐空档；真正的旁白空档是 57.22–57.50 与 62.62–63.00 s。

## 配乐处理（`build_audio.py` 第 2 段）

1. 截取 `inputs/bgm.mp3` **25.496–100.496 s**（原曲 46.42 s 的 lift 正好落在本片 20.92 s = P1 hit；152 BPM，offset 0）。
2. 以 62.62–63.00 s 空档的 RMS = −26.0 dBFS 定基线；全段峰值 −14.3 dBTP，不削波。
3. 旁白闪避：由旁白 10 ms 方块 RMS（阈值 −40 dBFS）生成 80 ms attack／260 ms release 包络；语音下额外压低 2.06 dB（即语音下配乐约比旁白 RMS 低 13.2 dB），空档回升到基线。
4. 特殊处理：
   - P1 屏息 **20.46–20.92 s**：额外 −14 dB，并在这 0.46 s 内把配乐换成 420 Hz 四阶低通（30 ms 交叉淡化），20.92 s 随 `impact` 放开。
   - P2 蹲伏 **49.35–50.13 s**：额外 −6 dB（20 ms 边沿），50.13 s 随 `impact` 放开。
   - P2 印章 **51.66 s**：瞬间让出 3 dB，0.25 s（到 51.91 s）线性恢复。
   - 片尾 **72.8–75.0 s**：2.2 s 余弦淡出到 0；不会硬切黑，画面与胶带保持最后一格。

## SFX cue（`plan.json` 各镜 sfx 表，已全部烘焙进 `sfx.wav`）

- 每镜常规 pop/whoosh/chime 按 plan 的 dB 直接叠加；pop 用 −21 ～ −24 dB，whoosh −22 ～ −26 dB，chime −22 ～ −29 dB（与 pop 同刻时让 chime 低 6 ～ 8 dB，避免双高频叠加过响）。
- S4 riser：`riser.wav` 只有 1.345 s，脚本把两颗交叉叠成 2.61 s，增益从 −28 线性升到 −20 dB，**20.46 s 硬切**（12 ms 防咔嗒收尾），让 20.46–20.92 只剩压低＋低通的配乐和旁白「拿到」。
- S5 爆点：`impact` **20.95 s −7 dB**（起音较 20.92 晚 30 ms，仍在第 628 帧 20.933–20.967 内，截 0.32 s 带 30 ms 尾淡）＋`chime` **20.92 s −15 dB**；旁白「分」在约 21.06 s 起，不抢字头。
- S6 新 sfx 对时（配合新动画节点）：whoosh 26.50 −24、pop 27.60 −24、pop 27.85 −21、pop 28.42 −23、pop 30.20 −23、pop 32.76 −21 ＋ chime 32.76 −27、pop 34.40 −23（旧稿的 27.25 pop 已删、27.60／27.85 pop 为新增）。
- S7 riser 42.30–43.20 s（−28 dB，尾淡 40 ms）→ 43.35 s pop。
- S8 riser **49.15–50.13 s**：−30 → −22 dB，后段 120 ms 渐弱收在 50.13 s `impact` 前。
- S9 爆点 **50.13 s**：`impact` −12 dB＋`chime` −19 dB；**51.66 s** `stamp` −13 dB（0.34 s 原长）。
- S11 riser 63.55–64.05 s（−28 dB）→ 64.05 s pop＋轻 chime；S12 结尾 chime 65.80 / 72.10。
- `plan.json` 里的 `0` dB 是相对各 SFX 成品（峰值 −3 dBFS）的施加增益，合成后整体 SFX 轨峰值 −9.68 dBFS（P1 爆点提到 −7 dB 后）。

## 来源与署名（发布时需保留）

配乐与旁白为使用者提供；音效来自 `fetch_assets.py` 授权安全来源，详见 `assets/ASSETS.md`：
- `pop.wav` — BeezleFM，CC BY 4.0
- `whoosh.wav` — _bepis，CC BY 4.0
- `riser.wav` — soneproject，CC0
- `impact.wav` — MeijstroAudio，CC BY 4.0
- `stamp.wav` — eddies2000，CC0
- `chime.wav` — BeezleFM，CC BY 3.0
- 备用 `whoosh_air.wav` — alirabiei，CC BY 3.0（本版未用）

CC BY 发布时需署名：**BeezleFM、_bepis、MeijstroAudio**（可在片尾简介或置顶评论中署名；画面中不新增署名行）。
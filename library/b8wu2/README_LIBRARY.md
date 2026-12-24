# b8wu2 可复用资产库（迁移自 reelmimic `projects/20261222-b8wu2`）

本目录资产均从 `C:\Users\MECHREVO\Desktop\yingshihouqi\reelmimic\projects\20261222-b8wu2` **复制**而来，未改动原工程任何文件。

## 目录说明
- `analysis/`：参考片风格拆解 `STYLE.md`、`report.json`、`peaks.json` 以及提炼给程序读取的 `STYLE_DNA.json`（配色、缓动曲线 `back.out`、明暗弧线比例、混音闪避与 SFX 电平参数）。
- `fonts/`：Noto Sans SC Black/Bold、Source Han Sans SC Heavy 及 SIL OFL 1.1 许可文本（商用合规，服务器部署随目录一起拷走即可保证字形不乱码）。
- `sfx/`：7 个已处理好的 48kHz WAV 音效（pop / chime / whoosh / whoosh_air / impact / riser / stamp），来源与授权见 `CREDITS.json` 与 `LICENSES.md`。
- `textures/`：米黄纸纹 `paper_cream.png`、深蓝暗场纸纹 `paper_dark.png`、颗粒收尾层 `grain.png`。
- `stock/`：三张在 b8wu2 `brief.md` v4 中已由所有者确认无版权可直接发布的通用场景照（机房、金融终端、欧盟大楼），可在对应主题页作为补充实景空镜。
- `vendor/`：`gsap.min.js`（供后续自定义镜头脚本使用）。
- `reference/`：原工程 `STORYBOARD.md`、`MIX.md`、12 个横屏合成 `S1–S12.html` 与 `kit.js / fx.js / host.js / score.js`。
  - **注意**：`reference/` 仅供学习、再创作与版式参考，不会被自动拼进无关主题视频；原工程里的 Anthropic / Artificial Analysis 特定截图只留在 reelmimic 原目录，绝不跨主题混用，防止张冠李戴。

## CC BY 署名提醒
`pop.wav / chime.wav`（BeezleFM）、`whoosh.wav`（_bepis）、`impact.wav`（MeijstroAudio）为 CC BY 授权；`riser.wav`、`stamp.wav` 为 CC0 免署名。
`zongkong` 混音时会按**实际用到的音效**自动在交付目录 `out/<job_id>/ASSETS.md` 和 `发布简介署名.txt` 中写入对应作者与许可证，发布抖音时把 `发布简介署名.txt` 内容粘贴进视频简介即可合规。

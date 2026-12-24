# Third-Party Notices（第三方组件与资产授权说明）

本仓库的主体代码（`zk/`、`run.py`、`templates/`、`mcp_servers/`、`tools/` 等）以根目录 `LICENSE`（MIT License）授权。

仓库内同时内置（vendor）或引用了以下第三方组件与资产，各自适用其原始许可证。商用或二次分发前请务必阅读对应条款：

## 1. 内置代码与框架（`reelmimic/` 等）

| 组件 | 位置 | 授权 / 备注 |
| --- | --- | --- |
| ReelMimic（含本项目的 fast 定制副本） | `reelmimic/` | MIT License，原许可证文件保留于 `reelmimic/LICENSE`；本仓库在其上增加了 fast 极速模式、无参考片文案风格判定、`zk` 对接接口等改动。 |
| Remotion | `reelmimic/app`（Node 依赖声明） | **注意：Remotion 并非纯 MIT 开源协议**，采用 Remotion License（对个人和小团队有免费额度，超过规模或特定用途需购买商业 License）。商业部署 B 线 Remotion 渲染前请查阅 <https://github.com/remotion-dev/remotion/blob/main/LICENSE.md>。 |
| HyperFrames | 外部 Node 运行时（未随仓库分发二进制，仅调用接口） | 按其上游仓库许可证执行；请安装本地运行时后通过环境变量指向。 |
| PhotoCraft / VectorCraft / EffectCraft / video-deconstructor 技能文件 | `reelmimic/.claude/skills/`、`reelmimic/.agents/skills/` | 各工具附带的说明文档与调用脚本，遵循各项目自身许可证；外部 CLI 二进制不在本仓库内。 |
| social-auto-upload（抖音投稿 CLI `sau`） | 外部独立克隆与安装（未 vendor 进本仓库；由 `tools/install_douyin_cli.py` 或 Docker 构建参数安装） | MIT License，Copyright (c) 2023 dreammis，<https://github.com/dreammis/social-auto-upload>。调用其 `sau douyin` 命令完成 Cookie 校验与视频投稿。 |

## 2. 字体资产

| 字体 | 常见用途 | 授权 |
| --- | --- | --- |
| Noto Sans SC（思源黑体同源） | B 线 / 动效卡片画面字体 | SIL Open Font License 1.1（可免费商用、嵌入与修改，需保留字体许可声明） |
| 阿里巴巴普惠体 3.0（Alibaba PuHuiTi） | A 线卡片与底部硬字幕 | 阿里巴巴普惠体官方免费商用授权（允许免费商业使用，禁止单独售卖字体文件本身；完整授权书以阿里官方发布为准） |

## 3. 在线服务与素材（运行期调用，非本仓库授权内容）

- **edge-tts 微软在线语音**：仅用于开发测试与内部工作流时相对方便；若用于商业变现或大规模生产，请确认微软服务条款或替换为有明确商用授权的 TTS（如自有录音或授权 TTS 服务）。代码在 `s4_tts` 与 `s3` 锁定机制上与音色解耦。
- **LLM / VLM 接口**（智谱 GLM、OpenAI 兼容接口等）：调用方需自备 API Key 并遵守对应服务商条款与计费规则。
- **AI 插画与网络图片素材**：AI 生成图（如 cogview）遵循生成平台条款；新闻原图与搜索引擎图片版权归原作者所有，资讯评论引用建议标注来源，商业投流前请自行核实图片商用授权。`s5_visuals` 会自动输出 `asset_manifest.json` 记录素材来源，便于审片核对。

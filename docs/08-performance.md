# 第 08 阶段：性能优化与按需媒体获取（Performance & Minimal Media Acquisition）

> 基线提交：`171cf52`（07 阶段完成）  
> 目标：在不削弱归属校验与授权边界的前提下，降低从发送视频链接到获得首份可用证据之间的等待时间、下载量和本地资源消耗。

---

## 1. 性能基线与优化前后对比

### 1.1 测试环境与样本

- **主机**：Windows 11（本机 `chenshow`），AMD Radeon RX 7700 XT，Python 3.13.14，Node v26.13.0，Vulkan `whisper.cpp`。
- **本地真实样片**：`test-media/test_zh_small.mp4`（24.01 s，640×360，总计 304,217 B；拆轨后 `video.m4s` 173,976 B + `audio.m4s` 124,366 B）。
- **HLS 传输基准**：本机 Node 模拟服务器，24 个分片 × 64 KiB（共 1.5 MiB），单分片模拟 35 ms RTT。

### 1.2 优化前后实测对比（真机同环境、同样本）

| 场景 / 路径 | 媒体下载量 | 校验 / 重封装耗时 | 本地 ASR 耗时 | 首份文字可用耗时 | 延迟取首帧耗时 | 备注 |
|---|---:|---:|---:|---:|---:|---|
| **基线**：双轨全量 + 本地 ASR | 298,342 B | 1.846 s | 4.079 s | **5.925 s** | 0.131 s（已有原片） | 原有必经路径 |
| **优化 A**：`text_only` 命中平台字幕 | **0 B**（-100%） | 0 s | 0 s | **0.0058 s** | — | 跳过下载、FFmpeg 与 ASR |
| **优化 B**：`text_only` 无字幕回退音轨 | **124,366 B**（-58.3%） | 0.239 s（7.7x 快） | 4.055 s | **4.295 s**（-27.5%） | — | 1080P B 站视频实际可省 85%–95% 流量 |
| **优化 C**：已有文字后按需拉取视频（`refresh_media=true`） | 173,976 B（仅视频轨） | 0.954 s | **0 s**（复用文字） | 0.0048 s（复用） | **1.090 s**（含校验+首帧） | 不重复转写，原需 ~6.06 s |
| **HLS 串行基线**（`concurrency=1`） | 1,572,864 B | — | — | — | — | **1,146 ms**（24×64 KiB，35 ms RTT） |
| **HLS 有界并发**（`concurrency=4`） | 1,572,864 B | — | — | — | — | **289 ms**（**3.97x 提速**） |

> **说明**：以上为本机真机 Python/FFmpeg/Vulkan 与本地 Node 模拟传输实测结果，**未用模拟数据替代真实站点耗时**。因本机日常运行目录 `H:\WorkBuddyData\kinolens` 的旧版 MCP 进程持续占用 Edge 主桥接管道（按红线未强杀该进程），真实公网 B 站 / 抖音 / HLS 演示页的端到端浏览器实测待用户刷新扩展并重启日常 MCP 实例后复测。

---

## 2. 核心实现与设计取舍

### 2.1 B 站多清晰度选择（`extension/adapters/select.mjs`）

- `inspectPlayer()` 改为保留结构化轨道元数据 `videoTracks` / `audioTracks`（`id`、`width`、`height`、`bandwidth`、`codecs`、`mimeType`、`frameRate`、`urls` 及 `bvid`/`cid`/`part`），同时保留原有 `video`/`audio` 数组以兼容旧调用。
- 内部清晰度策略（`quality` 参数）：
  - `standard` / `auto`（默认）：优先 360P–480P（同档优先 AVC/H.264 与更低码率）。
  - `ocr` / `screen` / `tutorial`：优先 720P–1080P。
  - `high` / `detail`：选择可用最高清晰度。
  - 显式指定（`360p` / `480p` / `720p` / `1080p` / `4k`）：尊重用户选择。
- **安全不变式**：同一播放器数据中**必须至少有一条轨道被 `webRequest` 实际观测到**，且严格校验 BV、CID、分 P 与白名单域名；仅当归属证据充分且具备结构化轨道元数据时才允许选择未实际播放的低清轨道，否则一律回退到已观测轨道。

### 2.2 平台字幕优先（`extension/adapters/subtitles.mjs` + `manifest.json`）

- 权限最小化：`extension/manifest.json` 仅新增 `https://api.bilibili.com/*`（查询授权作品字幕列表）与 `https://aisubtitle.hdslb.com/*`（拉取人工及平台 AI 字幕正文）；未放宽至通配符 `*.hdslb.com`。
- 设计可扩展字幕适配入口 `getSubtitleAdapter(site)`，首期实现 B 站（不引入 YouTube 下载器）。
- 严格校验：核对 BV、CID、分 P；拒绝非法域名、毫秒级单位异常、时间越界、严重乱序或残缺载荷；区分 `platform_manual`（人工字幕）、`platform_auto`（平台 AI 字幕）与 `local_asr`（本地转写）。
- 绝不读取或导出 `Cookie` / `Authorization`，绝不向本地 Python 进程传递签名媒体 URL。
- 字幕命中且任务为 `media_mode="text_only"` 时通过 `SUBTITLE_READY` 直接建立文字索引，跳过视频下载与本地 ASR；完整视频模式命中字幕时同样跳过本地 ASR；无字幕或校验不通过时无缝回退原有音视频 + ASR 流程。

### 2.3 独立音轨、按需延迟获取视频与任务状态细化（`bridge/jobs.py`, `media.py`, `tools.py`, `policy.py`）

- `watch_video` 新增向后兼容可选参数 `media_mode`（`full` | `text_only` | `audio_only` | `video_only`）与 `quality`；不传时与旧版行为完全一致。
- 纯文字任务（`media_mode="text_only"`）优先走平台字幕，无字幕则仅下载 `audio.m4s` 并通过 `media.verify_audio()` 校验后转写，完成后清理临时音轨，不下载完整视频。
- 已有文字结果后用户明确请求查看画面时，复用 `watch_video(url, refresh_media=true)`：
  - B 站分轨源自动切换为 `video_only`（仅拉取 `video.m4s`，通过 `media.verify_video_only()` 校验重封装）。
  - 经 BV/CID 核验一致后直接复用既有转写结果，**不重复执行本地 ASR**，不持久化签名 URL。
- `get_job_status` 明确区分：
  - `transcript_available`、`video_available`、`has_cached_frames`、`stage`、`text_source_kind`。
  - `media_state`：`available` / `not_fetched`（首次按需未拉取视频） / `expired`（原片过期） / `refreshing` / `pending`。
  - `requires_media_reauthorization`：仅在 `media_state == "expired"` 时为 `true`，`not_fetched` 为 `false`。
  - `get_frames` 在未拉取视频时返回 `VIDEO_NOT_FETCHED`，与 `MEDIA_EXPIRED` 明确区分。
- 兼容旧版缓存：`Manager._restore()` 兼容不含 `media_state` 字段的旧版 `ready.json`。

### 2.4 嗅探唤醒与 HLS 有界并发（`extension/worker.mjs`, `sniffer.mjs`, `hls.mjs`）

- 嗅探：保留 `sniff()` 现有提前返回逻辑；`observe()` 返回是否有新增/更新候选，`webRequest` 与 `tabs.onUpdated(complete)` 立即唤醒等待中的 `sniff()`（带 25 ms 微合批），避免无谓的 350 ms 固定空等，且不降低候选归属校验。
- HLS：`extension/hls.mjs` 默认 4 路有界并发（`DEFAULT_CONCURRENCY = 4`），保留 `concurrency = 1` 串行退化路径；并行抓取、按原始序号严格顺序交付，保留 `CHUNK`/`ACK` 背压、`EXT-X-MAP` 初始化分片、预取数与总缓冲字节上限；遇 HTTP 429/503 主动降速至串行并进行有限退避重试（绝不无限重试）；取消、配额超限或错误时立即中止所有在途请求并释放缓冲。不增加直播、加密 HLS 或 DRM 支持。

---

## 3. 已验证与未验证项

### 已通过自动化验证
- **Node（33/33）**：`tests/extension.test.mjs` + `tests/sniffer.test.mjs` 覆盖多清晰度策略与安全不变式、字幕白名单/归属/规范化/回退、HLS 乱序返回顺序交付、`EXT-X-MAP`、串行退化、429 降速与有限重试、取消/断网/配额清理。
- **Python**：`tests/test_phase08_performance.py` 覆盖字幕命中跳过 ASR、错误 CID/分 P 字幕拒绝、无字幕回退独立音轨、按需延迟获取视频不重复转写、`VIDEO_NOT_FETCHED` vs `MEDIA_EXPIRED`、旧缓存兼容；全量离线回归通过。
- **PowerShell**：`Bridge.ps1` 语法与 `tests/test_bridge_ps1.py` 回归通过。

### 待真实站点复测项（遗留问题）
1. 真实公网 B 站页面（含人工字幕视频、仅 AI 字幕视频、无字幕视频、多分 P 视频）端到端验证，确认 `api.bilibili.com/x/player/wbi/v2` 与 `aisubtitle.hdslb.com` 在真实登录态下的响应字段及是否存在其他动态字幕 CDN 子域名。
2. 真实公网抖音与 HLS 演示页（`hlsjs.video-dev.org/demo/`）在刷新扩展后的端到端回归。
3. 待 08 合入主线后，在 09 阶段 `kinolens-dsh` worktree 同步兼容性复测。

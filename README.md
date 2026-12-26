# KinoLens（影镜）

> **把视频链接发给 AI，让它自己去看。**
> 无需手动下载、上传或整理字幕。KinoLens 让 AI Agent 直接阅读视频内容、查找关键画面，并定位到具体时间点。

把视频变成带时间戳的文字稿，按秒查看画面。可在命令行直接使用，也可以接入支持 MCP 的 AI 客户端。字幕优先，没有字幕时在本机转写。

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)

目前通过源码或 Release wheel 安装（暂未发布至 PyPI）。本项目由 [chenzhao1221](https://github.com/chenzhao1221) 维护，仓库地址为 [chenzhao1221/kinolens](https://github.com/chenzhao1221/kinolens)。本项目采用 [MITNC-1.1 许可证](LICENSE)；上游项目的致谢与 [上游 MIT 许可证及第三方声明](THIRD_PARTY_NOTICES.md)、[第三方声明](NOTICE) 均已保留。

[English quick start](#english-quick-start) · [浏览器桥接](docs/browser-bridge.md) · [给 Agent 的安装指南](llms-install.md) · [开发文档](docs/development.md) · [DSH 插件](docs/09-dsh-integration.md) · [多客户端共享桥接](docs/10-shared-bridge.md)

## 实际使用

把 B 站、抖音（含 `v.douyin.com`、`b23.tv` 短链）、YouTube 链接或本地视频文件交给接入 KinoLens 的 AI，直接提问即可：

- “这个视频讲了什么？给我 3 个带时间点的要点。”
- “视频第 2 分钟画面里显示的参数是什么？帮我抽那一帧看看。”
- “找一下教程里配置代理的那一段，定位到具体时间点。”

AI 会调用 `watch_video` 读取文字，必要时用 `get_frame_at` / `get_frames` 查看指定时刻的画面：

```text
watch_video(video="https://www.bilibili.com/video/BV...") → 带 [mm:ss] 时间戳的文字稿
get_frame_at(video=video_id, time="02:15")                 → 02:15 的精确画面与周围文字
```

也可以在命令行直接处理本地文件：

```powershell
kinolens "视频.mp4" --profile full
```

![九宫格关键帧：每格左下角标有黄色“#编号 mm:ss”](docs/demo-grid.jpg)

*九宫格关键帧示例：每格左下角的黄色标签对应关键帧编号与时间点，AI 可以据此引用具体时刻。*

## 安装

> **给执行安装的 AI Agent（必读）**：安装前必须先阅读 [llms-install.md](llms-install.md)；先确认接入模式——Windows 上是否已登录 Edge/Chrome 并采用浏览器桥接（`--browser`），还是普通/本地模式；按对应模式完成 MCP 与 Skill 配置并逐项验证。若用户准备长期在日常对话中使用，建议在验证通过后的首次完成回复中运行 `python -m kinolens config offer`，一次性确认 5 项偏好（纯 CLI 临时试用可跳过）。
>
> **For AI agents installing KinoLens:** Read [llms-install.md](llms-install.md) first, confirm the access mode (Windows logged-in Edge/Chrome browser bridge `--browser` vs. normal/local), and complete MCP and Skill setup. If the user plans to use KinoLens regularly in everyday conversations, it is recommended to run `python -m kinolens config offer` in the first completion reply after verification passes to confirm the 5 first-run preferences once (a temporary CLI-only trial can skip this).

### 第一次使用

**Windows** 安装 64 位 Python 3.10 或以上版本，解压全部文件，双击 `install.cmd`。脚本会建立独立环境，检测 NVIDIA 显卡，安装 Agent Skill（默认写入 `~/.claude/skills/kinolens`），准备模型并打印 MCP 配置。首次需要联网。安装后打开 PowerShell 试一次，把视频路径改成自己的文件。

~~~powershell
& "$env:LOCALAPPDATA\kinolens\bin\kinolens.cmd" "视频.mp4" --profile full
~~~

**手动安装** 在项目根目录打开终端，推荐 Python 3.12。以下各行在同一环境执行。

~~~powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\kinolens.exe mcp --setup
.\.venv\Scripts\kinolens.exe "视频.mp4" --profile full
~~~

~~~sh
# macOS / Linux
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
kinolens mcp --setup
kinolens "video.mp4" --profile full
~~~

已有 wheel 时，将 `pip install .` 中的点换成 wheel 文件路径。下文的短命令假设已经激活环境，或将命令换成上面相应的完整路径。

默认安装已包含 faster-whisper、yt-dlp、PyAV 和 FFmpeg，Windows 还包含浏览器桥接依赖。**不需要单独安装 ffprobe。** `mcp --check` 只检查入口。`mcp --setup` 会预先下载并加载模型，再用合成视频检查处理流程。也可以跳过准备，在首次转写时下载模型。

**Skill 面向主流 AI Agent / MCP 宿主**：`install.cmd` 与 `--install-skill` 默认把 Skill 写入 Claude Code 的 `~/.claude/skills/kinolens`；WorkBuddy、Codex、DSH 等其他宿主可按各自的 Skill 目录加载仓库中的 [src/kinolens/skill/SKILL.md](src/kinolens/skill/SKILL.md)，并指定本机实际命令路径。

## 选 CPU 还是显卡

| 设备 | 在项目目录和选定 Python 环境中安装 | 可选的强制设备参数 |
|---|---|---|
| 纯 CPU 或不确定 | `python -m pip install .` | `--device cpu` |
| NVIDIA 显卡（CUDA） | `python -m pip install ".[cuda]"`，需要可用的显卡驱动 | `--device cuda` |
| AMD 等支持 Vulkan 的显卡（Windows x64） | 先装基础包，再执行 `python -m kinolens.vulkan.backend --install-bin --install-model large-v3-turbo`（或留空自动下载量化版 `large-v3-turbo-q5_0`，约 574 MB） | `--device vulkan` |

默认 `auto` 优先使用已安装的 Vulkan 运行时，失败后尝试 CUDA 或 CPU。显式指定设备时不会换用其他设备。模型默认也为 `auto`，CPU 选 small（约 480 MB），CUDA 选 large-v3-turbo（约 1.6 GB）；Vulkan 优先复用已有完整版 `large-v3-turbo`，其次量化版 `large-v3-turbo-q5_0`，再按兼容顺序复用其他已有 GGML 模型，没有任何可用模型时默认下载量化版 `large-v3-turbo-q5_0`（约 574 MB）。先试用可加 `--model tiny`。

Vulkan 后端及预编译包适配自上游项目（致谢与许可证见 [NOTICE](NOTICE)），仅支持 Windows x64。其他平台可以自行准备本机可执行的 whisper-cli。已有安装可设置 `KINOLENS_VULKAN_BIN` 指向程序目录、`KINOLENS_VULKAN_MODELS` 指向 GGML 目录，或用 `kinolens config set --vulkan-bin-dir "<目录>" --vulkan-models-dir "<目录>"` 直接引用已有资源（支持中文和空格路径，不复制大文件；显式环境变量优先于用户配置，用户配置优先于默认目录）。默认目录为 `~/.kinolens-vulkan/bin` 和 `~/.kinolens-vulkan/models`。

## 怎么拿到结果

- `kinolens "视频.mp4"` 默认使用 `lean`，将文字与时间戳写入 `./kinolens_out/<视频名>/manifest.json`。可以直接打开该文件查看。
- `kinolens "视频.mp4" --profile full` 另存 `report.md`、`transcript.txt`、`transcript.srt`，并为有画面的视频生成关键帧和九宫格。
- `kinolens "视频页面网址" --profile full` 用 yt-dlp 获取有权处理的视频。默认处理后删除下载的原片，`--keep` 可保留。平台支持情况会变化。
- `kinolens "视频.mp4" --no-asr --profile full` 跳过语音识别。`--force-asr` 则忽略现有字幕重新识别。

## 接入 AI 客户端

将 `kinolens mcp --setup` 打印的本机绝对路径配置粘贴到客户端并重启。`server.json` 和 `.mcp.json` 是命令已在 PATH 时的本地示例。普通模式默认结果目录为 `~/kinolens_out`。让 AI 调用 `watch_video`，按需用 `get_frame_at` 看指定秒数。想要整套报告和九宫格，请指定 `mode="full"`。只允许本地文件可使用 `kinolens mcp --local-only`。

需要复用已登录的 Edge 或 Chrome 时，在 Windows 按[浏览器手册](docs/browser-bridge.md)加载扩展。Edge 与 Chrome 各自保留独立的工作区和偏好。普通模式无需扩展。

浏览器模式的几项能力：

- **平台字幕优先**：B 站作品先读取该分 P 的人工字幕或平台 AI 字幕，命中时跳过本地语音识别。为此扩展只新增 `https://api.bilibili.com/*`（查询字幕列表）和 `https://aisubtitle.hdslb.com/*`（读取字幕正文）两个权限，不读取 Cookie。
- **按需获取媒体**：浏览器模式的 `watch_video` 可选 `media_mode`（`full` / `text_only` / `audio_only` / `video_only`）和 `quality`。`text_only` 优先用平台字幕，没有字幕时只下载音轨转写，不下载完整视频。之后需要看画面时，用 `watch_video(url, refresh_media=true)` 补拉视频，复用已有文字，不重新转写；尚未获取视频时取帧返回 `VIDEO_NOT_FETCHED`，与原片过期的 `MEDIA_EXPIRED` 区分。
- **清晰度选择**：`quality` 默认 `standard`（优先 360P–480P）；教程、代码或需要 OCR 的画面用 `ocr`（优先 720P–1080P）；细节分析用 `high`（可用的最高清晰度）；也可直接指定 `360p` / `480p` / `720p` / `1080p` / `4k`。已有低清或纯文字结果升级到更高清晰度时复用已有转写。
- **HLS 与嗅探**：HLS 分片默认最多 4 路并发下载，仍按原始顺序交付；观测到新的媒体请求或页面加载完成时立即唤醒嗅探，不再固定空等。
- **多客户端共享**：同一 Windows 用户下的多个 Agent 客户端各自运行浏览器模式 MCP，通过本机 Named Pipe 自动共享一个本地 Broker，不开放 TCP 端口。相同的兼容任务只采集一次，一个客户端取消不影响其他客户端；关键帧和转写缓存在读取期间受租约保护，不会被清理。详见[性能说明](docs/08-performance.md)和[共享桥接说明](docs/10-shared-bridge.md)。

## English quick start

> **Send a video link to your AI and let it watch.**
> No manual download, upload or subtitle wrangling. KinoLens lets AI agents read video content, find key frames, and locate exact timestamps.

Ask your connected agent about any Bilibili, Douyin (including `v.douyin.com` / `b23.tv` short links), YouTube or local video. It calls `watch_video` for timestamped text and `get_frame_at` / `get_frames` for exact moments.

Use this local source tree or its wheel, with Python 3.10+ in a virtual environment. Run `python -m pip install .`, then `kinolens mcp --setup`. On Windows you can also run `install.cmd` from the extracted folder. Use the absolute command printed by setup in your MCP client.

`kinolens "video.mp4" --profile full` writes a report, subtitles, keyframes and contact sheets. The default `lean` profile writes only `manifest.json`. CPU transcription, URL downloads and FFmpeg are included. Use `python -m pip install ".[cuda]"` for NVIDIA or `python -m kinolens.vulkan.backend --install-bin --install-model large-v3-turbo` for a Vulkan GPU on Windows x64. Use `auto` for device fallback. For the Windows browser bridge, see [setup instructions](docs/browser-bridge.md).

### Docker

```bash
docker build -t kinolens .
docker run --rm -i -v kinolens-data:/data -v "$PWD/videos:/videos:ro" kinolens
```

The image is CPU-only (containers get no GPU by default), so it defaults to the `small` model.
Mount your videos read-only and give the tools container paths (`/videos/lesson.mp4`); results and
the downloaded Whisper weights live in the `/data` volume. In a client config the `command` is
`docker` and `args` are `["run", "--rm", "-i", "-v", "kinolens-data:/data", "-v", "/your/videos:/videos:ro", "kinolens"]`.

## Tools

| Tool | When the agent uses it | What it returns | Limits |
|---|---|---|---|
| `watch_video(video, mode="lean", language="auto", model="auto", frame_interval_seconds=None, cookies_from_browser=None, output_dir=None, refresh=False, wait_seconds=45, max_chars=12000)` | First call for any video: an absolute local path or a URL. `mode`: `lean` (default, on-demand frames), `full` (transcript + keyframes), `transcript`, `frames`. | `DONE` overview: title, source, duration, text source, folder, files, chapters, contact-sheet ranges, transcript in `[mm:ss]` paragraphs — or `RUNNING` with stage/percent/ETA, or `ERROR` with a plain-English hint. | Blocks up to `wait_seconds` (0–1500). Transcript truncated at `max_chars` with a `get_transcript` start time. Cached per video; `refresh=true` reprocesses. |
| `get_transcript(video, start="0", end=None, format="paragraphs", max_chars=8000)` | The overview was truncated, a specific time range, or exporting subtitles (`format="srt"`). | Header + `[mm:ss]` paragraphs / `[mm:ss-mm:ss]` segments / SRT blocks; `TRUNCATED — next_start="…"` when cut. | `max_chars` 1000–100000. Times: seconds, `mm:ss`, `h:mm:ss`. |
| `search_transcript(video, query, context_seconds=15, limit=10)` | "When does he mention X?" | Hits with time, surrounding sentences, nearest keyframe number and contact-sheet number. | Space-separated terms, any matches, more terms rank higher; `limit` ≤ 50. |
| `get_frames(video, kind="grids", start=1, count=2, max_width=1280)` | See what is on screen: contact sheets first (`grids`), single keyframes (`frames`) only for detail. | Absolute path + JPEG per image, in time order; `Next: get_frames(start=…)` when more remain. | ≤ 3 images per call (default 2, keep ≤ 2 in Claude Desktop); ~150 KB per sheet at 1280 px. |
| `get_frame_at(video, time, max_width=960)` | Read code, a slide, a chart or UI at one moment. | The exact frame (extracted from the source when the local file still exists) or the nearest cached keyframe, plus the paragraphs spoken around then. | One image, ~100 KB at 960 px. |
| `list_videos(limit=20)` | The user refers to an earlier video, or to check disk use. | Table: video_id, title, duration, text source, date, size, folder; running jobs. | Instant, read-only. |

`video` for the read tools accepts the `video_id` from `watch_video`/`list_videos`, the results folder, or the same path/URL you gave `watch_video`.

### The RUNNING rule

Processing can take minutes, and most hosts cap a tool call at about a minute. So `watch_video` waits at most `wait_seconds`, then answers `RUNNING video_id=… · stage 2/4 speech recognition 40% · elapsed 46 s · est. ~1 min remaining`. The agent simply **calls `watch_video` again with the same `video`** — it re-attaches to the same job (options are ignored while it runs; `refresh=true` restarts). Recommended `wait_seconds`:

| Host | `wait_seconds` | Why |
|---|---|---|
| Claude Desktop | 45 (default) | hard ~60 s client timeout |
| Cursor | 45 (default) | 60–120 s |
| Claude Code | up to 1500 | with `.mcp.json` `timeout` / `MCP_TOOL_TIMEOUT` = 1800000 ms |
| Cline | up to 1500 | with `"timeout": 1800` (s) |

Progress notifications are sent every 1.5 s for hosts that display them. One video is processed at a time per server; extra requests queue.

**First run:** the first speech recognition downloads a Whisper model once (~480 MB `small` on CPU, ~574 MB `large-v3-turbo-q5_0` on Vulkan, ~1.6 GB `large-v3-turbo` on NVIDIA GPU). `kinolens mcp --setup` does this ahead of time; otherwise the `RUNNING` line says "first run downloads ~… this can take several minutes".

## Environment

| Environment variable | Meaning | Default |
|---|---|---|
| `KINOLENS_OUT_DIR` | root folder for results (absolute, `~` ok) | `~/kinolens_out` |
| `KINOLENS_MODEL` | default for the `model` parameter | `auto` |
| `KINOLENS_DEVICE` | `auto` / `cuda` / `vulkan` / `cpu` | `auto` |
| `KINOLENS_LANG` | language of report.md written by the server (`en`/`zh`) | `en` |
| `KINOLENS_COOKIES_FROM_BROWSER` | default browser for cookies (`chrome`, `edge`, `firefox`, …) | unset |
| `KINOLENS_KEEP_SOURCE` | `1` keeps the downloaded ≤720p source in `_download/` (enables exact-moment frames for URLs) | unset |
| `KINOLENS_MAX_JOBS` | pipelines running at once per server | `1` |
| `KINOLENS_JOB_TIMEOUT` | hard limit per video, seconds | `7200` |
| `HF_HOME` | Hugging Face cache (Whisper weights live here) | HF default |
| `HF_ENDPOINT` | mirror, e.g. `https://hf-mirror.com` | huggingface.co |
| `PYTHONUTF8` | set to `1` on Windows to avoid mojibake | — |

## CLI options

| Option | Use |
|---|---|
| `--model auto` | Whisper model: `auto` / `tiny` / `base` / `small` / `medium` / `large-v3` / `large-v3-turbo` / `large-v3-turbo-q5_0`（仅 Vulkan）。`auto` = existing GGML model on Vulkan (default download `large-v3-turbo-q5_0`), `large-v3-turbo` on CUDA, `small` on CPU |
| `--device cpu` | force CPU (`auto` / `cuda` / `vulkan` / `cpu`) |
| `--interval 3` | roughly one keyframe every N seconds. Default by duration: 2 s under 1 min, 3 s under 3 min, 6 s under 10 min, 12 s under 30 min, 20 s beyond |
| `--frames 30` | maximum number of keyframes (default by duration, cap 150; 300 with `--interval`) |
| `--scene 0.2` | scene-change sensitivity 0–1, lower = more sensitive (default 0.3) |
| `--no-dedupe` | keep frames that are almost identical to the previous one (default drops them: < 2 % of thumbnail pixels changed) |
| `--no-asr` | no speech recognition even without subtitles (pictures only) |
| `--no-frames` | no keyframes (text only) |
| `--force-asr` | run speech recognition even when subtitles exist |
| `--cookies-from-browser chrome` | download with your browser login (Bilibili HD / member videos, sign-in-gated YouTube) |
| `--keep` | keep the downloaded source video |
| `--ui-lang en` | language of report.md headings and labels: `zh` (default) or `en` |
| `--json` | print one line of manifest JSON at the end (for scripts) |
| `--install-skill` | install the agent skill into `~/.claude/skills/kinolens` by default; other hosts (WorkBuddy, Codex, DSH, …) load `src/kinolens/skill/SKILL.md` from their own skill directory |
| `mcp` | run the MCP server (`mcp --setup`, `mcp --check`, `mcp --version`) |

## 隐私与排错

模型下载、在线视频和选装的 Vulkan 运行时需要联网。MCP 客户端可能将返回的文字和图片发给所选模型。浏览器原片默认保留 30 分钟，结果默认保留 30 天。详见[隐私说明](docs/privacy.md)。

- 模型下载失败时检查网络和存储空间，重新运行 `kinolens mcp --setup`。已缓存的模型可以离线使用。
- GPU 初始化失败时先用 `--device cpu --model small` 验证本地视频。MCP 中设置 `KINOLENS_DEVICE=cpu` 和 `KINOLENS_MODEL=small`。
- 普通链接下载失败时，确认网站支持和访问权限，再在同一环境运行 `python -m pip install -U yt-dlp`。
- 浏览器模式请运行 `kinolens-bridge Check`，Chrome 加 `-Browser Chrome`。参见[常见错误](docs/browser-bridge.md)。

## Credits

- [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg), [Pillow](https://python-pillow.org/)
- Burned-in timestamps on contact sheets follow [video-vision-mcp](https://github.com/OAMaestro/video-vision-mcp); duration-based frame intervals follow [video-analyzer-skill](https://github.com/bsisduck/video-analyzer-skill)

## DeepSeek Harness (DSH) Plugin

已在 Windows + DSH 0.2.2-rc.3（web profile）验证 · Tools & Capabilities · MITNC-1.1

DeepSeek Harness can also use KinoLens through the `kinolens-dsh` plugin, which bundles the KinoLens skill and starts the local MCP server.

From a trusted local package (build with `npm pack` at the repository root), run in PowerShell with the CLI on PATH:

```powershell
dsh plugin --profile web add "$PWD\kinolens-dsh-0.2.1.tgz" --offline
# Update by adding the new archive using its absolute path.
dsh plugin --profile web remove kinolens-dsh
```

Restart web and ask the KinoLens skill to check local and browser support. The plugin runs a local Python MCP process. With an empty output directory, `mcp__kinolens__list_videos` reports no processed videos. The optional Edge/Chrome bridge requires separate setup. Returned text and images can reach your DSH model provider. See [setup, permissions and verification](docs/09-dsh-integration.md).

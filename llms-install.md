# KinoLens（影镜）安装指南（给执行安装的 Agent）

使用本仓库的代码和同一个 Python 环境。不要假定发行版、`uvx kinolens` 或已有同名服务器包含本分支的浏览器桥接和偏好入口。先确定要接入的模式。已有环境先查看，保留用户自定义配置，不盲目重新安装。只处理用户有权使用的内容。

## 1. 环境与 Skill

下例在 Windows PowerShell 项目根目录运行。已有安装可直接使用对应的 Python。首次安装准备 Python 3.10+ 和虚拟环境。其他系统可以使用普通模式的等价 Python 命令。

~~~powershell
python -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install .
& $py -m pip check
& $py -m kinolens config show
~~~

默认安装包含 CPU 转写、URL 下载、FFmpeg、PyAV 和 Windows 桥接。NVIDIA 可安装 `".[cuda]"`，Windows x64 的 Vulkan 可按 [README](README.md) 单独准备。默认设备与模型均为 `auto`。保留已有模型和设备设置。

**优先复用已有 Vulkan 资源。** 需要 Vulkan 时先做只读检测：查看本机是否已有 `whisper-cli.exe` 和 `ggml-*.bin`（默认 `~/.kinolens-vulkan/bin`、`~/.kinolens-vulkan/models`，以及已有环境变量 `KINOLENS_VULKAN_HOME` / `KINOLENS_VULKAN_BIN` / `KINOLENS_VULKAN_MODELS` 和兼容别名 `YUYING_VK_*`、`WHISPER_VK_MODELS`）。已有资源直接引用原路径，不要复制到 C 盘、不要移动/删除/覆盖：

~~~powershell
& $py -m kinolens.vulkan.backend   # 只读显示 whisper-cli、models、auto model
& $py -m kinolens config set --vulkan-bin-dir "D:\已有 工具\whisper-vulkan\bin" --vulkan-models-dir "D:\已有 模型\ggml"
~~~

路径支持 Windows 绝对路径、中文和空格（含空格时加引号）。优先级为显式环境变量（含旧别名）> 用户配置 > 默认目录。修改配置不需要重新安装项目。Vulkan `auto` 优先复用已有完整版 `large-v3-turbo`，其次量化版 `large-v3-turbo-q5_0`，再按兼容顺序复用其他已有模型（如 `small`）；都没有时默认下载量化版 `large-v3-turbo-q5_0`（约 574 MB，来自 HuggingFace `ggerganov/whisper.cpp`，下载保留断点续传并按官方 SHA-256 与大小校验）。显式指定模型时尊重用户选择。CPU/CUDA 的 faster-whisper 模型选择不变。

- Claude Code 可用 `& $py -m kinolens --install-skill` 安装到当前用户的 `~/.claude/skills/kinolens/SKILL.md`。其他宿主按其支持的技能目录加载 [仓库 Skill](src/kinolens/skill/SKILL.md)，指定实际命令路径。确认安装的是本次更新的 Skill。
- 只接入 MCP 并不会加载 Skill。若宿主无法执行本机命令，明确说明偏好管理尚不可用，不假称已写入配置。Agent 可直接用 `& $py -m kinolens config ...` 执行下文命令。

## 2. 按模式配置 stdio 与检测

客户端配置的 command 填上一步 Python 的实际绝对路径。两套服务可使用不同名称，例如 kinolens-browser 与 kinolens-local。不要将两组参数混用，不要给原片导出设置自动批准。

| 模式 | args | 验证 |
|---|---|---|
| 浏览器桥接 | `["-m","kinolens.mcp_server","--browser"]` | 先完成下方浏览器自检，再连客户端。默认 5 个工具，显式开启导出且重启后 6 个 |
| 本地受限 | `["-m","kinolens.mcp_server","--local-only"]` | 6 个普通工具，仅本地文件，可再通过 KINOLENS_MANAGED_DIR 限定目录 |
| 普通 | `["-m","kinolens.mcp_server"]` | 6 个普通工具，另可按已安装依赖处理支持的 URL |

**Windows 浏览器模式**按[部署手册](docs/browser-bridge.md)执行 `.\.venv\Scripts\kinolens-bridge.exe Prepare`，手动加载扩展，再执行同一命令的 `Install`、`Check`。Chrome 三步均加 `-Browser Chrome`，配置命令和 MCP 进程都设置 `KINOLENS_BRIDGE_BROWSER=Chrome`。确认握手、下载目录与 `All checks passed.`。旧扩展首次迁移到固定 ID 时重新加载并注册。两个浏览器分别保留自己的偏好。不把登录票据或媒体地址传给模型。`Check` 为只读检测：若同一用户已有 KinoLens MCP 实例且其状态通道确认桥接在线，会直接通过并说明已有实例；已有实例但无法确认连接时报告 `BRIDGE_BUSY`，权限问题报告 `BRIDGE_PERMISSION`，其他管道异常报告 `BRIDGE_PIPE_ERROR`。不要强制结束用户已有 MCP 进程。

- **升级已有扩展**：本版扩展新增 `https://api.bilibili.com/*` 与 `https://aisubtitle.hdslb.com/*` 两个权限（仅用于在本机读取 B 站作品的字幕列表和字幕正文），以及 `https://b23.tv/*` 权限（用于打开 B 站短链并跳转到落地页后嗅探）。更新后执行 `Prepare`，请用户在扩展页刷新 KinoLens 扩展并确认新增权限，不要代替用户点击确认。
- **多客户端共享 Broker**：同一 Windows 用户下的多个 Agent 客户端（WorkBuddy、Codex、Claude Code、DSH 等）各自按原有 stdio 配置启动浏览器模式 MCP，会自动通过本机 Named Pipe 共享一个本地 Broker，无需修改客户端命令、手动启停服务或开放端口。`Check` 会分别报告 Broker、协议、Native Host、扩展在线和客户端数；若旧版独占式 MCP 仍占用主管道，会报告 `BRIDGE_LEGACY_CONFLICT`，提示用户正常重启该旧客户端，不强杀进程。详见 [共享桥接说明](docs/10-shared-bridge.md)。
- **DeepSeek Harness（DSH）**：用户使用 DSH 时，可改为安装 `kinolens-dsh` 插件（在仓库根目录 `npm.cmd pack --ignore-scripts` 生成 tgz，再执行 `dsh plugin --profile web add "<tgz 绝对路径>" --offline`）。插件自带 Skill 并启动本机 MCP，核心仍是上面安装的同一 Python 环境；已在 Windows + DSH 0.2.2-rc.3（web profile）验证。安装、检查与卸载见 [DSH 接入说明](docs/09-dsh-integration.md)。

**普通或本地受限模式**可运行 `& $py -m kinolens mcp --check` 检查入口，检查实际工具列表和 `list_videos`。需要准备语音模型时用 `& $py -m kinolens mcp --setup`，核对模型与冒烟结果，区分失败和跳过。入口检查不代表转写已验证。若要端到端验证，用已获准的本地样片。不要为检测视频能力把整片发到云端。

## 3. 第一条安装完成回复

若用户准备长期在日常对话中使用，建议在通过所选环境的检测后的首次完成回复中运行 `& $py -m kinolens config offer`，一次性确认 5 项偏好（纯 CLI 临时试用可跳过）；按 [Skill 的首次回复流程](src/kinolens/skill/SKILL.md) 展示。仅在 `ask_user=true` 时，**在同一条完成回复中**展示首次偏好设置并邀请一次作答。`offer` 返回结构化 `questions`（选项、说明、默认值、自定义输入类型、`cli_flag`）与 `display`；宿主支持原生交互式提问卡片时优先用原生组件渲染，不支持时回退到一条集中式纯文本选项（带齐全部选项和默认值，见下方模板）。替换为输出中的实际值，保留升级前已有选择。不成功时先说明哪项检测未通过，不标记为已提示。

> KinoLens（影镜）已安装，［已验证的检测结果］。理解方式默认 auto 智能选择，也可选 local 本地转写加按需抽帧，或 native 优先宿主原生理解。浏览器工作区为［workspace 绝对路径］，可换本地目录。原片 30 分钟、结果 30 天、容量 20 GiB。原片导出默认关闭，开启后仍需明确要求。云端理解默认首次发送完整视频前询问，可选始终允许、每次询问、始终禁止，传输整片可能消耗额度。回复“全部默认”或一句话说想改的几项就行。

- 资源目录（`vulkan_bin_dir`、`vulkan_models_dir`）仅在未自动发现现有资源时出现在 `questions` 中；`resource_detection.auto_detected=true` 时只在回复中展示已发现的现有路径，不额外提问。已发现的路径直接引用，不复制。
- “全部默认”运行 `& $py -m kinolens config setup`。一句自然语言修改多项时，一次翻译成多个 `setup`/`set` 参数，例如“以后优先本地，结果留十天，别把整片发到云端”对应 `& $py -m kinolens config set --understanding local --ttl 864000 --cloud-video-policy never`。未明确授权的敏感权限（尤其原片导出）不得自动开启。不要反复询问已提示或已完成的配置；用户取消或中断配置后不要确认 `setup`，之后需要时可运行 `& $py -m kinolens config offer --reopen` 主动重新进入，或直接 `config set`/`setup`。
- 日常使用 show、set、reset。读取输出说明最终设置和是否需重启。用户暂不选择时照常可用，不重复提示。运行 `& $py -m kinolens config --help` 查看配置命令与示例。

## 4. 调用核对

以当前服务器的 schema 为准，工具数量相同也可能属于不同模式。

- 浏览器 `watch_video(url,refresh_media=false,media_mode=null,quality=null)` 返回 job_id 和 state。纯文字或总结任务可传 `media_mode="text_only"`：优先使用平台字幕，没有字幕时只下载音轨转写。`quality` 可选 `standard`（默认）、`ocr`、`high` 或具体清晰度。已有纯文字或低清结果后需要画面或更高清晰度时，用 `watch_video(url,refresh_media=true)` 按需补拉，复用已有文字，不重复转写。用 `get_job_status(job_id)` 轮询 QUEUED、OPENING_TAB、SNIFFING、DOWNLOADING、VERIFYING、INDEXING，直到 READY、FAILED 或 CANCELED。取消用 `cancel_job(job_id)`。READY 时 `get_transcript(job_id,start_sec,end_sec)` 返回 segments 和 next_cursor，`get_frames(job_id,timestamps=[1])` 返回时间 JSON 与 JPEG。原片到期可继续读取分析，缺帧会报 MEDIA_EXPIRED；此前只获取了字幕或音轨、尚未获取视频时，取帧报 VIDEO_NOT_FETCHED，两者含义不同。MEDIA_EXPIRED 无授权不要重新获取。
- 普通模式 `watch_video(video,mode="lean")` 返回 RUNNING、DONE 或 ERROR 文本。RUNNING 用相同 video 继续等。DONE 后用 video_id 调 `get_transcript(video,start,end)`、`search_transcript(video,query)`、`get_frame_at(video,time)`。已有预生成画面时用 `get_frames(video,kind="grids")`，另有 `list_videos()`。没有浏览器任务状态工具。
- `export_media(job_id,directory,confirm=true)` 仅属于显式开启导出的浏览器模式。用户须有处理和保存该媒体的权利，并明确指定本次导出。仅复制有效原片到工作区外本地目录（目标目录需已存在，不存在时可先由用户自行创建），不覆盖已有文件，文件由用户自行管理。不得批量自动保存或借导出上传。云端授权独立，完整视频输入能力需要另行核实。

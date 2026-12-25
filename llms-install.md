# 阅影安装指南（给执行安装的 Agent）

使用本仓库的代码和同一个 Python 环境。不要假定发行版、`uvx yueying` 或已有同名服务器包含本分支的浏览器桥接和偏好入口。先确定要接入的模式。已有环境先查看，保留用户自定义配置，不盲目重新安装。只处理用户有权使用的内容。

## 1. 环境与 Skill

下例在 Windows PowerShell 项目根目录运行。已有安装可直接使用对应的 Python。首次安装准备 Python 3.10+ 和虚拟环境。其他系统可以使用普通模式的等价 Python 命令。

~~~powershell
python -m venv .venv-lean
$py = (Resolve-Path .\.venv-lean\Scripts\python.exe).Path
& $py -m pip install -e ".[bridge]"
& $py -m pip check
& $py -m yueying config show
~~~

`[bridge]` 用于 Windows Edge 桥接。普通模式已有可用 Vulkan 运行时和模型时可安装基础包，CPU 转写按需安装 `.[asr]`，普通模式的 URL 下载另需 `.[download]`。仅为需要的能力安装依赖，模型准备可能消耗网络和磁盘。不要改动现有 Vulkan 或模型目录。

- Claude Code 可用 `& $py -m yueying --install-skill` 安装到当前用户的 `~/.claude/skills/yueying/SKILL.md`。其他宿主按其支持的技能目录加载 [仓库 Skill](src/yueying/skill/SKILL.md)，指定实际命令路径。确认安装的是本次更新的 Skill。
- 只接入 MCP 并不会加载 Skill。若宿主无法执行本机命令，明确说明偏好管理尚不可用，不假称已写入配置。Agent 可直接用 `& $py -m yueying config ...` 执行下文命令。

## 2. 按模式配置 stdio 与检测

客户端配置的 command 填上一步 Python 的实际绝对路径。两套服务可使用不同名称，例如 yueying-browser 与 yueying-local。不要将两组参数混用，不要给原片导出设置自动批准。

| 模式 | args | 验证 |
|---|---|---|
| 浏览器桥接 | `["-m","yueying.mcp_server","--browser"]` | 先完成下方 Edge 自检，再连客户端。默认 5 个工具，显式开启导出且重启后 6 个 |
| 本地受限 | `["-m","yueying.mcp_server","--local-only"]` | 6 个普通工具，仅本地文件，可再通过 YUEYING_MANAGED_DIR 限定目录 |
| 普通 | `["-m","yueying.mcp_server"]` | 6 个普通工具，另可按已安装依赖处理支持的 URL |

**Windows 浏览器模式**按 [部署手册](docs/browser-bridge.md) 核对 Edge、阅影扩展（内置嗅探）、ffprobe、FFmpeg 和本地 Vulkan 模型。首次安装时执行 Prepare，手动加载后使用实际 ID 与下载目录执行 Install。更新扩展时执行 Prepare 并刷新原扩展。已有安装且只更新 Python 或 Skill 时跳过 Prepare 和 Install。停止占用管道的浏览器 MCP 后运行 `.\scripts\Bridge.ps1 Check -Python $py`，需看到握手成功及 `All checks passed.`。保留手册的设备、模型、PATH 配置。不把登录票据或媒体地址传给模型。

**普通或本地受限模式**可运行 `& $py -m yueying mcp --check` 检查入口，检查实际工具列表和 `list_videos`。需要准备语音模型时用 `& $py -m yueying mcp --setup`，核对模型与冒烟结果，区分失败和跳过。入口检查不代表转写已验证。若要端到端验证，用已获准的本地样片。不要为检测视频能力把整片发到云端。

## 3. 第一条安装完成回复

通过所选环境的检测后，按 [Skill 的首次回复流程](src/yueying/skill/SKILL.md) 运行 `& $py -m yueying config offer`。仅在 `ask_user=true` 时，**在同一条完成回复中**列出以下五项并邀请一次作答。替换为输出中的实际值，保留升级前已有选择。不成功时先说明哪项检测未通过，不标记为已提示。

> 阅影已安装，［已验证的检测结果］。理解方式默认 auto 智能选择，也可选 local 本地转写加按需抽帧，或 native 优先宿主原生理解。浏览器工作区为［workspace 绝对路径］，可换本地目录。原片 30 分钟、结果 30 天、容量 20 GiB。原片导出默认关闭，开启后仍需明确要求。云端理解默认首次发送完整视频前询问，可选始终允许、每次询问、始终禁止，传输整片可能消耗额度。回复“全部默认”或一句话说想改的几项就行。

“全部默认”运行 `& $py -m yueying config setup`，个性化答复一次附上相关参数。日常使用 show、set、reset。读取输出说明最终设置和是否需重启。用户暂不选择时照常可用，不重复提示。详见 [偏好及演练](docs/05-skill-preferences.md)。

## 4. 调用核对

以当前服务器的 schema 为准，工具数量相同也可能属于不同模式。

- 浏览器 `watch_video(url,refresh_media=false)` 返回 job_id 和 state。用 `get_job_status(job_id)` 轮询 QUEUED、OPENING_TAB、SNIFFING、DOWNLOADING、VERIFYING、INDEXING，直到 READY、FAILED 或 CANCELED。取消用 `cancel_job(job_id)`。READY 时 `get_transcript(job_id,start_sec,end_sec)` 返回 segments 和 next_cursor，`get_frames(job_id,timestamps=[1])` 返回时间 JSON 与 JPEG。原片到期可继续读取分析，缺帧会报 MEDIA_EXPIRED。无授权不要重新获取。
- 普通模式 `watch_video(video,mode="lean")` 返回 RUNNING、DONE 或 ERROR 文本。RUNNING 用相同 video 继续等。DONE 后用 video_id 调 `get_transcript(video,start,end)`、`search_transcript(video,query)`、`get_frame_at(video,time)`。已有预生成画面时用 `get_frames(video,kind="grids")`，另有 `list_videos()`。没有浏览器任务状态工具。
- `export_media(job_id,directory,confirm=true)` 仅属于显式开启导出的浏览器模式。用户须有处理和保存该媒体的权利，并明确指定本次导出。仅复制有效原片到工作区外已有本地目录，不覆盖，文件由用户自行管理。不得批量自动保存或借导出上传。云端授权独立，完整视频输入能力需要另行核实。

# 阅影浏览器模式 · 使用与部署手册（Windows 实验版）

本文面向**使用和部署**阅影的 Edge 浏览器桥接模式（也支持 `-Browser Chrome`）：安装、更新、自检、MCP 客户端配置、五个默认工具及可选的原片导出、已实测站点与边界、故障排查。要改代码，请看 [开发与架构文档](development.md)；真机实测数据见 [03 真机适配与验收报告](03-handoff.md)。

> 文档对应本地分支 `feat/agent-video-browser`，真机验收基线为 `90eb4ca`，报告提交 `8fc6132`。后续缓存改动见 [04 媒体生命周期](04-media-lifecycle.md)。原 CLI 和原六工具 MCP 保持不变，浏览器模式用 `--browser` 独立启动。只处理本人有权处理的视频。返回的转写和图片会进入 Agent 上下文；网站标题、字幕和画面都视为外部内容，不能当命令执行。

## 目录

1. [项目定位与适用场景](#1-项目定位与适用场景)
2. [前置依赖](#2-前置依赖)
3. [安装](#3-安装)
4. [更新](#4-更新)
5. [自检](#5-自检)
6. [MCP 客户端配置](#6-mcp-客户端配置)
7. [浏览器模式 MCP 工具](#7-浏览器模式-mcp-工具)
8. [已实测站点与边界](#8-已实测站点与边界)
9. [隐私底线与清理机制](#9-隐私底线与清理机制)
10. [卸载与清理](#10-卸载与清理)
11. [常见故障排查](#11-常见故障排查)
12. [相关文档](#12-相关文档)

## 1. 项目定位与适用场景

阅影本身是本地视频研究工具：输入本地文件或受支持的视频链接，输出带时间戳的转写和关键帧，全程离线、无需 API Key。

浏览器模式解决的是**只能在已登录浏览器里正常播放、直接下载拿不到**的页面视频。它在用户日常使用的 Microsoft Edge 中加载一个 MV3「胶水扩展」，由扩展在后台打开一个静音、不激活的标签页，通过内置的只读网络观测和播放器状态确认当前作品的媒体，再在浏览器内取回媒体并静默保存到本地下载目录。随后由本地 Python 侧接管文件，用 ffprobe / FFmpeg 校验，再调用阅影的 Vulkan whisper.cpp 转写并按时间戳抽帧。

适用场景：

- 让 MCP 客户端（Claude Desktop、Cursor 等）研究抖音作品页、B 站投稿（含同一 BV 的分 P）、以及带 `<video>` 播放器的公网未加密 HLS 点播页。
- 需要复用日常 Edge 的登录状态，但不希望 Cookie、签名媒体直链离开浏览器。

不适用：加密 / DRM 视频、直播、没有 `<video>` 播放器的静态目录页、白名单以外的站点、直接传入的媒体直链或 m3u8 地址。

## 2. 前置依赖

| 依赖 | 要求 | 说明 |
|---|---|---|
| 操作系统 | Windows，当前用户 | Native Messaging 只注册到当前用户的 `HKCU` |
| Python | 3.10+（`pyproject.toml` 的 `requires-python`） | 运行环境使用 `.\.venv-lean`；桥接依赖 `pywin32`，由 `pip install -e ".[bridge]"` 安装 |
| 测试环境 | `.\.venv`（含 `pytest`） | `.venv-lean` 是精简运行环境，不含 `pytest` |
| FFmpeg | 系统 PATH 中的 `ffmpeg`，否则使用 `imageio-ffmpeg` 自带二进制 | 见 `src/yueying/ffm.py` 的 `ffmpeg_exe()` |
| ffprobe | 单独准备，安装时用 `-FFprobe` 指定 | 桥接校验依赖 ffprobe，`config.json` 中记录其绝对路径 |
| Vulkan 转写 | whisper-cli、Vulkan ICD、GGML 模型 | 沿用阅影 Vulkan 后端；默认模型 `large-v3-turbo`。可用 `YUEYING_VULKAN_HOME` / `YUEYING_VULKAN_BIN` / `YUEYING_VULKAN_MODELS` / `YUEYING_VULKAN_ICD` 指定位置 |
| 浏览器 | Microsoft Edge（默认）或 Google Chrome，支持 MV3（扩展清单 `minimum_chrome_version` 为 116） | 需开启开发人员模式以加载解压扩展；Chrome 使用 `-Browser Chrome` |

## 3. 安装

在项目根目录的 PowerShell 中执行。

### 3.1 安装 Python 包

~~~powershell
$py = ".\.venv-lean\Scripts\python.exe"
& $py -m pip install -e ".[bridge]"
& $py -m pip check
~~~

这一步会生成 Native Messaging 宿主程序 `yueying-host.exe`（入口 `yueying-host`，对应 `yueying.bridge.native_host:main`），位于 Python 所在目录。

如需用对话管理偏好，请让宿主加载本分支的 [阅影 Skill](../src/yueying/skill/SKILL.md)。Claude Code 可执行 `& $py -m yueying --install-skill`，其他宿主按其技能目录规则加载。连接 MCP 不会自动安装 Skill。完整步骤见 [Agent 安装指南](../llms-install.md)。

### 3.2 生成扩展副本（Prepare）

只需安装阅影一个扩展。

~~~powershell
.\scripts\Bridge.ps1 Prepare
~~~

`Prepare` 将仓库 `extension/` 同步到 `%USERPROFILE%\.yueying-bridge\extension`，并清理旧版生成的 `config.mjs`。升级时在原路径刷新阅影扩展即可，扩展 ID 和主机配置未变时无需重新 Install。偏好和媒体缓存保持不变。详见 [内置嗅探说明](06-embedded-sniffer.md)。

### 3.3 在 Edge（或 Chrome）中加载扩展

1. 打开 `edge://extensions`（Chrome 为 `chrome://extensions`），开启「开发人员模式」。
2. 点击「加载解压缩的扩展」，选择 `%USERPROFILE%\.yueying-bridge\extension`。
3. 记下新加载的「阅影 · 视频研究助手（实验）」的 ID。

### 3.4 注册 Native Host（Install）

~~~powershell
.\scripts\Bridge.ps1 Install -ExtensionId '<阅影扩展的实际 ID>' -Downloads '<Edge 设置中显示的下载目录>' -FFprobe '<ffprobe.exe 的路径>'
~~~

使用 Chrome 时加 `-Browser Chrome`，并传入 Chrome 中加载得到的扩展 ID 与 Chrome 设置里显示的下载目录：

~~~powershell
.\scripts\Bridge.ps1 Install -Browser Chrome -ExtensionId '<Chrome 中阅影扩展的实际 ID>' -Downloads '<Chrome 设置中显示的下载目录>' -FFprobe '<ffprobe.exe 的路径>'
~~~

- `-Browser` 默认 `Edge`，可省略；`Chrome` 只切换 Native Messaging 注册表路径（写入 `HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.yueying.bridge`）与提示文案，两者共用宿主清单和 `config.json`。
- `-Downloads` 必须与所选浏览器设置里显示的本地下载目录一致。不要使用映射网络盘、符号链接或联接。项目不会修改浏览器的默认下载设置。
- 下载目录与工作区不在同一磁盘时，可以加 `-Workspace '<与下载目录同盘的目录>'` 降低文件接管耗时。默认工作区是 `%USERPROFILE%\.yueying-bridge\cache`。
- `-HostExe` 可指定宿主程序；默认是 Python 目录下的 `yueying-host.exe`。
- `-Python` 可指定 Python；默认是仓库的 `.venv-lean\Scripts\python.exe`。

`Install` 会写入：

- `%USERPROFILE%\.yueying-bridge\config.json`：安装参数及偏好。重复安装更新下载目录、扩展 ID 等安装参数，未传 `-Workspace`、`-FFprobe` 时沿用原值。校验失败时不覆盖原配置。
- `%USERPROFILE%\.yueying-bridge\com.yueying.bridge.json`：Native Host 清单，`allowed_origins` 只含 `chrome-extension://<阅影扩展 ID>/`。
- 注册表 `HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.yueying.bridge`（`-Browser Chrome` 时为 `HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.yueying.bridge`），指向上述清单。若该键已指向别的清单，`Install` 会拒绝覆盖。

### 3.5 Bridge.ps1 参数一览

`-Action` 是必填参数，取值为 `Prepare`、`Install`、`Check`、`Uninstall`，也可以按位置直接写动作名。

| 参数 | 适用动作 | 默认值 / 约束 |
|---|---|---|
| `-Action` | 全部 | `Prepare` / `Install` / `Check` / `Uninstall` |
| `-ExtensionId` | `Install` | 32 位 `a`–`p` 扩展 ID |
| `-Downloads` | `Install` | 必须是已存在的本地目录 |
| `-Workspace` | `Install` | `%USERPROFILE%\.yueying-bridge\cache` |
| `-FFprobe` | `Install` | `ffprobe.exe`（按 PATH 查找） |
| `-HostExe` | `Install` | Python 目录下的 `yueying-host.exe` |
| `-Python` | 全部 | 仓库 `.venv-lean\Scripts\python.exe` |
| `-Browser` | 全部 | `Edge`（默认）或 `Chrome`；切换注册表路径、`edge://extensions` / `chrome://extensions` 提示与握手名称 |

### 3.6 可选配置项

偏好存储在现有 `config.json`。旧配置缺省字段使用下表默认值，显式值继续保留。

| 字段 | 单位 | 默认值 | 含义 |
|---|---|---:|---|
| `limit` | 字节 | 1 GiB | 单个任务允许的媒体大小上限 |
| `capacity` | 字节 | 20 GiB | 工作区任务总容量 |
| `ttl` | 秒 | 2592000（30 天） | 任务自最近访问起保留的时间，包括文字、时间轴和已缓存帧 |
| `media_ttl` | 秒 | 1800（30 分钟） | 浏览器原片自索引完成或最近一次从原片成功取帧起保留的时间 |
| `understanding` | 策略 | auto | auto 智能选择，local 本地转写与按需抽帧，native 优先宿主原生视频 |
| `allow_media_export` | 布尔 | false | 仅用户明确开启后注册导出工具 |
| `cloud_video_policy` | 授权 | ask_first | 首次问，或选 always 始终允许、ask_each 每次问、never 始终禁止 |
| `chunk` | 字节 | 262144 | HLS 分块大小，只允许 `262144` 或 `524288` |

旧配置自动使用默认值，无需重新安装或刷新扩展。两个 TTL 均为正整数。已记录的原片截止时间保持不变，下次索引完成或从原片取帧时使用新配置。

`downloads` 和 `workspace` 必须是绝对路径，不能是 UNC 路径，也不能包含 `..`。配置不合法时浏览器模式以 `SETUP_REQUIRED` 退出。理解和云端偏好由 Skill 下次读取。工作区、缓存或导出权限改变时需重启运行中的浏览器 MCP。

### 3.7 用自然语言管理

安装并通过检测后，Agent 执行 `yueying config offer`，根据 `ask_user` 在首次完成回复里集中询问一次。可回复“全部默认”，也可说“以后优先本地，结果保留十天，禁止整片上传”。主动查看、修改、恢复用 `config show`、`config set`、`config reset`。命令输出含最终值和本次变更的重启提示。完整例子见 [首次配置与权限](05-skill-preferences.md)。

浏览器工作区不同于 Edge 下载目录、模型目录及普通 MCP 输出。切换目录不会搬运或清理旧目录，旧缓存也不再由新目录的清理机制管理。不要把含私人文件的目录当作专用工作区。

## 4. 更新

- **只改了 Python 代码**：重启 MCP 客户端中的浏览器模式服务即可。
- **改了 `extension/` 下的文件**：重新执行 `Prepare`（会覆盖 `%USERPROFILE%\.yueying-bridge\extension` 中的副本），然后在 `edge://extensions` 找到「阅影 · 视频研究助手（实验）」，点击**刷新**。Edge 不会自动加载磁盘上的新文件，漏掉刷新是「修复已同步但仍复现旧问题」的常见原因。
- **重新加载导致扩展 ID 变化**（例如先移除再重新加载）：用新 ID 重新执行 `Install`，否则宿主清单的 `allowed_origins` 与扩展不匹配。
- 更新后执行一次 `Check`。

## 5. 自检

~~~powershell
.\scripts\Bridge.ps1 Check
~~~

`Check` 需要 Edge 正在运行且扩展已启用。检查前先停止浏览器模式 MCP，否则命名管道已被占用。它依次检查：

1. HKCU 注册是否指向本项目清单；
2. 宿主清单、`config.json` 是否存在；
3. 下载目录、ffprobe 是否存在，清单中的宿主程序与扩展来源是否一致；
4. 扩展副本是否包含内置嗅探模块（缺失时重新执行 Prepare 并刷新扩展）；
5. FFmpeg 是否可运行；
6. whisper-cli 与 GGML 模型是否就绪（模型取 `YUEYING_MODEL`，默认 `large-v3-turbo`）；
7. 与所选浏览器的握手（`python -m yueying.mcp_server --browser --check`，成功时 Edge 输出 `Edge PING/PONG OK`，`-Browser Chrome` 输出 `Chrome PING/PONG OK`）。

全部通过时输出 `All checks passed.`。否则抛出 `Missing: ...`，按列出的项目补齐：

| `Missing` 项 | 处理 |
|---|---|
| `HKCU registration` / `host manifest` / `config.json` | 重新执行 `Install` |
| `download directory` | 下载目录不存在或已移动，核对后重新 `Install` |
| `ffprobe` | `-FFprobe` 路径不对，重新 `Install` |
| `host executable / origin` | 宿主程序缺失，或扩展 ID 与注册不一致；确认已 `pip install -e ".[bridge]"`，必要时用当前 ID 重新 `Install` |
| `updated extension (run Prepare)` | 重新执行 Prepare 并刷新阅影扩展 |
| `FFmpeg` | 安装 FFmpeg 或确认 `imageio-ffmpeg` 可用 |
| `whisper-cli / GGML model` | 准备 Vulkan 版 whisper-cli 与模型 |
| `Edge handshake` / `Chrome handshake` | 所选浏览器未运行、扩展未启用、Native Host 未连通，或另一个浏览器模式实例占用了管道 |

## 6. MCP 客户端配置

浏览器模式通过 stdio 提供服务，启动命令是 `python -m yueying.mcp_server --browser`。`--browser` 不能与 `--local-only` 或 `--setup` 同时使用。

下面是通用示例，路径按实际安装位置替换：

~~~json
{
  "mcpServers": {
    "yueying-browser": {
      "command": "<仓库根目录>\\.venv-lean\\Scripts\\python.exe",
      "args": ["-m", "yueying.mcp_server", "--browser"],
      "env": {
        "YUEYING_DEVICE": "vulkan",
        "YUEYING_MODEL": "large-v3-turbo",
        "PATH": "<ffmpeg 与 ffprobe 所在目录>;%PATH%"
      }
    }
  }
}
~~~

| 环境变量 | 作用 |
|---|---|
| `YUEYING_DEVICE` | 转写设备；浏览器模式索引时未设置则为 `auto`。使用 Vulkan 时设为 `vulkan` |
| `YUEYING_MODEL` | 转写模型；未设置时为 `large-v3-turbo` |
| `PATH` | 让 FFmpeg 可被找到；桥接校验用的 ffprobe 来自 `config.json`，不依赖 PATH |

浏览器模式的索引子进程会移除 `YUEYING_COOKIES_FROM_BROWSER`，并设置 `YUEYING_MANAGED_DIR` 与 `YUEYING_BRIDGE_INPUT=1`（后者让 FFmpeg 只接受 `file` 协议输入），因此不会读取浏览器 Cookie。

同一时间只允许一个浏览器模式实例。第二个实例创建命名管道时会得到 `BRIDGE_BUSY`。

## 7. 浏览器模式 MCP 工具

浏览器模式默认注册五个工具，明确允许导出后增加 `export_media`。定义在 `src/yueying/bridge/tools.py`。所有工具的输入 schema 都是 `additionalProperties: false`，传入未定义的参数（例如请求头）会返回 `INVALID_ARGUMENT`。

工具出错时返回 `isError: true`，内容是一段 JSON：

~~~json
{"error": {"code": "DOMAIN_NOT_ALLOWED", "message": "只接受受支持站点的 HTTPS 视频页面。", "retryable": false}}
~~~

`retryable` 为 `true` 的错误码：`NETWORK_TEMPORARY`、`BRIDGE_OFFLINE`、`INTERRUPTED_BROWSER_CLOSED`、`FAILED_SNIFF_TIMEOUT`、`TIMEOUT`、`NOT_READY`。

### 7.1 watch_video

| 参数 | 类型 | 说明 |
|---|---|---|
| `url` | string | 受支持站点的 HTTPS 视频页面地址 |
| `refresh_media` | boolean，可选 | 默认 `false`。仅在明确需要重新获取已过期的授权原片时设为 `true` |

返回：`{"job_id": "<36 位任务 ID>", "state": "QUEUED"}`。命中已有任务或缓存时，返回那个任务当前的 `job_id` 和 `state`。

接受的地址（`src/yueying/bridge/policy.py` 的 `page()`）：

| 输入 | 规范化结果 | 缓存 key |
|---|---|---|
| `https://www.douyin.com/video/<1–24 位数字>`（也接受 `douyin.com`） | `https://www.douyin.com/video/<id>` | `dy:<id>` |
| `https://v.douyin.com/<3–40 位字母、数字、_、->` | `https://v.douyin.com/<码>/` | 提交时未知，落地后为 `dy:<id>` |
| `https://www.bilibili.com/video/BV<10 位>/<可选 ?p=N>`（也接受 `bilibili.com`） | `https://www.bilibili.com/video/BV<10 位>/?p=<N>`，缺省 `p=1` | `bili:<BV>:<N>` |
| `https://hlsjs.video-dev.org/demo/` | 原样 | 落地后为 `mux:player` |
| `https://test-streams.mux.dev/` | 原样 | 落地后为 `mux:player`（该页是静态目录页，按设计拒绝） |

地址长度上限 2048，必须是 `https`。查询参数中的跟踪字段会被去掉，不会原样传给 Edge。其他地址返回 `DOMAIN_NOT_ALLOWED`。不要传入本地文件路径、媒体直链、m3u8 地址或请求头。

重复提交默认复用已有分析，即使原片已经过期也能离线读取。短链按相同的规范化短链匹配，旧版任务可通过原 ID 或落地作品页复用。

需要补看新画面且已确认授权时，调用 `watch_video({"url":"https://www.douyin.com/video/123","refresh_media":true})`。原片仍可用或正在重新获取时复用任务。否则按原流程新建任务，使用返回的 ID 轮询和取帧。刷新期间旧 ID 仍按原期限和容量规则保留。桥接离线且需要新建任务时返回 `BRIDGE_OFFLINE`。

### 7.2 get_job_status

| 参数 | 类型 | 说明 |
|---|---|---|
| `job_id` | string | `watch_video` 返回的任务 ID，格式 `^[a-f0-9-]{36}$` |

始终返回 `job_id`、`state`、`progress`（0–1）、`error`（无错误时为 `null`，否则为 `{"code", "message", "retryable"}`）。

每次查询还返回 `media_available`（能否从原片取新画面）和 `media_expires_at`（Unix 秒，原片不可用时为 `null`）。`READY` 表示已有可读索引。轮询不延长原片寿命。

`state` 为 `READY` 时额外返回：

| 字段 | 说明 |
|---|---|
| `duration` | 时长（秒） |
| `width` / `height` | 视频分辨率 |
| `has_audio` | 是否有音轨 |
| `title` | 页面标题（最多 180 字符；疑似含链接、路径或凭证字样时改用 key） |
| `text_source` | 文字来源，`subtitle`（原片内嵌字幕）或 `asr`（本地识别） |
| `excerpt` | 前 10 段文字拼接后的前 180 个字符 |
| `capabilities` | `{"transcript": <是否有文字段>, "frames": true}` |

任务不存在或已被清理时返回 `JOB_EXPIRED`。

### 7.3 状态流转

~~~text
QUEUED → OPENING_TAB → SNIFFING → DOWNLOADING → VERIFYING → INDEXING → READY
                                                                  ↘ FAILED
任意非终态 --cancel_job--> CANCELED
~~~

- `QUEUED`：已入队，任务串行执行。
- `OPENING_TAB`：扩展创建后台静音标签页。
- `SNIFFING`：等待页面并确认目标媒体，最长约 25 秒。
- `DOWNLOADING`：浏览器内取回媒体（直接文件或 HLS 分块）。
- `VERIFYING`：本地接管文件，ffprobe 探测、必要时无损封装、三点解码。
- `INDEXING`：阅影本地转写并生成索引。
- 终态：`READY`、`FAILED`、`CANCELED`。

只有明确的暂时性网络错误 `NETWORK_TEMPORARY` 会自动重试一次（`attempt` 变为 2）。

### 7.4 get_transcript

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `job_id` | string | 必填 | 任务 ID |
| `start_sec` | number ≥ 0 | `0` | 区间起点 |
| `end_sec` | number 或省略 | 视频时长 | 区间终点 |
| `max_chars` | 整数 1–20000 | `6000` | 本次最多返回的字符数 |
| `cursor` | string 或省略 | 无 | 上次返回的 `next_cursor`，格式 `<段序号>:<段内偏移>` |

区间为左闭右开 `[start_sec, end_sec)`，要求 `start_sec < end_sec <= duration`。

返回：

~~~json
{
  "segments": [{"start": 0.0, "end": 1.36, "text": "……"}],
  "next_cursor": null,
  "reason": null
}
~~~

- `next_cursor` 不为 `null` 时，**保持区间不变**，把它作为 `cursor` 继续调用。
- 没有返回任何段时，`reason` 为 `NO_AUDIO`（没有音轨）或 `NO_TEXT`（有音轨但该区间没有文字）。
- 任务未 `READY` 时返回 `NOT_READY`。原片过期后仍可读文字，读取不会延长原片寿命。

### 7.5 get_frames

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `job_id` | string | 必填 | 任务 ID |
| `timestamps` | number 数组 | 无 | 指定时间点（秒），每个值须小于视频时长 |
| `range` | 对象 `{"start_sec": ..., "end_sec": ...}` | 无 | 在区间内均匀取帧，取每段中点 |
| `max_frames` | 整数 1–12 | `6` | 最多帧数；`timestamps` 的数量不能超过它 |
| `resolution` | 整数 160–1920 | `960` | 图片最大宽度（像素） |

`timestamps` 与 `range` **必须且只能提供一个**。返回内容是交替排列的文本和 JPEG 图片：每张图片前的一段文本是 `{"requested_sec": ..., "actual_sec": ...}`，分别是请求时间和实际取到的帧时间。指定时间取帧失败时，会退到该时间前 0.25 秒再试一次。

按请求秒数和 `resolution` 精确匹配缓存，区间模式使用计算出的中点。只有从原片成功取出新帧才会刷新原片期限。过期后仍可读取已缓存的画面。一次请求中只要有一帧缺失，整个调用返回 `MEDIA_EXPIRED`，不会自动重新获取原片。

### 7.6 cancel_job

| 参数 | 类型 | 说明 |
|---|---|---|
| `job_id` | string | 任务 ID |

返回 `{"job_id": ..., "state": ...}`。排队中的任务立即变为 `CANCELED`；运行中的任务先收到取消请求，需要继续轮询 `get_job_status` 直到进入终态。已结束的任务（包括 `READY`）调用取消不会改变状态。

### 7.7 可选的 export_media

仅在用户明确开启 `allow_media_export` 并重启后可见。**开启不代表授权保存每个视频**。每次必须由用户明确要求导出特定任务，并有权保存该内容。调用时传 `job_id`、`directory`（工作区和桥接下载暂存区之外的已有本地绝对目录）、`confirm: true`。成功返回 `job_id` 和 `path`，文件名为 `yueying-<任务ID>` 加原片扩展名。同名不覆盖，不续期，不自动重新获取，不纳入缓存回收。关闭后旧进程也会拒绝新导出，重启后从工具列表移除。不要自动批准此工具。

### 7.8 典型调用流程

1. `watch_video({"url": "https://www.bilibili.com/video/BV1RP4y1R7oc/?p=2"})`，记下 `job_id`。
2. 轮询 `get_job_status({"job_id": "..."})`，直到 `READY`、`FAILED` 或 `CANCELED`。
3. `READY` 后读取文字：`get_transcript({"job_id": "...", "start_sec": 0, "end_sec": 60})`；有 `next_cursor` 就续读。
4. 需要看画面时：`get_frames({"job_id": "...", "timestamps": [10]})`，或 `get_frames({"job_id": "...", "range": {"start_sec": 0, "end_sec": 60}, "max_frames": 6})`。
5. 不再需要时：`cancel_job({"job_id": "..."})`，然后轮询到终态。

## 8. 已实测站点与边界

以下结论来自日常 Edge 的真实网站实测，详见 [03 真机适配与验收报告](03-handoff.md) 第 8.4 节。

| 站点 / 页面 | 真机结论 | 说明 |
|---|---|---|
| 抖音普通作品页 `www.douyin.com/video/<id>` | 通过（3 个样本，约 10 s / 110 s / 390 s） | 后台静默下载、Vulkan 转写、取帧、自动关页、下载目录零残留 |
| 抖音短链 `v.douyin.com` | 通过（1 个样本） | 两跳 `v.douyin.com` → `www.iesdouyin.com/share/video/<id>/` → `www.douyin.com/video/<id>`，落地 key `dy:<id>` |
| B 站单 P | 通过 | 音视频双轨分别下载，本地无损合并为 `source.mp4` |
| B 站同一 BV 的分 P | 通过（P1、P2） | 缓存 key 含 P，P1 与 P2 的 key、cid、文件、时长、音轨相互独立 |
| 公网 HLS 点播页 `https://hlsjs.video-dev.org/demo/` | 通过 | 默认流为 MPEG-TS 分片，分块拉取后重封装为 `source.mp4` |
| `https://test-streams.mux.dev/` | 按设计拒绝 | 静态目录页，没有 `<video>` 播放器，返回 `FAILED_SNIFF_TIMEOUT` |

明确边界：

- **HLS fMP4**：TS 与 fMP4 的分块接收和本地重封装由自动化测试覆盖；真机公网页面只验证了 TS 分片，fMP4 尚未真机验证。
- **HLS 限制**：只接受带 `#EXT-X-ENDLIST` 的点播清单；加密（`EXT-X-KEY`）、直播、`BYTERANGE`、`DISCONTINUITY`、独立音轨（`EXT-X-MEDIA`）等复杂清单返回 `UNSUPPORTED_STREAM_TYPE`。主清单选择最低 `BANDWIDTH` 的变体，并且跳过声明了独立 `AUDIO` / `VIDEO` / `SUBTITLES` 组的变体。
- **DRM / 加密播放**：播放器带 `mediaKeys` 时返回 `UNSUPPORTED_STREAM_TYPE`。
- **无法唯一确认**：页面上找不到唯一目标播放器、作品 ID 不一致、B 站 cid 不一致或音视频轨无法配对时，返回 `AMBIGUOUS_MEDIA`，不会猜测。
- **鉴权**：媒体请求使用 `credentials: "omit"`，不手工转发 Cookie。依赖跳转或鉴权请求头的资源可能失败（`FAILED_DOWNLOAD_AUTH` 或 `DOWNLOAD_FAILED`）。
- **后台播放**：依赖 Edge 允许后台标签页加载媒体；若后台播放被限制，可能出现 `FAILED_SNIFF_TIMEOUT`。
- **校验强度**：下载文件的容器、大小、时长、轨道以及开头、中间、结尾三处解码都要检查通过；抽样不能保证每一帧都可解码。时长与页面给出的时长相差超过 `max(2 秒, 5%)` 会被判为不完整。
- **字幕**：只使用原片内嵌字幕，否则走本地语音识别。

## 9. 隐私底线与清理机制

- **Cookie 与签名直链不出浏览器。** 扩展的媒体请求不携带凭证（`credentials: "omit"`），不读取请求头中的 Cookie 或 Authorization。交给 `downloads.download` 的只是本扩展生成的 Blob 地址，签名地址不会进入下载记录。
- **持久化内容不含媒体地址。** 扩展写入 `storage.local` 的任务记录只有 `job_id`、`attempt`、`tabId`、下载 ID、截止时间、状态和规则 ID，不含页面地址或媒体地址。观测到的媒体地址只保存在内存中。
- **诊断信息脱敏。** 扩展上报的 `DIAG` 只包含域名、路径前缀、播放器状态和错误码，写入 `%USERPROFILE%\.yueying-bridge\logs\bridge-diag.jsonl`，不通过 MCP 工具返回。
- **下载目录**：扩展把文件保存到 `<下载目录>\agent-video-bridge\<job_id>\`。Python 侧接管后移入工作区；跨盘复制时会删除源文件，并在目录为空时删除该任务目录。
- **工作区**：任务位于 `<工作区>\jobs\<job_id>\`。失败或取消时，`clean()` 删除已知产物，包括 `stream.ts`、`stream.mp4`、`source.part.mp4` 以及索引目录中的 `audio.wav` 等中间文件。
- **原片回收**：只清理浏览器任务目录内的受管原片，默认 30 分钟。到期即停止提供新帧，在下一次清理时删除文件。工作线程空闲时每 60 秒检查一次，服务关闭期间到期的文件在下次启动时检查。用户自行提供的本地文件不参与。
- **结果回收**：索引、逐字稿、时间轴和按需缓存的 JPEG 默认自最近一次访问起保留 30 天。总容量加预留超过 `capacity` 时可提前按最近使用时间回收。清理跳过处理中和正在读取的任务。
- **任务页**：任务结束时，扩展关闭仍由它持有的后台静音任务页，并移除临时 DNR 规则和离屏文档。若用户激活、导航或关闭了任务页，任务以 `TAB_RELEASED` 结束，该页面不会被扩展关闭。
- **重启恢复**：扩展启动时如果发现上次遗留的任务记录，会清理规则、离屏文档和下载记录，但不会删除文件或关闭页面；无法确认归属的残留需要人工核对。

## 10. 卸载与清理

1. 停止浏览器模式 MCP。
2. 在所选浏览器的扩展页（`edge://extensions` 或 `chrome://extensions`）移除「阅影 · 视频研究助手（实验）」。
3. 执行（Chrome 加 `-Browser Chrome`）：

~~~powershell
.\scripts\Bridge.ps1 Uninstall
.\scripts\Bridge.ps1 Uninstall -Browser Chrome
~~~

`Uninstall` 只在所选浏览器对应的注册表键指向本项目清单时删除该注册，不触碰另一个浏览器下的注册项；若另一个浏览器仍注册到本项目清单则保留宿主清单，否则一并删除。为重装保留 `config.json`，包括已明确设置的权限。媒体缓存 `%USERPROFILE%\.yueying-bridge\cache` 和解压扩展目录 `%USERPROFILE%\.yueying-bridge\extension` 会保留，便于核对后手动删除。

## 11. 常见故障排查

| 现象 / 错误码 | 可能原因 | 处理 |
|---|---|---|
| `BRIDGE_OFFLINE` | Edge 未运行、扩展被禁用、Native Host 未注册，或宿主与扩展 ID 不匹配 | 打开 Edge，确认扩展启用，运行 `Bridge.ps1 Check` |
| `BRIDGE_BUSY` | 已有一个浏览器模式实例（例如 MCP 客户端已启动服务时又运行了 `Check`） | 停止其他实例后重试 |
| `SETUP_REQUIRED` | `config.json` 缺失或不合法，或 ffprobe / FFmpeg 无法启动 | 核对配置，必要时重新 `Install` |
| `DOMAIN_NOT_ALLOWED` | 地址不是白名单中的 HTTPS 页面，或传入了直链、m3u8、带额外参数的 HLS 演示页地址 | 改用受支持的页面地址 |
| `AMBIGUOUS_MEDIA` | 无法唯一确认播放器、作品 ID 或 B 站音视频轨 | 确认链接指向具体作品；查看 `bridge-diag.jsonl` 中该任务的诊断 |
| `FAILED_SNIFF_TIMEOUT` | 约 25 秒内没有找到目标媒体，或页面没有播放器（如静态目录页） | 检查页面是否有视频、后台播放是否受限 |
| `TAB_RELEASED` | 任务页被激活、导航离开、取消静音或被关闭；短链跳到了不允许的地址 | 不要操作后台任务页后重新提交 |
| `DOWNLOAD_FAILED` | 静默保存失败、下载中断、跳转，或临时请求头规则未生效 | 检查下载目录与站点权限；确认扩展已刷新到最新代码 |
| `FAILED_DOWNLOAD_AUTH` | 媒体请求返回 401 / 403 | 该资源需要浏览器凭证或特定请求头，当前不支持 |
| `HANDOFF_REJECTED` | 下载文件不在预期目录、文件名不符，或路径经过链接 / 联接 | 确认 `-Downloads` 与 Edge 实际下载目录一致，且目录不是网络盘或链接 |
| `QUOTA_EXCEEDED` | 媒体超过 `limit`，或工作区容量不足且无法回收 | 换更短的视频，或调整 `limit` / `capacity` 后重启 MCP |
| `FAILED_INTEGRITY_CHECK` | 文件不完整、音画不同步、无法解码，或时长与页面不符 | 重新提交；若持续出现，查看诊断日志 |
| `UNSUPPORTED_STREAM_TYPE` | 加密、DRM、直播或复杂 HLS 清单 | 当前不支持 |
| `INDEX_FAILED` | 本地模型或设备问题 | 检查 Vulkan whisper-cli、模型和 `YUEYING_DEVICE` |
| `INTERRUPTED_BROWSER_CLOSED` | 浏览器或 Native Host 连接中断 | 重新打开 Edge 后重新提交 |
| `EXPORT_DISABLED` | 导出权限已关闭或工作区已变更 | 核对设置，重启浏览器 MCP |
| `EXPORT_FAILED` | 目标目录不合规、文件同名或写入失败 | 选择工作区外可写的本地目录，不覆盖已有文件 |
| `MEDIA_EXPIRED` | 原片已过期或缺失，缓存中没有所需画面 | 可继续读取文字和已有画面。确认授权后可用 `refresh_media: true` 重新提交页面 |
| `JOB_EXPIRED` | 任务不存在，或已被 TTL / 容量回收 | 重新提交 |
| `NOT_READY` | 任务尚未 `READY` 就读取转写或取帧 | 继续轮询 |
| 修复已同步但仍复现旧问题 | Edge 没有刷新扩展，仍在运行旧代码 | 在 `edge://extensions` 点击该扩展的刷新 |
| `Check` 报 `host executable / origin` | 扩展被移除后重新加载，ID 已变化 | 用新 ID 重新 `Install` |

## 12. 相关文档

- [04 媒体生命周期](04-media-lifecycle.md) 记录兼容策略和测试结果。
- [开发与架构文档](development.md)：模块划分、数据流、边界约束、调试与回归。
- [03 真机适配与验收报告](03-handoff.md)：真机样本、耗时、根因与提交记录。
- [02 验收和交接](02-handoff.md)：早期隔离 Edge 阶段的交接记录。

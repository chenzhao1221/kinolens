# Windows 浏览器桥接使用手册

浏览器桥接用于必须在已登录浏览器中播放的授权视频。扩展在后台标签页定位当前作品，将媒体交给本机校验、转写和按需取帧。仅处理本地文件或普通网址时，直接用[普通模式](../README.md)即可。macOS 和 Linux 支持普通模式。

## 1. 准备

需要 Windows、Edge 或 Chrome（内核 116 以上），以及[本地安装版 KinoLens（影镜）](../README.md)。基础包已包含 CPU 转写、PyAV、FFmpeg 和 Windows 桥接。设备和模型都默认 `auto`，可选 CUDA 或 Vulkan。无需另装 ffprobe 或第三方嗅探扩展。

在 PowerShell 选择自己的安装方式，后续命令在同一窗口运行。

~~~powershell
# 双击 install.cmd 安装
$bridge = "$env:LOCALAPPDATA\kinolens\bin\kinolens-bridge.cmd"

# 如果使用项目的 .venv，改用下面这一行
# $bridge = ".\.venv\Scripts\kinolens-bridge.exe"
~~~

激活虚拟环境后也可以直接使用 `kinolens-bridge`。源码用户可直接调用 `.\scripts\Bridge.ps1`，脚本查找已激活的环境、项目 `.venv`、一键安装环境、旧环境和 PATH 上的入口。用 `-Python` 可明确指定解释器。

## 2. 安装和自检

~~~powershell
$browser = "Edge"   # Chrome 用户改为 "Chrome"
& $bridge Prepare -Browser $browser
~~~

1. 打开 `edge://extensions` 或 `chrome://extensions`，启用开发人员模式，点击“加载解压缩的扩展”，选择刚才打印的目录。两个浏览器可加载同一份文件。
2. 保持浏览器打开，运行下面两条命令（若同一浏览器的 KinoLens MCP 已由客户端自动启动，`Check` 会通过只读状态通道确认：已验证在线则直接通过；无法确认时报 `BRIDGE_BUSY`，不会强杀已有进程）。

~~~powershell
& $bridge Install -Browser $browser
& $bridge Check -Browser $browser
~~~

看到所选浏览器的 `PING/PONG OK` 和 `All checks passed.` 表示握手和基础依赖检查通过。若已有 MCP 实例且其状态通道确认在线，`Check` 会打印 `PING/PONG OK (existing MCP instance ... already verified online)` 并通过；仅管道被占用不等于握手成功。首次识别可能下载模型（Vulkan 无已有模型时默认下载量化版 `large-v3-turbo-q5_0`，约 574 MB）。握手不校验视频网站的访问权限，也不代表显卡已实际推理。

安装会根据扩展公钥计算 ID，并读取该浏览器最近使用的配置文件中的下载目录，未设置时使用 Windows 下载目录。请核对输出。多用户配置、公司策略或自定义下载目录可能需要手动指定。下载目录必须已存在，且为本地目录。浏览器询问保存位置时可能影响静默下载。

~~~powershell
& $bridge Install -Browser $browser -Downloads "实际下载目录的绝对路径"
~~~

可选 `-ExtensionId` 指定实际扩展 ID，`-Workspace` 指定工作区，`-HostExe` 覆盖所选浏览器对应的宿主。重新安装保留未指定的工作区及偏好。`-FFprobe` 为旧参数，新版本忽略。

**从旧版升级**时，先用本版重装 Python 包并运行 Prepare。旧版无固定公钥，扩展 ID 可能改变，请在扩展页移除旧版扩展、重新加载生成的目录，分别执行 Install 和 Check。之后常规更新只需 Prepare 并在各浏览器刷新扩展。Edge 保留原配置和缓存，Chrome 使用独立配置，旧的共享配置不会自动复制到 Chrome。

## 3. 配置和偏好

| 浏览器 | 目录（相对于用户主目录） | 宿主 |
|---|---|---|
| Edge | `.kinolens-bridge` | `kinolens-host.exe` |
| Chrome | `.kinolens-bridge/chrome` | `kinolens-host-chrome.exe` |

每个目录都有自己的 `config.json`、`com.kinolens.bridge.json`、日志和默认缓存。当前用户的 Native Messaging 注册分别位于 Microsoft Edge 和 Google Chrome 对应的注册表项下。每个浏览器可运行一个桥接实例，同一浏览器重复启动会报 `BRIDGE_BUSY`。

普通配置命令默认管理 Edge。要管理 Chrome，在同一 PowerShell 窗口先执行 `$env:KINOLENS_BRIDGE_BROWSER = "Chrome"`。切回 Edge 时设为 `"Edge"`。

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
| `vulkan_models_dir` | 路径 | 空 | 自定义 Vulkan GGML 模型目录；空表示沿用环境变量或默认目录 |
| `vulkan_bin_dir` | 路径 | 空 | 自定义 Vulkan whisper-cli 目录；空表示沿用环境变量或默认目录 |
| `chunk` | 字节 | 262144 | HLS 分块大小，只允许 `262144` 或 `524288` |

缺失的偏好字段使用默认值。两个 TTL 均为正整数。已记录的原片截止时间保持不变，下次索引完成或从原片取帧时使用新配置。

`downloads`、`workspace` 以及可选的 `vulkan_models_dir`、`vulkan_bin_dir` 必须是 Windows 绝对本地路径（支持中文和空格），不能是 UNC 路径，也不能包含 `..`。配置不合法时浏览器模式以 `SETUP_REQUIRED` 退出。理解和云端偏好由 Skill 下次读取。工作区、缓存或导出权限改变时需重启运行中的浏览器 MCP。Vulkan 资源目录优先级为显式环境变量（含旧别名 `YUYING_VK_*`、`WHISPER_VK_MODELS`）> 用户配置 > 默认 `~/.kinolens-vulkan`；已有 `whisper-cli.exe` 和 `ggml-*.bin` 直接引用原路径，不复制、不移动、不删除、不覆盖，修改配置不需要重装项目。

### 3.1 用自然语言管理

安装并通过检测后，Agent 执行 `kinolens config offer`。`offer` 返回结构化 `questions`（`id`、`type`、`prompt`、`description`、`default`、`current`、带说明的 `options`、`allow_custom`、`custom_input`、`cli_flag`）及 `defaults`、`resource_detection`、`display`。支持原生交互式提问卡片的宿主优先用原生组件；不支持的宿主回退到集中式纯文本选项。展示只读结构化结果，写入通过 `config setup` / `config set` 完成，二者解耦。可回复“全部默认”，也可用一句自然语言修改多项；未明确授权的敏感权限（尤其是原片导出）不得自动开启。已提示或已完成的配置不反复询问；取消或中断后可用 `kinolens config offer --reopen` 重新进入设置。主动查看、修改、恢复用 `config show`、`config set`、`config reset`。命令输出含最终值和本次变更的重启提示。运行 `kinolens config --help` 可查看各参数的完整示例。若自动检测到已有 Vulkan 资源，`offer` 只展示已发现路径，不追问资源目录。

浏览器工作区不同于浏览器下载目录、Vulkan 模型/二进制目录及普通 MCP 输出。切换目录不会搬运或清理旧目录，旧缓存也不再由新目录的清理机制管理。不要把含私人文件的目录当作专用工作区。

## 4. 更新与排错

- 更新源码后，非开发安装要在同一环境重新执行 `python -m pip install .`。更新扩展文件后执行 Prepare，并在使用它的每个浏览器中刷新。
- 如果安装前浏览器已启动，宿主未连接时可先刷新扩展，再执行 Check。核对扩展 ID、下载目录以及客户端选择的浏览器是否一致。
- 重新安装后仍无法转写，先在相同环境运行 `kinolens mcp --setup`，核对模型和设备。显式指定 `vulkan` 或 `cuda` 时不会回退。
- 已有 Vulkan `whisper-cli.exe` 或 GGML 模型时，用 `kinolens config set --vulkan-bin-dir "<目录>" --vulkan-models-dir "<目录>"` 直接引用原路径（支持中文与空格），不用重新安装项目；也可设置兼容环境变量 `KINOLENS_VULKAN_HOME` / `KINOLENS_VULKAN_BIN` / `KINOLENS_VULKAN_MODELS`。

## 5. MCP 客户端示例

只保留需要的服务。若客户端找不到命令，请用 `kinolens mcp --setup` 输出的 `kinolens-mcp` 绝对路径替换下面的 command。使用一键安装时，该文件位于 `%LOCALAPPDATA%\kinolens\venv\Scripts\kinolens-mcp.exe`，需填展开后的实际路径。JSON 路径可以使用正斜杠。

~~~json
{
  "mcpServers": {
    "kinolens-edge": {
      "command": "kinolens-mcp",
      "args": ["--browser"],
      "env": { "KINOLENS_BRIDGE_BROWSER": "Edge", "KINOLENS_DEVICE": "auto", "KINOLENS_MODEL": "auto", "PYTHONUTF8": "1" }
    },
    "kinolens-chrome": {
      "command": "kinolens-mcp",
      "args": ["--browser"],
      "env": { "KINOLENS_BRIDGE_BROWSER": "Chrome", "KINOLENS_DEVICE": "auto", "KINOLENS_MODEL": "auto", "PYTHONUTF8": "1" }
    }
  }
}
~~~

## 6. 本地处理边界

浏览器索引子进程只接受受管本地媒体，不读浏览器 Cookie。媒体探测在独立 PyAV 进程中进行，PyAV 和 FFmpeg 输入仅允许本地文件协议。扩展按选定的浏览器会话访问视频站点。

## 7. 浏览器模式 MCP 工具

浏览器模式默认注册五个工具，明确允许导出后增加 `export_media`。定义在 `src/kinolens/bridge/tools.py`。所有工具的输入 schema 都是 `additionalProperties: false`，传入未定义的参数（例如请求头）会返回 `INVALID_ARGUMENT`。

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

接受的地址（`src/kinolens/bridge/policy.py` 的 `page()`）：

| 输入 | 规范化结果 | 缓存 key |
|---|---|---|
| `https://www.douyin.com/video/<1–24 位数字>`（也接受 `douyin.com`） | `https://www.douyin.com/video/<id>` | `dy:<id>` |
| `https://v.douyin.com/<3–40 位字母、数字、_、->` | `https://v.douyin.com/<码>/` | 提交时未知，落地后为 `dy:<id>` |
| `https://b23.tv/<3–40 位字母、数字、_、->` | `https://b23.tv/<码>/` | 提交时未知，落地后为 `bili:<BV>:<N>` |
| `https://www.bilibili.com/video/BV<10 位>/<可选 ?p=N>`（也接受 `bilibili.com`） | `https://www.bilibili.com/video/BV<10 位>/?p=<N>`，缺省 `p=1` | `bili:<BV>:<N>` |
| `https://hlsjs.video-dev.org/demo/` | 原样 | 落地后为 `mux:player` |
| `https://test-streams.mux.dev/` | 原样 | 落地后为 `mux:player`（该页是静态目录页，按设计拒绝） |

地址长度上限 2048，必须是 `https`。查询参数中的跟踪字段会被去掉，不会原样传给浏览器。其他地址返回 `DOMAIN_NOT_ALLOWED`。不要传入本地文件路径、媒体直链、m3u8 地址或请求头。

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
- `VERIFYING`：本地接管文件，PyAV 探测、必要时无损封装、三点解码。
- `INDEXING`：KinoLens（影镜）本地转写并生成索引。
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

仅在用户明确开启 `allow_media_export` 并重启后可见。**开启不代表授权保存每个视频**。每次必须由用户明确要求导出特定任务，并有权保存该内容。调用时传 `job_id`、`directory`（工作区和桥接下载暂存区之外的已有本地绝对目录）、`confirm: true`。成功返回 `job_id` 和 `path`，文件名为 `kinolens-<任务ID>` 加原片扩展名。同名不覆盖，不续期，不自动重新获取，不纳入缓存回收。关闭后旧进程也会拒绝新导出，重启后从工具列表移除。不要自动批准此工具。

### 7.8 典型调用流程

1. `watch_video({"url": "https://www.bilibili.com/video/BV1RP4y1R7oc/?p=2"})`，记下 `job_id`。
2. 轮询 `get_job_status({"job_id": "..."})`，直到 `READY`、`FAILED` 或 `CANCELED`。
3. `READY` 后读取文字：`get_transcript({"job_id": "...", "start_sec": 0, "end_sec": 60})`；有 `next_cursor` 就续读。
4. 需要看画面时：`get_frames({"job_id": "...", "timestamps": [10]})`，或 `get_frames({"job_id": "...", "range": {"start_sec": 0, "end_sec": 60}, "max_frames": 6})`。
5. 不再需要时：`cancel_job({"job_id": "..."})`，然后轮询到终态。

## 8. 已实测站点与边界

以下结论来自日常 Edge 的真实网站实测。

| 站点 / 页面 | 真机结论 | 说明 |
|---|---|---|
| 抖音普通作品页 `www.douyin.com/video/<id>` | 通过（3 个样本，约 10 s / 110 s / 390 s） | 后台静默下载、Vulkan 转写、取帧、自动关页、下载目录零残留 |
| 抖音短链 `v.douyin.com` | 通过（1 个样本） | 两跳 `v.douyin.com` → `www.iesdouyin.com/share/video/<id>/` → `www.douyin.com/video/<id>`，落地 key `dy:<id>` |
| B 站短链 `b23.tv` | 已放行（白名单与扩展跳转校验，自动化测试覆盖） | `b23.tv/<码>` → `www.bilibili.com/video/BV<10位>`，落地 key `bili:<BV>:<N>` |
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
- **后台播放**：依赖浏览器 允许后台标签页加载媒体；若后台播放被限制，可能出现 `FAILED_SNIFF_TIMEOUT`。
- **校验强度**：下载文件的容器、大小、时长、轨道以及开头、中间、结尾三处解码都要检查通过；抽样不能保证每一帧都可解码。时长与页面给出的时长相差超过 `max(2 秒, 5%)` 会被判为不完整。
- **字幕**：只使用原片内嵌字幕，否则走本地语音识别。

## 9. 隐私底线与清理机制

- **Cookie 与签名直链不出浏览器。** 扩展的媒体请求不携带凭证（`credentials: "omit"`），不读取请求头中的 Cookie 或 Authorization。交给 `downloads.download` 的只是本扩展生成的 Blob 地址，签名地址不会进入下载记录。
- **持久化内容不含媒体地址。** 扩展写入 `storage.local` 的任务记录只有 `job_id`、`attempt`、`tabId`、下载 ID、截止时间、状态和规则 ID，不含页面地址或媒体地址。观测到的媒体地址只保存在内存中。
- **诊断信息脱敏。** 扩展上报的 `DIAG` 只包含域名、路径前缀、播放器状态和错误码，写入 `%USERPROFILE%\.kinolens-bridge\logs\bridge-diag.jsonl`，不通过 MCP 工具返回。
- **下载目录**：扩展把文件保存到 `<下载目录>\agent-video-bridge\<job_id>\`。Python 侧接管后移入工作区；跨盘复制时会删除源文件，并在目录为空时删除该任务目录。
- **工作区**：任务位于 `<工作区>\jobs\<job_id>\`。失败或取消时，`clean()` 删除已知产物，包括 `stream.ts`、`stream.mp4`、`source.part.mp4` 以及索引目录中的 `audio.wav` 等中间文件。
- **原片回收**：只清理浏览器任务目录内的受管原片，默认 30 分钟。到期即停止提供新帧，在下一次清理时删除文件。工作线程空闲时每 60 秒检查一次，服务关闭期间到期的文件在下次启动时检查。用户自行提供的本地文件不参与。
- **结果回收**：索引、逐字稿、时间轴和按需缓存的 JPEG 默认自最近一次访问起保留 30 天。总容量加预留超过 `capacity` 时可提前按最近使用时间回收。清理跳过处理中和正在读取的任务。
- **任务页**：任务结束时，扩展关闭仍由它持有的后台静音任务页，并移除临时 DNR 规则和离屏文档。若用户激活、导航或关闭了任务页，任务以 `TAB_RELEASED` 结束，该页面不会被扩展关闭。
- **重启恢复**：扩展启动时如果发现上次遗留的任务记录，会清理规则、离屏文档和下载记录，但不会删除文件或关闭页面；无法确认归属的残留需要人工核对。

## 10. 卸载与清理

1. 停止浏览器模式 MCP。
2. 在所选浏览器的扩展页（`edge://extensions` 或 `chrome://extensions`）移除「KinoLens（影镜）· Agent 视频桥」。
3. 执行（Chrome 加 `-Browser Chrome`）：

~~~powershell
& $bridge Uninstall -Browser $browser
~~~

`Uninstall` 只在所选浏览器对应的注册表键指向本项目清单时删除该注册，不触碰另一个浏览器下的注册项；若另一个浏览器仍注册到本项目清单则保留宿主清单，否则一并删除。为重装保留 `config.json`，包括已明确设置的权限。媒体缓存（对应浏览器目录的 `cache`）和解压扩展目录 `%USERPROFILE%\.kinolens-bridge\extension` 会保留，便于核对后手动删除。

## 11. 常见故障排查

| 现象 / 错误码 | 可能原因 | 处理 |
|---|---|---|
| `BRIDGE_OFFLINE` | 所选浏览器未运行、扩展被禁用、Native Host 未注册，或宿主与扩展 ID 不匹配 | 打开所选浏览器，确认扩展启用，运行 `& $bridge Check -Browser $browser` |
| `BRIDGE_BUSY` | 同一浏览器已有 KinoLens MCP 实例占用管道，但无法通过其只读状态通道确认浏览器连接（或该实例为不支持状态查询的旧版本） | 检查该实例状态；不要强杀，必要时正常停止后重试 |
| `BRIDGE_PERMISSION` | 当前用户无权创建或访问桥接管道，或状态通道所有者校验失败 | 检查本机权限和当前用户会话，不要使用其他用户或提权管道 |
| `BRIDGE_PIPE_ERROR` | 创建或访问桥接管道的其他系统异常 | 稍后重试；持续出现时查看系统事件与管道状态 |
| `SETUP_REQUIRED` | `config.json` 缺失或不合法，或 PyAV / FFmpeg 无法启动 | 核对配置，必要时重新 `Install` |
| `DOMAIN_NOT_ALLOWED` | 地址不是白名单中的 HTTPS 页面，或传入了直链、m3u8、带额外参数的 HLS 演示页地址 | 改用受支持的页面地址 |
| `AMBIGUOUS_MEDIA` | 无法唯一确认播放器、作品 ID 或 B 站音视频轨 | 确认链接指向具体作品；查看 `bridge-diag.jsonl` 中该任务的诊断 |
| `FAILED_SNIFF_TIMEOUT` | 约 25 秒内没有找到目标媒体，或页面没有播放器（如静态目录页） | 检查页面是否有视频、后台播放是否受限 |
| `TAB_RELEASED` | 任务页被激活、导航离开、取消静音或被关闭；短链跳到了不允许的地址 | 不要操作后台任务页后重新提交 |
| `DOWNLOAD_FAILED` | 静默保存失败、下载中断、跳转，或临时请求头规则未生效 | 检查下载目录与站点权限；确认扩展已刷新到最新代码 |
| `FAILED_DOWNLOAD_AUTH` | 媒体请求返回 401 / 403 | 该资源需要浏览器凭证或特定请求头，当前不支持 |
| `HANDOFF_REJECTED` | 下载文件不在预期目录、文件名不符，或路径经过链接 / 联接 | 确认 `-Downloads` 与所选浏览器实际下载目录一致，且目录不是网络盘或链接 |
| `QUOTA_EXCEEDED` | 媒体超过 `limit`，或工作区容量不足且无法回收 | 换更短的视频，或调整 `limit` / `capacity` 后重启 MCP |
| `FAILED_INTEGRITY_CHECK` | 文件不完整、音画不同步、无法解码，或时长与页面不符 | 重新提交；若持续出现，查看诊断日志 |
| `UNSUPPORTED_STREAM_TYPE` | 加密、DRM、直播或复杂 HLS 清单 | 当前不支持 |
| `INDEX_FAILED` | 本地模型或设备问题 | 检查本机转写后端、模型和 `KINOLENS_DEVICE` |
| `INTERRUPTED_BROWSER_CLOSED` | 浏览器或 Native Host 连接中断 | 重新打开所选浏览器 后重新提交 |
| `EXPORT_DISABLED` | 导出权限已关闭或工作区已变更 | 核对设置，重启浏览器 MCP |
| `EXPORT_FAILED` | 目标目录不合规、文件同名或写入失败 | 选择工作区外可写的本地目录，不覆盖已有文件 |
| `VIDEO_NOT_FETCHED` | 任务此前仅获取了字幕或独立音轨，尚未获取原始视频 | 需要画面时调用 `watch_video(url, refresh_media=true)` 按需获取视频（不重复转写） |
| `MEDIA_EXPIRED` | 原片已过期或缺失，缓存中没有所需画面 | 可继续读取文字和已有画面。确认授权后可用 `refresh_media: true` 重新提交页面 |
| `JOB_EXPIRED` | 任务不存在，或已被 TTL / 容量回收 | 重新提交 |
| `BRIDGE_LEGACY_CONFLICT` | 旧版独占式 MCP 正在占用主管道，无法共享连接 | 升级并重启该旧版客户端（不会自动强杀进程） |
| `BROKER_PROTOCOL_MISMATCH` | 本地共享 Broker 协议版本不兼容 | 关闭旧客户端待 Broker 空闲退出后重试 |
| `BROKER_CONFIG_MISMATCH` | 当前配置与运行中 Broker 不一致 | 关闭客户端等待 Broker 空闲退出或重启后重试 |
| `NOT_READY` | 任务尚未 `READY` 就读取转写或取帧 | 继续轮询 |
| 修复已同步但仍复现旧问题 | 浏览器没有刷新扩展，仍在运行旧代码 | 在浏览器扩展页点击该扩展的刷新 |
| `Check` 报 `host executable / origin` | 扩展被移除后重新加载，ID 已变化 | 用新 ID 重新 `Install` |

## 12. 相关文档

- [开发与架构文档](development.md)：模块划分、数据流、边界约束、调试与回归。
- [隐私说明](privacy.md)：本地处理、输出目录与数据去向。
- [第 08 阶段性能优化说明](08-performance.md)：多清晰度选择、平台字幕优先、独立音轨与按需视频获取、HLS 有界并发。
- [第 10 阶段多客户端共享 Broker 说明](10-shared-bridge.md)：多 Agent 并发接入、会话隔离、缓存分辨率匹配与受控本地取帧。
- [第 09 阶段 DSH 接入说明](09-dsh-integration.md)：在 DeepSeek Harness 中安装 KinoLens 插件、权限与验收记录。


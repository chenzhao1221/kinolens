# KinoLens（影镜）浏览器模式 · 开发与架构文档

本文面向**后续继续修改代码**的开发者，说明仓库结构、端到端数据流、已经踩过的边界约束、本地调试方法和回归 / 真机验收清单。安装、部署和使用见 [使用与部署手册](browser-bridge.md)；数据和权限说明见 [隐私说明](privacy.md)。

> 本仓库为 KinoLens（影镜）本地源码，只在本地分支提交，**不要 push**。文档中的行号会随重构变化，请以函数名和模块职责为准。

## 目录

1. [仓库目录与模块职责](#1-仓库目录与模块职责)
2. [端到端架构与数据流](#2-端到端架构与数据流)
3. [消息协议与状态](#3-消息协议与状态)
4. [关键实现与边界约束](#4-关键实现与边界约束)
5. [本地开发、扩展同步与调试](#5-本地开发扩展同步与调试)
6. [回归测试与真机验收清单](#6-回归测试与真机验收清单)
7. [开发底线](#7-开发底线)

## 1. 仓库目录与模块职责

```text
src/kinolens/
  mcp_server.py          原 MCP 服务；main() 中 --browser 转入 bridge.tools.serve()
  managed.py             受管本地文件入口（kinolens-local），浏览器模式索引子进程使用
  ffm.py                 FFmpeg 查找；KINOLENS_BRIDGE_INPUT=1 时给 -i 加 -protocol_whitelist file
  frames.py / report.py  抽帧与 manifest 读取（桥接复用）
  vulkan/                Vulkan whisper.cpp 后端、路径与模型（量化 turbo、精确模型名、官方 SHA-256 校验、可配置资源目录）
  bridge/
    __init__.py          标记可选的 Windows 浏览器 桥接包，独立模式不导入浏览器相关模块
    policy.py            Config 读取与校验（含 vulkan_models_dir / vulkan_bin_dir）、错误码表 MESSAGES、page() 地址规范化
    preferences.py       kinolens config，结构化 offer 问题与展示、本地设置、首次提示和重装合并
    ipc.py               Windows 命名管道：当前用户 DACL、长度前缀 JSON、Link 收发、只读状态通道与错误分类
    broker.py            共享本地 Broker：多客户端会话、任务订阅、帧读取租约、空闲退出
    native_host.py       kinolens-host：浏览器 stdio 与命名管道之间的转发，只放行固定消息类型
    jobs.py              Manager：队列、状态机、去重与缓存、接管、索引、取消、清理、DIAG 落盘
    media.py             文件安全检查、take() 接管、Chunks 分块接收、PyAV / FFmpeg 校验与无损封装
    tools.py             五个默认工具及可选导出、参数校验、错误包装、serve()
src/kinolens/bridge 之外的原有模块保持上游结构。

extension/                 MV3 胶水扩展「KinoLens（影镜）· Agent 视频桥」
  manifest.json          权限与 host_permissions
  sniffer.mjs            任务内响应识别、大小提示与去重
  worker.mjs             service worker：Native 连接、开页、DNR、嗅探、下载、清理、webRequest 观测
  offscreen.html/.mjs    离屏文档：以 redirect=error 读取完整媒体并生成扩展自身的 Blob
  hls.mjs                HLS 清单解析白名单、清单选择、分块发送
  adapters/select.mjs    站点规则：mediaURL()、keyOf()、inspectPlayer()、choose()、清晰度选择
  adapters/subtitles.mjs 平台字幕适配（B 站人工 / AI 字幕，校验 BV、CID、分 P）

scripts/
  Bridge.ps1             Prepare / Install / Check / Uninstall（默认 Edge，`-Browser Chrome` 切换宿主、配置、缓存和管道）
  bench_bridge.py        Windows 本地传输检查（不改注册表、Edge 或用户配置）
  edge_smoke.py/.cjs     通过真实 MCP stdio 的冒烟脚本

tests/
  sniffer.test.mjs       Node 响应识别单测
  extension.test.mjs     Node 扩展单测（select.mjs、hls.mjs）
  test_browser_bridge.py Python 桥接测试（离线 + 本地媒体）

docs/
  browser-bridge.md      使用与部署手册
  development.md         本文
  privacy.md             隐私与数据去向说明
  07-onboarding.md       第 07 阶段实现、实测数据、兼容性与遗留事项
  08-performance.md      第 08 阶段性能优化：多清晰度、平台字幕优先、按需获取视频、HLS 有界并发
  09-dsh-integration.md  第 09 阶段 DeepSeek Harness（DSH）插件：安装、权限与验收记录
  10-shared-bridge.md    第 10 阶段多客户端共享本地 Broker：架构、会话隔离与验收
```

## 2. 端到端架构与数据流

```mermaid
flowchart LR
  A[MCP 客户端] -- stdio --> B[mcp_server --browser]
  B --> C[bridge.tools 默认五个工具]
  C --> D[jobs.Manager 队列与状态机]
  D -- 命名管道 当前用户 DACL --> E[kinolens-host native_host]
  E -- Native Messaging stdio --> F[extension/worker.mjs]
  F -- 后台静音标签页 --> G[目标视频页面]
  G -. 只读 webRequest 观测 .-> F
  F -- MAIN world 注入 --> I[select.inspectPlayer / choose]
  F -- 会话级 DNR 7101/7102/7103 --> G
  F --> J[offscreen.mjs 整文件读取为 Blob]
  F --> K[hls.mjs 分块拉流]
  J -- downloads.download 到 下载目录/agent-video-bridge/job_id --> L[media.take 接管]
  K -- CHUNK + ACK --> D
  L --> M[media.verify PyAV + 三点解码 + 无损封装]
  D -- CHUNK --> N[media.Chunks 写 stream.ts / stream.mp4]
  N --> M
  M --> O[jobs.index KinoLens（影镜）自动选择设备转写与索引]
  O --> P[get_transcript / get_frames]
```

文字链路：

1. **提交**：`watch_video(url, refresh_media=False)` → `Manager.watch()` 调用 `policy.page()` 规范化地址并计算缓存 key，去重后入队，返回 `{job_id, state}`。
2. **下发**：工作线程 `Manager._worker()` 把状态置为 `OPENING_TAB`，`acquire()` 通过 `Link.send()` 发送 `START`（含 `url`、`limit`、`chunk`）。
3. **转发**：`kinolens-host` 或 `kinolens-host-chrome` 在管道与浏览器 Native Messaging 之间转发长度前缀 JSON，只放行 `PROGRESS`、`DIAG`、`FILE_READY`、`CHUNK`、`END`、`CANCELED`、`ERROR`、`PONG`、`PING`。
4. **开页**：`worker.mjs` 的 `open()` 创建 `active:false` 的 `about:blank` 标签页并静音，安装会话级 DNR 规则 7101（阻止该标签页主框架导航）和 7102（只允许目标站点的页面地址），再导航到目标地址，上报 `SNIFFING`。
5. **嗅探**：`sniff()` 读取本任务的 `webRequest` 观测，在页面 MAIN world 执行 `inspectPlayer()`，交给 `choose()` 生成下载计划：`direct`（抖音单文件）、`separate`（B 站音视频双轨）、`segmented`（HLS）。
6. **取回**：
   - `direct` / `separate`：`download()` 安装临时 Referer 规则 7103，离屏文档 `offscreen.mjs` 读取完整资源生成 Blob，再用 `downloads.download` 静默保存到 `<下载目录>\agent-video-bridge\<job_id>\`，最后发送 `FILE_READY`。
   - `segmented`：`hls.mjs` 的 `stream()` 逐片读取，按 `chunk` 大小发送 base64 `CHUNK`，每块等待 `ACK`，结束后发送 `END`。
7. **接管与校验**：`acquire()` 核对返回的 key（B 站还核对 cid 与两条轨），`media.take()` 把文件移入工作区，`media.Chunks` 把分块写成 `stream.ts` 或 `stream.mp4`。状态进入 `VERIFYING`，`media.verify()` 做签名、PyAV、音画对齐、时长比对和三点解码；双轨或 HLS 用 `-c copy` 无损封装为 `source.mp4`。
8. **索引**：状态进入 `INDEXING`，`Manager.index()` 以 `--local-only` 启动 KinoLens（影镜）索引子进程（自动选择转写设备），校验 `index/manifest.json`，写入 `ready.json`，状态变为 `READY`。
9. **读取**：`READY` 只要求索引有效。`get_transcript` 读取 manifest，`get_frames` 优先查任务内的帧缓存，未命中才检查原片。原片不可用时返回 `MEDIA_EXPIRED`，不会触发获取。

## 3. 消息协议与状态

### 3.1 管道与消息格式

- 管道名：`\\.\pipe\com.kinolens.bridge.<当前用户 SID>`（Chrome 在 SID 后追加 `.chrome`，见 `ipc.address()`）。DACL 只允许当前用户，创建时带 `PIPE_REJECT_REMOTE_CLIENTS` 与 `FILE_FLAG_FIRST_PIPE_INSTANCE`。只读状态通道使用同 DACL 的 `\\.\pipe\com.kinolens.bridge.<SID>[.chrome].status`，只回答 `STATUS` 查询（pid、online、extension、browser、started）。
- 帧格式：4 字节小端长度 + UTF-8 JSON，单条上限 `MAX_MESSAGE = 900_000` 字节，且必须 `v == 1`。
- 握手：宿主连上后发送 `HELLO`（带扩展 ID），MCP 侧回 `PING`，宿主回 `PONG`，之后 `Link.online` 置位。`--browser --check` 最多等待 12 秒。`Link.online` 只有在完整握手后才为真，状态通道的 `online` 直接读取该事件，不会把管道占用等同于握手成功。
- 消息按 `(job_id, attempt)` 分发到当前任务的队列（容量 8）；旧 attempt 的迟到消息不会进入当前任务。对重复送达的 `FILE_READY` / `END`，`Link` 会重发 `ACCEPTED`。
- 管道创建失败按错误分类：已有繁忙实例 → `BRIDGE_BUSY`；权限拒绝且无现有管道 → `BRIDGE_PERMISSION`；其他系统异常 → `BRIDGE_PIPE_ERROR`。`Check` 遇到忙碌主通道时通过状态通道确认：`online` 则直接通过并说明已有在线实例；无状态通道/超时/扩展不匹配或 `offline` 报 `BRIDGE_BUSY`；状态通道权限问题报 `BRIDGE_PERMISSION`。不连接或干扰主通道，不结束已有 MCP 进程。

### 3.2 方向与类型

| 方向 | 类型 | 说明 |
|---|---|---|
| MCP → 扩展 | `START` | 开始任务：`url`、`limit`、`chunk` |
| MCP → 扩展 | `ACK` | 确认某个 `CHUNK` 的 `seq` |
| MCP → 扩展 | `ACCEPTED` | 已接管 `FILE_READY` / `END` |
| MCP → 扩展 | `CANCEL` | 取消当前任务 |
| 扩展 → MCP | `PROGRESS` | `state` 为 `SNIFFING` 或 `DOWNLOADING`，可带 `progress` |
| 扩展 → MCP | `FILE_READY` | 直接文件：`files`、`key`、`title`、`duration`，B 站另有 `cid` |
| 扩展 → MCP | `CHUNK` | HLS 分块：`kind`（`ts` / `fmp4`）、`seq`、`byte_count`、`data`、`last` |
| 扩展 → MCP | `END` | HLS 结束：`seq`、`bytes`、`parts` 与计划元数据 |
| 扩展 → MCP | `DIAG` | 脱敏诊断，由 `jobs._write_diag()` 追加到日志 |
| 扩展 → MCP | `ERROR` / `CANCELED` | 失败错误码 / 已取消 |

扩展等待 `ACK` 或 `ACCEPTED` 的超时是 30 秒（`worker.mjs` 的 `acknowledged()`）。单个任务在扩展侧和 MCP 侧的总时限都是 1800 秒。

### 3.3 任务状态

`QUEUED` → `OPENING_TAB` → `SNIFFING` → `DOWNLOADING` → `VERIFYING` → `INDEXING` → `READY`；失败为 `FAILED`，取消为 `CANCELED`。终态集合是 `jobs.FINAL`。

### 3.4 错误码

错误码与公开提示定义在 `policy.MESSAGES`。扩展只能上报 `worker.mjs` 中 `codes` 集合里的错误码，其他异常统一变成 `DOWNLOAD_FAILED`。未知错误码在 `Failure` 中也会归一为 `DOWNLOAD_FAILED`。完整列表见使用手册的故障排查表。

## 4. 关键实现与边界约束

### 4.1 后台静音标签页与 Edge 延迟加载

- 任务页以 `active:false` 创建并静音（`open()`）。`guard()` 每次都确认标签页仍未激活、仍静音、地址仍属于本任务，否则 `TAB_RELEASED`。用户激活、导航、取消静音或提前关闭任务页都会触发 `TAB_RELEASED`（`worker.mjs` 末尾的 `tabs` 监听器）。
- Edge 对后台隐藏标签页会延迟 `<video>` 的布局与解码：`document.visibilityState === "hidden"` 时常见 `readyState === 0`、尺寸为 0。`inspectPlayer()`（`select.mjs` 第 34 行起）先按常规条件找「唯一可见且 `readyState >= 1`」的播放器；找不到且页面隐藏时，按站点放宽：
  - 抖音：唯一一个 `visibility === "visible"` 且 `currentSrc` 为 `https:` 的 `<video>`，标记 `deferred: true`；
  - B 站：唯一一个可见 `<video>`，标记 `deferred: true`；时长缺失时从 `__playinfo__.data.timelength` 或分 P 的 `duration` 读取，分辨率缺失时从 `dash.video[0]` 读取；
  - hls.js 演示页：唯一一个可见且 `currentSrc` 匹配 `blob:https://hlsjs.video-dev.org/` 的 `<video>`。
- `choose()` 中 `allowDeferred` 只对 `dy` 和 `mux` 生效：此时允许时长、分辨率未知，也不要求 `currentSrc` 出现在已捕获请求中。B 站的 `deferred` 走另一套单轨配对逻辑（见 4.4）。放宽只影响「选哪个地址」，下载后的 PyAV 与三点解码校验不变。
- 后台标签页加载完成后即使还没有任何媒体请求，也要探测 DOM：`sniff()` 在 `rows.length || curTab?.status === "complete"` 时执行 `inspectPlayer()`，避免一直等到超时。
- 嗅探总时长约 25 秒，每 350 ms 轮询一次。超时前发送 `DIAG`；若期间出现过媒体记录则报 `AMBIGUOUS_MEDIA`，否则报 `FAILED_SNIFF_TIMEOUT`。

### 4.2 抖音短链两跳、DNR 正则上限与预加载

- 实测短链跳转链为 `v.douyin.com/<码>/` → `www.iesdouyin.com/share/video/<id>/` → `www.douyin.com/video/<id>`。
- `policy.page()` 接受 `v.douyin.com` 短链，提交时 key 为 `None`；`acquire()` 在 key 为空时要求扩展返回的 key 匹配 `dy:[0-9]{1,24}`。
- 扩展侧 `keyOf()` 把 `v.douyin.com/<码>` 和 `www.iesdouyin.com/share/video/<数字>` 都识别为 `short`。`belongs()` 允许短链任务停留在 `short` 页面，或落到 `dy:` 页面；一旦 `landed`，之后只允许落地后的 key。`choose()` 要求短链任务最终页面的 key 以 `dy:` 开头，停在中间跳页面会被判为 `AMBIGUOUS_MEDIA`。
- B 站短链 `b23.tv/<码>` 同样受支持：`policy.page()` 规范化为 `https://b23.tv/<码>/`（key 为 `None`），扩展侧 `keyOf()` 识别为 `short:bili`，`belongs()` 允许停留在 `b23.tv` 或落到 `bili:` 页面，`choose()` 要求最终页面的 key 以 `bili:` 开头；`acquire()` 仅对 `https://b23.tv/` 开头的任务接受匹配 `bili:BV[A-Za-z0-9]{10}:[1-9][0-9]{0,4}` 的落地 key。DNR 放行正则同时覆盖 `b23.tv/<码>` 与 `www.bilibili.com/video/BV<10位>/`。
- DNR 规则 7102 的抖音正则是 `^https://(v\.douyin\.com/[a-zA-Z0-9_-]+|www\.iesdouyin\.com/share/video/[0-9]+|www\.douyin\.com/video/[0-9]+)/?([?#].*)?$`。曾使用 `[0-9]{1,24}`，展开后超过 Chromium RE2 的 2 KB 编译内存上限，规则被静默跳过，表现为 `DOWNLOAD_FAILED`。现在改为 `[0-9]+`，位数仍由 `keyOf()` 和 `page()` 校验。**修改任何 DNR `regexFilter` 时都要避免大范围重复展开。**
- 后台抖音详情页会预加载其他作品的视频。`deferred` 时以唯一可见的 `https` `currentSrc` 为目标，不再要求它命中捕获集合；仍要求 `https:`、站点白名单域名，并在有 `data-aweme-id` 时核对作品 ID。非 `deferred` 时仍要求 `currentSrc` 精确命中捕获集合，并拒绝 `blob:`。

### 4.3 内置媒体观测

- worker 注册只读 webRequest.onResponseStarted。sniffer.mjs 仅接收任务标签页的 HTTPS 2xx 候选，按 URL 去重，上限 200 条。响应头只取 Content-Type、Content-Disposition、Content-Length、Content-Range；文件名只用于类型推断，不用于落盘。候选只留在任务内存，归属仍由 choose() 校验。
- `manifest.json` 为此声明了 `webRequest` 权限，并把 `https://*.zjcdn.com/*`、`https://*.douyincdn.com/*` 加入 `host_permissions` 以便观测。注意 `select.mjs` 的 `mediaURL()` 下载白名单中，抖音只允许 `douyinvod.com`、`douyin.com`、`bytecdn.cn`；观测到的其他域名不会被选为下载地址。

### 4.4 B 站同 BV 多 P、备用镜与单轨配对

- **缓存隔离**：缓存 key 为 `bili:<BV>:<P>`，`P` 缺省为 1，所以同一 BV 的不同分 P 是不同任务。
- **页面与播放记录一致**：`inspectPlayer()` 读取 `__INITIAL_STATE__` 中当前 P 的 `cid`、`state.cid` / `videoData.cid`，以及 `__playinfo__.data.cid`。`choose()` 要求 `bv` 与 key 中的 BV 一致、`cid` 合法、`current === cid`；有 `playCid` 时要求它等于 `cid`，否则要求轨道路径中包含该 `cid`。
- **备用镜**：`urls()` 同时收集 `baseUrl`、`base_url` 和 `backupUrl` / `backup_url`。播放器可能切到备用镜，所以备用地址也要参与匹配。`mediaURL()` 拒绝带端口的地址，因此带非标准端口（实测见过 `:4483`）的备用镜会被过滤掉。
- **后台单轨**：后台标签页可能只先请求一条轨。`deferred` 且只有一条轨被捕获时，另一条轨从同一个 `__playinfo__` 的候选中配对，优先选与已捕获轨相同 CDN host 的地址，并要求通过白名单与 cid 校验。每条轨还带最多 3 个同 cid 的 `fallbacks`；`download()` 依次尝试，遇到 `QUOTA_EXCEEDED`、`CANCELED`、`TAB_RELEASED` 时不再换源。
- **交接核对**：`acquire()` 要求 B 站返回 `cid` 为 1–20 位数字，文件名恰为 `["video.m4s", "audio.m4s"]`，且两条的 `cid` 都等于该 `cid`，否则 `AMBIGUOUS_MEDIA`。`media.verify()` 检查两条轨的起始时间差不超过 0.5 秒、时长差不超过 0.75 秒，然后无损合并。
- **旧 CID 缓存淘汰**：`Manager._check_bili_cid()` 只在注入了 `cid_resolver(bv, p)` 时比较缓存 cid 与最新 cid；不一致且没有读取者时删除旧 `READY` 缓存并重新获取。默认 `cid_resolver` 为 `None`，此时不做这项检查，只能依赖 TTL 回收。`serve()` 创建 `Manager` 时没有注入解析器。
- **Referer**：`download()` 为 B 站（`bilivideo.com`、`bilivideo.cn`）和抖音（`douyinvod.com`、`douyin.com`、`bytecdn.cn`）安装临时会话规则 7103，只对由本扩展发起（`initiatorDomains: [chrome.runtime.id]`）的请求设置站点 Referer，避免无 Referer 时 CDN 返回 403。请求本身仍是 `credentials: "omit"`，`cleanup()` 会移除全部规则 7101、7102、7103。

### 4.5 HLS：后台暂停的 blob 播放器、清单白名单与分块

- 只精确接受 `https://hlsjs.video-dev.org/demo/` 与 `https://test-streams.mux.dev/`（后者是没有播放器的静态目录页，按设计拒绝）。带查询参数的演示页地址会被 `page()` 拒绝。
- hls.js 通过 MSE 播放，`currentSrc` 是 `blob:` 地址；后台标签页会在元数据加载前暂停，`readyState` 保持 0。`choose()` 对这种播放器从捕获记录中挑选 m3u8：要求至少一条，且所有 m3u8 路径的第一段相同（同一路流），再选路径最短的作为主清单。
- `hls.mjs` 的 `parse()` 是白名单解析：必须以 `#EXTM3U` 开头；只放行 `VERSION`、`TARGETDURATION`、`MEDIA-SEQUENCE`、`PLAYLIST-TYPE:VOD`、`INDEPENDENT-SEGMENTS`、`PROGRAM-DATE-TIME` 等标签；必须有 `#EXT-X-ENDLIST`；fMP4 只允许一个位于分片之前的 `EXT-X-MAP`。主清单选择最低 `BANDWIDTH` 且未声明独立 `AUDIO` / `VIDEO` / `SUBTITLES` 组的变体，并且只向下解析一层。
- 页面时长已知时，清单总时长须与之相差不超过 `max(2, 5%)`；后台暂停导致时长未知时跳过这一比对，由后续 PyAV 与三点解码兜底。
- 所有请求使用 `redirect: "error"`、`credentials: "omit"`、`referrerPolicy: "no-referrer"`。401 / 403 为 `FAILED_DOWNLOAD_AUTH`，408 / 502 / 503 / 504 为 `NETWORK_TEMPORARY`。分片地址必须落在 `test-streams.mux.dev`。
- 分块通过 Native Messaging 以 base64 发送，每块等待对应 `seq` 的 `ACK`。`media.Chunks` 只接受顺序 `seq`，允许完全相同的最后一块重放；`kind` 决定写入 `stream.ts` 还是 `stream.mp4`；结束时核对 `parts`、`bytes`、`seq`。`END` 只接受非 B 站 key，演示页要求 key 为 `mux:player`。
- `verify(..., remux=True)` 把 `stream.ts` / `stream.mp4` 无损封装为 `source.mp4`，成功后删除输入文件，因此任务结束后不应残留 `stream.ts`。
- 真机只验证了 TS 分片路径；fMP4 由 `test_segmented` / `test_pipeline` 的本地媒体覆盖。

### 4.6 取消链路与清理

- `cancel_job` → `Manager.cancel()`：排队中的任务直接置为 `CANCELED`；运行中的任务设置 `cancel` 事件。各阶段通过 `Task.check()` 或子进程轮询发现取消。
- 获取阶段中断时，`acquire()` 的 `finally` 向扩展发送 `CANCEL`，最多等 4 秒。扩展 `abort()` 中止请求，若正在离屏读取则关闭离屏文档。
- 扩展 `cleanup()` 移除 DNR 规则、关闭离屏文档、取消进行中的下载；未被 `ACCEPTED` 的已完成下载会删除文件；仍由扩展持有的任务页会被关闭。
- 失败或取消后，`_worker()` 调用 `clean()` 删除任务目录中的已知产物：`media.NAMES` 及其 `.part`、`stream.ts`、`stream.mp4`、`source.part.mp4`、`source.mp4`、`ready.json`、`ready.tmp`，以及 `index/manifest.json`、`index/.job`、`index/.job.tmp`、`index/audio.wav`、`index/audio.wav.json`、`index/audio.wav.txt`、`index/audio.wav.srt`。`audio.wav` 系列是修复「Vulkan 转写中取消遗留 `audio.wav`」时补上的。
- 索引阶段取消会终止索引子进程（`child.kill("canceled")`）。真机实测：下载中取消 0.41 秒进入 `CANCELED`，转写中取消 0.60 秒终止 `whisper-cli.exe`，无孤儿进程。
- `clean()` 只处理带 `.kinolens` 标记且目录名为 UUID v4 的目录，并逐个检查路径不是链接或重解析点。

#### 原片和结果分开计时

- `Config.media_ttl` 默认 1800 秒，与获取阶段的超时相互独立。`_worker()` 完成索引后启动计时，`store_frame()` 仅在新帧写入成功时续期。`_touch()` 只更新结果的访问时间，`ttl` 默认 2592000 秒。升级保留显式旧值。
- `ready.json` 通过同目录的 `ready.tmp` 原子替换，保存 `media_expires_at`、`frames` 和 `page_id`。旧任务缺少截止时间时使用 manifest 修改时间加媒体 TTL。恢复时校验 UUID、目录标记、文件名、索引中的 source 以及现存文件的安全性。原片缺失不阻止恢复。
- 帧文件名由请求宽度和请求秒数的双精度编码生成。帧表记录请求时间、实际时间和宽度，不接受外部路径。每个任务的 `frame_lock` 保护查找与生成，`readers` 保护整个读取过程。FFmpeg 沿用 `_FF` 并发限制，解码期间不持有 Manager 全局锁。
- `sweep()` 先删除已过期的受管原片并重算大小，再按结果 TTL 和容量回收整个任务。JPEG 及元数据增量计入容量。写入失败回滚新图片，重启时移除未登记的桥接帧、临时音频和未完成的临时文件。
- 默认优先复用有原片的结果，再复用仅有索引的结果。显式 `refresh_media=true` 跳过缺失原片的结果并复用进行中的任务，否则创建新任务。短链与演示页保留规范化页面地址的 SHA-256 摘要用于匹配，落地 key 的核对逻辑不变。

#### 对话偏好和可选导出

`cli.main()` 将 `config` 命令交给 `bridge.preferences`。安装、重装和偏好修改复用 Config 校验，使用同目录临时文件原子替换。普通模式可先保存偏好，启动浏览器桥接仍要求安装字段。Skill 读取策略并负责询问，宿主决定原生视频能力。权限边界和首次配置流程见 [使用与部署手册](browser-bridge.md) 与 [Skill](../src/kinolens/skill/SKILL.md)。

`browser_tools()` 按启动配置注册可选的 `export_media`。每次调用重新核对配置、明确确认、任务归属与原片期限，使用现有 `read()` 保护复制过程。导出目标必须是工作区外的已有本地目录，独占创建文件。导出不更新原片截止时间。

### 4.7 文件接管与路径安全

- `media.safe()` 在解析路径前逐级检查，拒绝符号链接、junction 等重解析点，文件还必须是普通文件且只有一个硬链接。
- `media.take()` 要求文件名属于 `raw.mp4`、`raw.webm`、`video.m4s`、`audio.m4s`，且扩展上报的路径必须等于 `<下载目录>\agent-video-bridge\<job_id>\<文件名>`，大小必须与上报一致。同盘直接改名；跨盘先复制到 `.part`、校验后改名并删除源文件，然后尝试删除空的任务下载目录。
- 扩展侧 `owned()` 同样要求下载项由本扩展创建、位于 `agent-video-bridge/<job_id>/` 下且文件名合法；完成时还要求 `finalUrl` 等于本扩展的 Blob 地址。

### 4.8 隐私安全底线

- Cookie 与签名媒体直链绝不出浏览器。媒体地址只在扩展内存中流转；`storage.local` 的 `task` 只保存 `job_id`、`attempt`、`tabId`、`downloads`、`deadline`、`state`、`ruleIds`。
- `inspectPlayer()` 只返回播放器与公开页面元数据，不返回任意对象、请求头或页面存储。
- `DIAG` 由 `inspectDiag()` 生成，只含 origin 与截断路径、标题前 48 字符、播放器状态、媒体域名与路径前 36 字符；失败阶段的 `rawErr` 会把 URL 替换为 `<url>` 并截断到 120 字符。日志不通过 MCP 返回。
- 标题若疑似包含链接、路径、`authorization`、`cookie` 或控制字符，会被替换为 key。
- 工具错误只返回公开错误码与提示，不回显传入的非法参数。

### 4.9 第 07 阶段：Vulkan 模型、资源目录、结构化首次设置与桥接自检

- **Vulkan 模型与默认选择**：`vulkan/download.py` 的 `MODEL_FILES` 增加 `large-v3-turbo-q5_0`（`ggml-large-v3-turbo-q5_0.bin`）。`canonical_name` 改为精确表匹配 + 显式别名（包括 `large-v3-turbo-q5-0`），不再做下划线替换和子串匹配，避免量化版被误判为完整版 `large-v3-turbo`。`AUTO_PREFERENCE = (large-v3-turbo, large-v3-turbo-q5_0, medium, small, base, tiny)`：`auto` 先复用已有完整版，其次量化版，再按原兼容顺序复用其他已有模型；都没有时 `DEFAULT_AUTO_MODEL = large-v3-turbo-q5_0`。显式模型名始终服从用户。CPU/CUDA 的 faster-whisper `resolve_model("auto")` 不变；量化 GGML 模型在 CPU/CUDA 路径给出明确错误。
- **下载完整性**：`MODEL_SHA256` 与 `MODEL_SIZE_BYTES` 来自 HuggingFace `ggerganov/whisper.cpp` 官方 API 的 LFS 元数据；`fetch()` 保留 `.part` 与 Range 断点续传，完成前校验精确大小与 SHA-256，不符则删除损坏分片并失败；`ensure_model` 对下载后的模型完成校验。`auto_model_preview()` / `describe_auto_model()` 供 MCP 提示、自检与 `config offer` 共用一个来源，避免各处默认值不一致。
- **自定义 Vulkan 资源目录**：`policy.Config` 增加 `vulkan_models_dir` / `vulkan_bin_dir`（空字符串表示未配置，旧配置兼容）；`preferences.PREFERENCES` 与 `setup`/`set` 增加 `--vulkan-models-dir` / `--vulkan-bin-dir`。`vulkan/paths.py` 解析优先级为显式环境变量（含 `YUYING_VK_*`、`WHISPER_VK_MODELS` 等旧别名）> 用户配置（当前浏览器的 `config.json`，只读解析）> 默认 `~/.kinolens-vulkan`。`KINOLENS_VULKAN_HOME` 等旧环境变量仍保持隔离语义。已有 `whisper-cli.exe`、GGML 文件按原路径直接引用；CLI、MCP、浏览器桥接索引子进程、自检与模型下载/解压都走同一组路径函数。
- **结构化首次配置**：`kinolens config offer` 保持原有平铺字段，并增加 `offer_schema=1`、`questions`、`defaults`、`resource_detection`、`display`。每个问题含 `id/type/prompt/description/default/current/options/allow_custom/custom_input/cli_flag/sensitive/unit`；选项含 `value/label/description/default/selected`。核心七项保持原顺序与默认值；两个 Vulkan 目录问题仅在 `resource_detection.needs_*` 为真时加入，自动检测成功时只在 `display` 与 `resource_detection` 展示已发现路径。`offer` 写入 `setup_prompted`，`setup` 才写 `setup_complete`；`offer --reopen` 允许取消/中断后主动重新进入（不标记完成）。展示/问题构造与写入分离，未引入 GUI 或新依赖。
- **桥接自检**：`ipc.listen()` 不再把所有异常吞成 `BRIDGE_BUSY`：按 WinError 与管道存在性区分 `BRIDGE_BUSY` / `BRIDGE_PERMISSION` / `BRIDGE_PIPE_ERROR`。每个 `Link` 在相同用户 DACL 下创建只读状态管道；`ipc.probe_status()` 在当前用户所有权校验后查询，只有 `Link.online` 已由完整 HELLO/PING/PONG 验证时才返回 `online`。`tools._check_bridge()` 遇到主通道被占用时只读探测已有实例；在线则 `PING/PONG OK (existing MCP instance ... already verified online)` 并以 0 退出，未确认/离线返回 `BRIDGE_BUSY`，权限或系统异常分别返回对应错误码。不终止任何已有进程，也不把管道占用当作握手成功。
- **测试**：新增/扩展 `tests/test_vulkan_asr.py`（精确模型名、auto 优先级、量化默认下载、校验、路径优先级与中文空格路径、faster-whisper 隔离）、`tests/test_preferences.py`（结构化 offer、自动发现跳过资源问题、中文空格目录配置、原子校验、`--reopen`）、`tests/test_bridge_ipc.py`（错误分类、状态通道在线确认、`Check` 各状态）。实测与遗留事项记录于 [07-onboarding.md](07-onboarding.md)。

## 5. 本地开发、扩展同步与调试

### 5.1 改 Python 代码

1. 修改 `src/kinolens/bridge/` 或 `mcp_server.py`。因为是 `pip install -e` 安装，重启浏览器模式 MCP 即生效。
2. 运行 Python 回归（见第 6 节）。
3. 如需真机验证，运行 `Bridge.ps1 Check`（Chrome 加 `-Browser Chrome`，检查 Chrome 注册项并输出 `Chrome handshake` / `Chrome PING/PONG OK`）。若同一浏览器已有 MCP 实例，`Check` 会只读探测其状态通道：确认在线则直接通过，否则报 `BRIDGE_BUSY`；不要强杀已有实例。

### 5.2 改扩展代码

1. 修改仓库 `extension/` 下的文件。
2. 执行 `.\scripts\Bridge.ps1 Prepare`，把改动同步到 `%USERPROFILE%\.kinolens-bridge\extension`。浏览器加载的是这个副本，不是仓库目录（Chrome 同样加载该副本，使用 `-Browser Chrome` 时提示 `chrome://extensions`）。
3. 在 `edge://extensions`（Chrome 为 `chrome://extensions`）点击「KinoLens（影镜）· Agent 视频桥」的**刷新**。
4. 运行 `node --test tests/sniffer.test.mjs tests/extension.test.mjs`，再做真机验证。

如果直接编辑副本目录，记得把改动同步回仓库，否则下次 `Prepare` 会覆盖副本。

### 5.3 诊断日志

| 文件 | 来源 | 用途 |
|---|---|---|
| `%USERPROFILE%\.kinolens-bridge\logs\bridge-diag.jsonl` | `jobs._write_diag()` 在收到扩展 `DIAG` 时自动追加 | 每行一条 `{ts, job_id, key, diag}`。嗅探超时时 `diag` 含 `tabStatus`、`obsCount`、`obsSummary`、`allHosts`、`lastErr`、`dom`；其他失败阶段含 `stage`、`errCode`、`rawErr` |
| `%USERPROFILE%\.kinolens-bridge\logs\real-site-diag.log` | 真机适配期间人工整理的记录 | 保存历史站点排查笔记，代码不会写入它 |

没有开关控制 `bridge-diag.jsonl`，只要扩展发送 `DIAG` 就会写入。排查顺序建议：先看 MCP 返回的错误码，再按 `job_id` 在 `bridge-diag.jsonl` 中找对应记录，结合 `dom.videos` 的 `rs`（readyState）、`srcKind`、`vis`、`visState` 判断是播放器未就绪、选错候选还是下载失败。日志位于仓库外，不要提交到 git；分享前仍应确认其中没有敏感内容。

### 5.4 新增一个站点适配器

当前没有插件式适配器接口，站点规则集中在少数几个函数里。新增站点时需要同步修改：

1. `policy.page()`：接受并规范化新站点的页面地址，给出缓存 key；不支持的地址继续返回 `DOMAIN_NOT_ALLOWED`。
2. `extension/manifest.json`：加入页面与媒体 CDN 的 `host_permissions`。
3. `select.mjs`：
   - `keyOf()` 识别页面并返回站点前缀；
   - `hosts` 增加该站点允许的媒体域名；
   - `inspectPlayer()` 读取能唯一确认作品的页面信息，必要时处理后台 `deferred`；
   - `choose()` 生成 `direct`、`separate` 或 `segmented` 计划。
4. `worker.mjs`：为新站点补充 7102 的允许导航正则（注意 RE2 上限），需要 Referer 时补充 7103 的域名；如有新的中间跳转，更新 `belongs()`。
5. `jobs.acquire()`：核对扩展返回的 key、文件名与必要的归属字段。
6. 测试：在 `tests/extension.test.mjs` 增加选择逻辑用例，在 `tests/test_browser_bridge.py` 增加地址与交接用例。
7. 真机验收通过前，不在文档中宣称支持该站点。

## 6. 回归测试与真机验收清单

### 6.1 自动化回归

~~~powershell
node --test tests/sniffer.test.mjs tests/extension.test.mjs
& .\.venv\Scripts\python.exe -m pytest -q -m "not net and not asr" --tb=short  # 含 08 性能与 10 共享 Broker 测试 (tests/test_phase10_shared_broker.py)
.\scripts\Bridge.ps1 Check
.\scripts\Bridge.ps1 Check -Browser Chrome   # 仅只读检查 Chrome 注册项与握手，不执行 Install/Uninstall
~~~

回归测试使用临时工作区和可控时钟，无需操作日常 Edge 或真实缓存。

桥接集成测试可设置 `KINOLENS_BRIDGE_TEST_ASR=1`。默认使用可用的本地模型，也可以指定设备和模型。历史测试环境见交接文档。

### 6.2 真机验收清单

每次改动扩展或桥接逻辑后，在所选浏览器中逐项确认：

- [ ] `Prepare` 后已在 `edge://extensions` 刷新扩展，`Bridge.ps1 Check` 全部通过。
- [ ] 抖音普通作品页：到达 `READY`，转写与取帧正常，任务页自动关闭。
- [ ] 抖音短链：经两跳落到 `www.douyin.com/video/<id>`，key 为 `dy:<id>`。
- [ ] B 站单 P：双轨下载并合并成功。
- [ ] B 站同一 BV 的 P1 与 P2：key、cid、时长、转写互不混淆。
- [ ] 公网 HLS 演示页：分块拉取、重封装为 `source.mp4`、无 `stream.ts` 残留。
- [ ] 静态目录页 `https://test-streams.mux.dev/`：按设计拒绝。
- [ ] 重复提交返回同一 `job_id`；下载中与转写中取消都能进入 `CANCELED`，无孤儿进程。
- [ ] `<下载目录>\agent-video-bridge` 无残留。
- [ ] `git diff` 与待提交文件中没有 Cookie、Authorization、完整签名地址或私密视频。
- [ ] 只在本地分支提交，不 push。

历史真机结果只代表当时版本；每次修改扩展或桥接逻辑后需按上表重新验收。

## 7. 开发底线

- Cookie 与签名媒体直链绝不出浏览器，`storage.local` 也不持久化完整签名地址。
- 未实测验证的路径不宣称支持。
- 只做本地提交，不向任何远端推送代码、Cookie 或私有素材。
- 不在仓库提交账号、Cookie、完整请求头或私密视频。
- 无法唯一确认作品或轨道时宁可失败，不做猜测。


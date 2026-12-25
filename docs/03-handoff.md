# 阅影 03 真机适配与验收报告 · 2026-12-25

> 本文记录旧版验收环境和结果。当前只需阅影扩展，升级与待验收项见 [内置嗅探说明](06-embedded-sniffer.md)。

## 1. 本地提交与改动清单

- **分支**：`feat/agent-video-browser`（仅本地提交，未向任何远端推送；原有两个 remote 均指向上游，严禁推送）
- **基线提交**：`dbc756ff35eb31801e57d97c468f44bff5b3fc6a`
- **核心代码提交**：`6739395019e5517670b9e254cfc484cdee1374b4`
- **本报告提交**：随本文件提交于同分支最新 `HEAD`

### 修改文件（8 个）
1. `extension/manifest.json`：新增 `webRequest` 权限与 `https://*.zjcdn.com/*`、`https://*.douyincdn.com/*` 观测域名。
2. `extension/worker.mjs`：
   - 增加严格按 `active.tabId` 隔离的只读 `chrome.webRequest.onResponseStarted` 媒体观测（仅在内存中记录 `{url, type, status, reqType}`，不读 `requestHeaders`/Cookie/Authorization，不持久化），与猫抓返回合并；
   - 标签页 `status === "complete"` 时即探测 DOM（解决后台未激活标签页延迟起播导致 `rows.length === 0` 死等的问题）；
   - 在 `download()` 中为离屏 `fetch` 挂临时会话 DNR `Referer` 规则（规则 ID `7103`，限定 `initiatorDomains: [chrome.runtime.id]` 与对应站点 CDN 域名，`credentials: "omit"` 不变，`cleanup()` 必清），避免 `bilivideo.com`/`douyinvod.com` 无 Referer 403；
   - 嗅探超时前发送脱敏 `DIAG` 诊断（仅含域名、路径前缀、`video` 元素状态与匹配错误，绝无完整签名 URL、查询串或凭证）。
3. `extension/adapters/select.mjs`：
   - 适配 Edge 后台隐藏标签页（`document.visibilityState === "hidden"`）：抖音仅当存在**唯一一个** `visibility === "visible"` 且 `currentSrc` 为白名单 `https:` 的 `<video>` 时按 `deferred: true` 放行（仍严格拒绝 `blob:`、多候选、非白名单域名与 `aweme` 不匹配；下载后仍走 `ffprobe` + FFmpeg 三点解码全量校验）；
   - B站后台 `readyState === 0` 时从 `window.__playinfo__.data.timelength` / `pageInfo.duration` 与 `dash.video[0]` 读取时长和分辨率；
   - B站 `urls()` 补齐 `backupUrl`/`backup_url`，并用安全过滤跳过带非标准端口（如 `:4483`）的备用镜 URL；后台标签页仅先拉到 1 条轨时，要求该轨命中 `captured` 且同 `__playinfo__` 配对轨通过白名单与 `cid` 校验。
4. `src/yueying/bridge/native_host.py`：允许透传脱敏 `DIAG` 消息。
5. `src/yueying/bridge/jobs.py`：
   - 将 `DIAG` 写入 `~/.yueying-bridge/logs/bridge-diag.jsonl`（不暴露给 MCP 工具）；
   - 新增 B站旧 CID 缓存失效检查 `Manager._check_bili_cid()`（投稿换源/分 P 重排导致 CID 变化时淘汰旧 `READY` 缓存）；
   - `clean()` 补齐 `index/audio.wav`、`index/audio.wav.json`、`index/audio.wav.txt`、`index/audio.wav.srt`，修复 Vulkan 转写中途取消遗留 `audio.wav` 的问题。
6. `scripts/Bridge.ps1`：修复 Windows PowerShell 5.1 下 `param()` 默认值中 `$PSScriptRoot` 为空导致找不到 `.venv-lean\Scripts\python.exe` 的问题。
7. `tests/extension.test.mjs`：新增抖音后台 `deferred`、B站 `backupUrl`、B站后台单轨配对与非标准端口过滤 3 项单测（共 17 项）。
8. `tests/test_browser_bridge.py`：新增 `test_bili_stale_cid_eviction` 单测。

### 核心根因记录（含猫抓屏蔽抖音源码证据）
1. **猫抓 2.7.4 硬编码屏蔽抖音**：
   - 安装路径：`C:\Users\chenxiao\AppData\Local\Microsoft\Edge\User Data\Default\Extensions\oohmdefbjalncfplafanlagojlakmjci\2.7.4_0`
   - `js/init.js:10-13`：`G.damnUrl = [/^https:\/\/.*\.douyin\.com\/.*$/i]; G.damnUrlSet = new Set();`
   - `js/init.js:171`：`damn: true`（强制屏蔽网站开关，且 `options.html` 未暴露 UI 开关）
   - `js/background.js:105`：`if (G.damn && G.damnUrlSet.has(data.tabId)) { return; }`
   - `js/background.js:664, 692` & `js/init.js:315`：通过 `isDamnUrl(url)` 填充 `G.damnUrlSet`
2. **Edge 后台标签页延迟媒体管线**：`active: false` 标签页下 `visState === "hidden"`，Edge 延迟了 `<video>` 布局与解码（`readyState=0`、`w=0,h=0`），导致抖音未发出网络请求、B站停在 `paused=true, readyState=0`。
3. **Edge 受限站点**：初期 `Preferences` 中 `extensions.user_permissions.restricted_sites` 含 `https://www.bilibili.com`，已由用户移除。
4. **脱敏诊断日志留存路径**（位于仓库外，未提交 git）：
   - `C:\Users\chenxiao\.yueying-bridge\logs\real-site-diag.log`
   - `C:\Users\chenxiao\.yueying-bridge\logs\bridge-diag.jsonl`

---

## 2. 真实环境部署与 MCP 配置

- **日常 Edge 配置**：`Default`（全程未关闭日常 Edge，未修改全局下载目录 `I:\downloads`）
- **猫抓（Cat-Catch）**：ID `oohmdefbjalncfplafanlagojlakmjci`，版本 `2.7.4`，外部消息接口兼容
- **阅影胶水扩展**：ID `hldljjhpgnjenamegeecfbobabibcfgi`，解压目录 `C:\Users\chenxiao\.yueying-bridge\extension`
- **HKCU Native Host 注册**：`HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.yueying.bridge` → `C:\Users\chenxiao\.yueying-bridge\com.yueying.bridge.json`
- **桥接配置**：`C:\Users\chenxiao\.yueying-bridge\config.json`（`downloads=I:\downloads`，`ffprobe=H:\video-project\tools\bin\ffprobe.exe`，`workspace=C:\Users\chenxiao\.yueying-bridge\cache`）
- **握手与启动顺序实测**：
  - `Bridge.ps1 Check`：`Cat Catch compatible API 2.7.4` + `Edge PING/PONG OK` + `All checks passed.`
  - 断开重连（Edge 先启动，连续两次 `--browser --check`）：第 1 次 `2462 ms`（exit 0），第 2 次 `7519 ms`（exit 0）
  - MCP 先启动（停 `yueying-host.exe` 后先起 MCP，由扩展 5s 定时器拉起新 host）：`5061 ms` 完成 `Edge PING/PONG OK`（exit 0）
  - 卸载 → 重装 → 自检全周期（`Uninstall` → 确认注册表清空 → `Install` → `Check`）：全部通过，交付时处于完全就绪状态。

### 真实可用 MCP 客户端配置
```json
{
  "mcpServers": {
    "yueying-browser": {
      "command": "C:\\Users\\chenxiao\\yueying\\.venv-lean\\Scripts\\python.exe",
      "args": ["-m", "yueying.mcp_server", "--browser"],
      "env": {
        "YUEYING_DEVICE": "vulkan",
        "YUEYING_MODEL": "large-v3-turbo",
        "PATH": "H:\\video-project\\tools\\bin;%PATH%"
      }
    }
  }
}
```

---

## 3. 各站点独立支持状态与真实实测数据

> 以下表格**仅记录日常 Edge 真实网站实测结果**，不包含模拟测试数据。

### 3.1 抖音（真实日常 Edge：**普通作品页已通过验收**；短链仅单测覆盖）
| 样本 | 页面链接 | 时长 | 首段文字耗时 | 首图耗时 | 原话段数 | 首图大小 (`actual_sec`) | 结果 |
|---|---|---:|---:|---:|---:|---:|---|
| `D3` | `www.douyin.com/video/7671996120533823579` | 10.03s | 13.52s | ~13.6s | 2 | 61,252 B (`5.0s`) | **READY** |
| `D2` | `www.douyin.com/video/7220432582184406332` | 109.98s | 38.03s | 38.21s | 7 | 28,036 B (`10.0s`) | **READY** |
| `D1` | `www.douyin.com/video/6883230583552511235` | 390.38s | 106.08s | 106.24s | 130 | 63,605 B (`10.0s`) | **READY** |

- 静默下载、自动交接、`ffprobe`/FFmpeg 三点解码、Vulkan `large-v3-turbo` 转写、按时间戳取帧、任务页自动回收、`I:\downloads\agent-video-bridge` 零残留均已真机验证通过。

### 3.2 B站（真实日常 Edge：**单 P 与合集 P1 已通过验收**；`P2` 后台单轨配对修复已同步待刷新复测）
| 样本 | BV / P / CID | 时长 | 首段文字耗时 | 首图耗时 | 原话段数 | 首图大小 (`actual_sec`) | 结果 |
|---|---|---:|---:|---:|---:|---:|---|
| `B1` | `BV14oUPzhETV` / P1 / `44470043369` | 634.62s | 81.06s | ~81.3s | 22 | 18,246 B (`5.0s`) | **READY**（双轨 m4s 下载+无损合并约 2s） |
| `P1` | `BV1RP4y1R7oc` / P1 / `38542707093` | 391.00s | 59.55s | 59.81s | 14 | 29,913 B (`10.002s`) | **READY** |
| `P2` | `BV1RP4y1R7oc` / P2 / `1266687892` | — | — | — | — | — | 真机首测/二测均 `AMBIGUOUS_MEDIA`；根因（后台仅拉 1 轨 + 含非标准端口 `backupUrl`）已在 `select.mjs` 修复并同步，待刷新扩展复测 |

- 缓存隔离已确认：`B1`（`bili:BV14oUPzhETV:1`, `cid=44470043369`）与 `P1`（`bili:BV1RP4y1R7oc:1`, `cid=38542707093`）各自独立落盘；`P2` 使用独立 key `bili:BV1RP4y1R7oc:2`，未污染 `P1` 缓存；旧 CID 缓存失效逻辑已通过 `test_bili_stale_cid_eviction` 单测验证。

### 3.3 HLS（真实站点目录页按策略正确拒绝；TS/fMP4 分块路径仅自动化/隔离覆盖）
- 真实访问 `https://test-streams.mux.dev/`：脱敏 `DIAG` 显示 `title: "Test HLS Streams"`、`videoCount: 0`（静态目录页、无 `<video>` 播放器），按「目录页无法唯一定位播放器时拒绝、不接受直接传入 m3u8」原则返回 `FAILED_SNIFF_TIMEOUT`，无残留页/规则。
- TS / fMP4 分块传输、逐块 ACK、取消清零、加密（`EXT-X-KEY`）/直播（无 `EXT-X-ENDLIST`）/复杂清单（`BYTERANGE`/`DISCONTINUITY`/`MEDIA:TYPE=AUDIO` 等）拒绝，由 `tests/extension.test.mjs`（17/17）及 `tests/test_browser_bridge.py`（含 TS/fMP4 本地重封装与 100 MiB 分块压测）覆盖，**尚未在真实带 `<video>` 播放器的公网未加密 HLS 点播页上做真机验收**。

---

## 4. 第五优先级：稳定性与异常边界验证

| 项目 | 验证方式 | 结果 |
|---|---|---|
| 重复提交（已 `READY` 缓存复用） | 真机实测（`D3`） | **通过**：返回同一 `job_id`，零延迟命中，不开新标签页 |
| 并发重复提交去重 | 真机实测（`B2`） | **通过**：连续提交返回同一 `job_id`，仅开 1 个任务页 |
| 下载中取消 | 真机实测（`B2` `DOWNLOADING` 态） | **通过**：0.41s 进入 `CANCELED`；`dl_dir` 与 `job_dir` 均清空，零残留 |
| Vulkan 转写中取消 & 孤儿进程检查 | 真机实测（`B3` `INDEXING` 态） | **通过**：0.60s 终止 `whisper-cli.exe`，`orphan_procs=0`；并顺手修复了 `clean()` 遗漏 `index/audio.wav` 的问题 |
| 安装 / 卸载 / 重装 / 自检全周期 | 真机实测（`Bridge.ps1`） | **通过**：`Uninstall` 清除 HKCU 注册，`Install` + `Check` 恢复 `All checks passed.` |
| 断线重连 & Edge/MCP 双启动顺序 | 真机实测 | **通过**：见第 2 节 |
| 用户接管任务页、下载目录不匹配、迟到旧消息、FFmpeg 合并取消、配额与过期清理、B站旧 CID 缓存失效 | 自动化集成测试（`test_browser_bridge.py`） | **通过**（全量 226 passed 中覆盖） |

---

## 5. 全量回归测试结果

- **Node 扩展测试**：`node --test tests/extension.test.mjs` → **17 passed / 0 failed**（127 ms）
- **Python 全量回归**：`& .\.venv\Scripts\python.exe -m pytest -q -m "not net and not asr" --tb=short` → **226 passed, 7 skipped, 3 deselected**（50.11 s）
  - 注：`.venv-lean` 为精简运行时环境，不含 `pytest`；回归测试沿用 `02-handoff.md` 约定在 `.venv` 运行。

---

## 6. 尚未解决或未真机覆盖的项目与补测步骤

1. **B站合集 `P2`（`BV1RP4y1R7oc/?p=2`）真机最终复测**：
   - 最新修复（`select.mjs` 忽略带端口 `backupUrl` + 后台单轨命中时配对同 `__playinfo__` 另一条 CID 轨）已提交、通过单测并同步至 `C:\Users\chenxiao\.yueying-bridge\extension`。
   - 复测步骤：在 `edge://extensions` 点一次「阅影 · 视频研究助手（实验）」的**刷新**，然后运行 `& .\.venv-lean\Scripts\python.exe C:\Users\chenxiao\.yueying-bridge\logs\run_batch.py P2`，确认输出 `READY`、`cid=1266687892` 且时长/原话与 `P1`（`391.00s`）完全独立。
2. **抖音短链（`v.douyin.com`）真机实测**：
   - `video-test-samples.md` 暂无真实短链样本；代码与单测已覆盖，拿到任意一条有权测试的 `https://v.douyin.com/...` 短链后直接传 `watch_video` 即可验收。
3. **公网真实 HLS 播放页（带 `<video>` 播放器）真机实测**：
   - `https://test-streams.mux.dev/` 为静态目录页（`videoCount: 0`），按规则正确拒绝。若需对真机网页 HLS（TS 与 fMP4）做发布级验收，需提供一个合法的、自带 `<video>` 播放器的未加密 HLS 点播页并加入站点白名单后实测。
4. **日常使用小提示**：
   - 后续如用浏览器模式 MCP 处理 B站换源/分 P 重排场景，可在初始化 `Manager` 时按需注入 `cid_resolver`，或依赖 TTL 过期回收。

---

## 7. 最后三项真机终验补测（2026-12-25 19:26–21:06，UTC+8）

后续本地提交（均未 push）：
- c929039：放行抖音短链中间跳 www.iesdouyin.com/share/video/<id>；B站后台配对优先同 CDN host 并提供同 CID fallbacks；精确放行 https://hlsjs.video-dev.org/demo/ 并支持 hls.js MSE blob 播放器从已捕获的 Mux .m3u8 选主清单；media.take() 跨盘搬运后删除空 UUID 目录；失败时上报脱敏 DIAG。
- 22d9001：抖音 DNR 规则 7102 的 [0-9]{1,24} 重复导致 Chromium RE2 超过 2KB 编译上限、规则被跳过，改为 [0-9]+（keyOf() 仍校验 {1,24}）。
- 90eb4ca：后台抖音详情页会预加载其他作品，唯一可见 https currentSrc 才是目标，deferred 时不再要求该地址出现在已捕获请求里；后台 hls.js 在元数据前暂停，readyState 保持 0，改为接受唯一可见的 blob:https://hlsjs.video-dev.org/ 播放器；播放器时长未知时跳过清单时长比对，仍由后续 ffprobe 与三点解码校验。

### 7.1 B站分 P P2：真机通过

https://www.bilibili.com/video/BV1RP4y1R7oc/?p=2，job 51e8a923-7d1f-4257-8048-21b345f216aa：
OPENING_TAB 0.00s → SNIFFING 0.50s → DOWNLOADING 1.50s → VERIFYING 11.51s → INDEXING 14.51s → READY 61.55s。
测试脚本随后因读取不存在的 Task.media 属性中断，未单独记下首段文字/首图相对提交的耗时；READY 已包含 Vulkan 索引。之后从该缓存任务读取转写与 10s 取帧：8 段，首段 [0.00-2.00] *Dramatic Music*，帧 actual_sec=10.0，JPEG 32,842 B。下载目录 0 残留。

| 维度 | P1 (?p=1) | P2 (?p=2) |
|---|---|---|
| cache key | bili:BV1RP4y1R7oc:1 | bili:BV1RP4y1R7oc:2 |
| job_id | 82966a22-15b4-4685-9522-72ef72265632 | 51e8a923-7d1f-4257-8048-21b345f216aa |
| cid | 38542707093 | 1266687892 |
| 标题 | Blender开源电影短片合集 | WING IT（天马行空） 2023 |
| 文件 | 48,580,979 B | 23,303,114 B |
| 时长 | 391.00s | 238.03s |
| 音视频轨 | hevc 1920x804 + aac 2ch 48kHz | h264 1280x720 + aac 2ch 44.1kHz |
| 段数 / 首段 | 14 / The End | 8 / *Dramatic Music* |

同 BV 不同 P 的 key、cid、落盘文件、时长、编码和首段均不同，未串缓存、未串音轨。

### 7.2 抖音短链 DS：尚未通过，修复已同步、待刷新复测

https://v.douyin.com/pTvjaKlDFVo/
- 19:26：TAB_RELEASED。短链两跳为 v.douyin.com → www.iesdouyin.com/share/video/7715725551889042751/ → www.douyin.com/video/7715725551889042751，中间跳被旧 DNR/keyOf 拒绝。
- 19:40：DOWNLOAD_FAILED，脱敏 DIAG：规则 7102 因 RE2 2KB 上限被跳过。
- 21:05（刷新后）：已落到 https://www.douyin.com/video/7715725551889042751，25.52s AMBIGUOUS_MEDIA。DIAG：唯一可见 video 的 currentSrc 主机为 v26-web.douyinvod.com，路径前缀 /78238504ffdec4cb824bea714d604cd7/6b；同时观测到 v11-weba.douyinvod.com 上另外两条 video/mp4 预加载，路径前缀不同。旧逻辑在已捕获请求非空时要求 currentSrc 命中捕获集合，因此拒绝。

90eb4ca 已按「唯一可见 https currentSrc」放行这种预加载场景，并同步到扩展目录。尚未在刷新后的 Edge 上复测到 READY，不能记为短链真机通过。

### 7.3 公网 HLS：尚未通过，修复已同步、待刷新复测

https://hlsjs.video-dev.org/demo/
- 19:26：DOMAIN_NOT_ALLOWED（当时未放行该域名）。
- 19:40：UNSUPPORTED_STREAM_TYPE，播放器 readyState 尚未就绪。
- 21:05：25.52s AMBIGUOUS_MEDIA。DIAG：title 为 hls.js demo，1 个可见 video，srcKind 为 blob，readyState 0，paused true，visState hidden；观测捕获到 test-streams.mux.dev/x36xhzz/x36xhzz.m3u8 与变体 url_0 的 m3u8，类型 audio/mpegurl。lastErr 为空，说明 inspectPlayer() 因 readyState >= 1 条件返回 null，未进入 choose()。

公开清单 x36xhzz 的变体是 MPEG-TS 分片（.ts，含 EXT-X-ENDLIST），默认 demo 流按此为 TS；真机分块下载、封装、转写和取帧尚未跑通，不能记为 HLS 真机通过。90eb4ca 已改为接受后台暂停的 blob 播放器。

### 7.4 回归与环境

- Node：node --test tests/extension.test.mjs → 22 passed / 0 failed
- Python：.venv\Scripts\python.exe -m pytest -q -m "not net and not asr" --tb=short → 227 passed, 7 skipped, 3 deselected
- Bridge.ps1 -Action Check：Cat Catch compatible API 2.7.4 + Edge PING/PONG OK + All checks passed.
- I:\downloads\agent-video-bridge：0 残留
- 待办：在 edge://extensions 刷新「阅影 · 视频研究助手（实验）」以加载 90eb4ca，再运行 run_final3.py DS HLS。

---

## 8. 刷新加载 90eb4ca 后的最终真机复测（2026-12-25 21:10–21:14，UTC+8）

测试脚本已使用 Task.source，不再读取不存在的 Task.media。两项均到达 READY。

### 8.1 抖音短链 DS：真机通过

- 输入：https://v.douyin.com/pTvjaKlDFVo/
- job_id：8c84eb63-201b-4b3e-a460-ba4224c3ea23
- 落地 key：dy:7715725551889042751
- 状态：OPENING_TAB 0.00s → SNIFFING 0.50s → DOWNLOADING 9.01s → VERIFYING 11.01s → INDEXING 12.01s → READY 37.03s
- 首段文字耗时：37.03s
- 首图耗时：37.22s
- 时长：106.01s
- 落盘：raw.mp4，4,192,485 B，h264 1280x720 + aac 2ch 44.1kHz
- 原话段数：58
- 首段样本：[0.00-1.36] 让AI写完稿；[1.36-3.38] 最麻烦的是你想改一个词；[3.38-6.02] 还得先打一大段话给他指路
- 取帧：requested_sec=10.0，actual_sec=10.0，JPEG 29,948 B
- I:\downloads\agent-video-bridge 残留：0

### 8.2 公网 HLS：真机通过

- 输入：https://hlsjs.video-dev.org/demo/
- job_id：3031a8df-e217-4a86-a70d-72c2170868f3
- key：mux:player
- 状态：OPENING_TAB 0.00s → SNIFFING 0.50s → DOWNLOADING 2.00s → VERIFYING 13.51s → INDEXING 14.02s → READY 182.13s
- 分块拉流阶段：DOWNLOADING 2.00s 到 VERIFYING 13.51s，约 11.5s
- 首段文字耗时：182.14s
- 首图耗时：182.28s
- 时长：634.63s
- 流格式：默认流来自 test-streams.mux.dev/x36xhzz，变体清单为 MPEG-TS 分片（.ts，含 EXT-X-ENDLIST）。任务结束后中间文件 stream.ts 已被重封装清理，最终文件为 source.mp4，20,049,865 B，h264 320x184 + aac 2ch 44.1kHz。320x184 对应主清单里的最低码率变体。
- 原话段数：139
- 首段样本：[0.00-5.00] This is for the first time I'm going to show you how to break it down.
- 取帧：requested_sec=10.0，actual_sec=10.0，JPEG 9,093 B
- I:\downloads\agent-video-bridge 残留：0

### 8.3 环境

- Bridge.ps1 -Action Check：Cat Catch compatible API 2.7.4 + Edge PING/PONG OK + All checks passed.
- 下载目录残留：0
- 未见 ffmpeg、ffprobe、whisper 残留进程。
- 本次没有新的代码改动。

### 8.4 站点总验收

| 站点 | 真机结论 |
|---|---|
| 抖音普通作品页 D3 / D2 / D1 | 通过 |
| 抖音短链 DS | 通过，落地 dy:7715725551889042751 |
| B站单 P B1、合集 P1、合集 P2 | 通过；P1 与 P2 缓存、cid、时长、音轨隔离 |
| 公网 HLS 播放页 hlsjs.video-dev.org/demo | 通过，TS 分块后重封装为 MP4 |
| test-streams.mux.dev 静态目录页 | 按设计拒绝，无 video 播放器 |

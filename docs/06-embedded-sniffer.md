# 阅影内置媒体嗅探 · 2026-12-25

Edge 只需加载阅影扩展。首次安装见[部署手册](browser-bridge.md)。旧用户执行 `.\scripts\Bridge.ps1 Prepare`，然后在 `edge://extensions` 刷新原阅影扩展。同步沿用原目录，只清理旧版生成的 `config.mjs`，不改 Native Host 注册、`config.json`、下载偏好或缓存。其他扩展无需操作。

## 代码来源与差异

对照 [xifangczy/cat-catch 2.7.4 的 js/background.js](https://github.com/xifangczy/cat-catch/blob/7a05f7ad0f7a432e8f60b9c98703887409e07455/js/background.js)（[上游 GPL-3.0 项目](https://github.com/xifangczy/cat-catch/tree/2.7.4)）。本次复用的是阅影原有 worker 的观测和筛选代码。下表记录功能对照，未复制或移植上游源码。

| 上游函数 | 阅影实现 |
|---|---|
| findMedia | [worker](../extension/worker.mjs) 继续监听 onResponseStarted，[observe](../extension/sniffer.mjs) 只处理当前任务标签页的 HTTPS 成功响应。每任务最多 200 个候选，按完整 URL 去重，任务结束即释放。 |
| CheckExtension / CheckType | 沿用 media 请求、音视频 MIME、播放清单、M4S 及已知 CDN 兜底。保留 mp4、webm、m4s、m3u8 四种后缀，不引入通用规则配置或大小过滤。 |
| fileNameParse | 只看 URL 路径末段及 Content-Disposition 的 filename、UTF-8 filename*。只在 MIME 缺失或为通用二进制时用后缀推断类型。附件名不用于落盘。 |
| getResponseHeadersValue | 仅取 Content-Type、Content-Disposition、Content-Length、Content-Range。合法字节范围的总长优先，206 总长未知时不把分片长度当文件大小。size 仅为提示。 |

移除外部扩展 ID、getData 消息、相关超时与不可用错误、安装检测、配置生成和测试替身。没有引入 UI、录制、下载器、请求头读取或全局缓存。未增加网站权限。嗅探不读取、保存或传递 Cookie、Authorization 等凭证。

[选择器](../extension/adapters/select.mjs) 仍校验页面、播放器、作品归属、下载域名和 B 站分 P / CID。保留原有后台延迟播放规则。直链和双轨仍由 offscreen 校验实际字节，HLS 仍只接受支持的点播清单，Python 侧继续校验完整性。拒绝 DRM、加密媒体和越权访问。

## 许可边界

本次独立实现仅参考行为，未分发猫抓的代码或资源，因此没有需附带的上游源码、版权通知或 GPL 许可证副本。阅影扩展及可独立运行的 Python 分析引擎继续适用[根目录 MIT](../LICENSE)。依据可参阅[美国版权局对方法和表达的区分](https://www.copyright.gov/help/faq/faq-protect.html)。

若未来直接并入上游受保护代码，分发组合扩展时应按 [GPLv3 第 4–6 节](https://www.gnu.org/licenses/gpl-3.0.html) 处理扩展整体，保留 MIT 和上游版权声明，提供完整许可证、来源版本、修改说明和日期、对应源码。不能只给单个模块贴 GPL 标签。Python 引擎可独立通过 CLI 运行，桥接通过 Native Messaging、管道和文件交接。若未来改变耦合方式，需按[GNU 关于组合程序的说明](https://www.gnu.org/licenses/gpl-faq.html#MereAggregation) 复核通信内容及分发边界，不能仅凭进程分离判定。

## 待主助手验收

- 运行 `node --test tests/sniffer.test.mjs tests/extension.test.mjs` 和[开发文档](development.md)中的 Python 回归。检查跨标签页、范围总长、附件名、去重、凭证隔离、错误归属与加密拒绝。
- 在无既有注册和桥接配置的隔离 Windows 用户下运行 `node scripts/edge_smoke.cjs <Python路径> <Host路径>`。仅模拟页面和 CDN，核对真实观测、下载、落盘、转写、抽帧及任务清理。
- 刷新已同步的阅影扩展，停止占用管道的浏览器 MCP 后运行 `.\scripts\Bridge.ps1 Check`。复核 ID、偏好、旧缓存命中。用有权访问的媒体验证抖音直链及短链、B 站多 P 双轨、HLS 点播和失败清理。历史报告的通过结果仅适用于当时版本。

## 验收结果 · 2026-12-25 23:13–23:22（UTC+8，提交 1ec1cd3）

自动化回归：

- Node：node --test tests/sniffer.test.mjs tests/extension.test.mjs，27 passed / 0 failed。
- Python：ffprobe 在 PATH 中，.venv 运行 pytest -m "not net and not asr"，254 passed, 7 skipped, 3 deselected。跳过项为 4 个需显式开启的本地 Vulkan 用例和 3 个缺少 test-media/test_zh.mp4 的 CLI 兼容用例。
- 隔离 Edge 离线集成（scripts/edge_smoke.cjs）：未执行。脚本要求当前用户没有桥接配置和注册，日常用户已有配置，启动即在该检查处退出；本机没有可用的隔离 Windows 用户。该项仍待在隔离用户下补跑。

日常 Edge（已刷新阅影扩展，未安装或改动其他扩展）：

- Bridge.ps1 Check：Edge PING/PONG OK，All checks passed.，exit 0。输出中不再有猫抓检查项。扩展 ID 与注册未变，config.json 前后哈希一致。
- 真机用例通过桥接 Manager 调用，与此前 run_final3.py 相同路径。旧任务的原片已按 media_ttl 过期删除，重新获取时传 refresh_media=true，确保真正打开页面嗅探，而不是命中分析缓存。

| 样本 | key / cid | 状态过程 | READY / 结束 | 时长 | 段数 | 取帧 | 结果 |
|---|---|---|---:|---:|---:|---|---|
| DS 短链 https://v.douyin.com/pTvjaKlDFVo/ | dy:7715725551889042751 | SNIFFING 0.50s → DOWNLOADING 10.01s → VERIFYING 10.51s → INDEXING 11.51s | 36.53s | 106.01s | 58 | 10.0s，29,948 B | 通过 |
| D3 直链 | dy:7671996120533823579 | DOWNLOADING 3.00s → VERIFYING 4.50s → INDEXING 5.51s | 13.52s | 10.03s | 2 | 5.03s，61,028 B | 通过 |
| P1 | bili:BV1RP4y1R7oc:1 / 38542707093 | DOWNLOADING 1.50s → VERIFYING 7.51s → INDEXING 8.51s | 63.56s | 391.00s | 14 | 10.002s，29,913 B | 通过 |
| P2 | bili:BV1RP4y1R7oc:2 / 1266687892 | DOWNLOADING 1.50s → VERIFYING 8.01s → INDEXING 8.51s | 67.06s | 238.03s | 8 | 10.0s，32,842 B | 通过 |
| HLS 演示页 | mux:player | DOWNLOADING 2.00s → VERIFYING 16.52s → INDEXING 17.02s | 220.72s | 634.63s | 139 | 10.0s，9,093 B | 通过 |
| test-streams.mux.dev 目录页 | — | SNIFFING 0.50s → FAILED 25.53s | — | — | — | — | 按设计拒绝，FAILED_SNIFF_TIMEOUT |

与 03 报告基线对比：

- DS：基线 READY 37.03s，本次 36.53s。raw.mp4 同为 4,192,485 B，h264 1280x720 + aac 44.1kHz，段数、首段和取帧大小一致。
- D3：基线 13.52s，本次 13.52s。时长、段数一致；取帧 JPEG 61,028 B，基线 61,252 B。
- P1：基线 59.55s，本次 63.56s。source.mp4 同为 48,580,979 B，hevc 1920x804 + aac 48kHz。
- P2：基线 READY 61.55s，本次 67.06s。source.mp4 同为 23,303,114 B，h264 1280x720 + aac 44.1kHz。P1 与 P2 的 key、cid、时长、编码、段数和首段均不同，未串缓存或音轨。
- HLS：基线 182.13s，本次 220.72s，慢约 39s，差异在 INDEXING 转写阶段（本次约 204s，基线约 168s）；分块下载阶段约 14.5s，基线约 11.5s。source.mp4 同为 20,049,865 B，h264 320x184 + aac，139 段，取帧 9,093 B。任务目录中没有 stream.ts 残留。
- 目录页：DIAG 显示 title "Test HLS Streams"、videoCount 0、obsCount 0，与基线一致。

兼容与清理：

- 旧缓存：过期原片的旧 D3 任务仍为 READY，media_available=false，转写仍可读取（2 段，内容与新任务一致）。本次新任务随后可被普通 watch 直接命中。
- 下载目录 I:\downloads\agent-video-bridge：每个用例结束后均为 0 个文件。
- 无 ffmpeg、ffprobe、whisper 残留进程；仅扩展自身拉起的 yueying-host 仍在运行。

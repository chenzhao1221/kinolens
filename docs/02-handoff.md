# 阅影 02 交接 · 2026-12-25

## 先读结论

本地开发分支 feat/agent-video-browser，从 feat/agent-video-base 的 b91313586bfd2bcabf3cd3d782048f6b25dd21a4 继续。没有向远端推送。两个原远端均指向上游。不要推上游。工作副本 C:\Users\chenxiao\yueying。用 git rev-parse HEAD 获取本次分支最新提交。

能在隔离 Edge 中用本地页面和猫抓替身完成下载、落盘、校验、Vulkan 转写、按秒返回 MCP 图片。**真实站点适配均为实验性，尚不能宣布 M1–M5 全部通过。** 未在日常 Edge 中安装猫抓、加载本扩展或保留注册。安装说明见 [browser-bridge.md](browser-bridge.md)。

用户材料在 I:\downloads 的 01、02 文档，交接报告位于用户目录 .kiro\crew\workspace\manga-lab\wb-tests\yueying-fork-t1-t5-result.md，授权样本清单在 D:\Documents\video-test-samples.md。原始材料留在本机。用户希望节约 5 小时限额，余量不足时先保存交接。

## 实测记录

系统为 Windows，Edge 158.0.4370.61，Python 3.13.14，Node 26.13，FFmpeg/ffprobe 取自 H:\video-project\tools\bin，ffprobe N-129288-gc81e35cf2b-20261125。沿用 01 的 RX 7700 XT、whisper.cpp Vulkan、large-v3-turbo。固定样片为仓库 test-media/test_zh_small.mp4，640×360，24 秒。下表各行复用了同一素材，耗时为单次测得的累计秒数，不能算成不同真实作品。双轨、TS、fMP4 样本由 FFmpeg 无损拆分或重封装。

|路径|成功/尝试|首段查询|首图|证据与限制|
|---|---:|---:|---:|---|
|隔离 Edge，模拟页面/CDN/猫抓|1/1 修正后|11.44|11.62|真实 MV3、下载、HKCU Native Host、管道、MCP stdio 和磁盘交接。请求 12.34 s，实际 12.36 s。304217 B，完成后仅初始页，零临时规则，无任务状态|
|本地 direct|1/1|14.48|14.64|模拟 FILE_READY，真实索引、取帧|
|本地无声|1/1|0.86 返回无音轨|1.01|无 ASR，图片可用|
|本地 separate|1/1|10.95|11.10|模拟文件记录，真实双轨检查、合并、索引；混入其他 CID 被拒绝|
|本地 TS|1/1|11.49|11.66|模拟分块，重封装、转写、取帧，实际 12.366444 s|
|本地 fMP4|1/1 修正后|10.26|10.42|单初始化段，实际 12.366406 s|
|真实抖音 / B 站 / HLS|各 0/0|未测|未测|无真实命中、下载或授权结论|

回归套件在分支开发副本运行，Python 229 passed / 3 skipped / 3 deselected，92.40 s。原有三个跳过源于缺 test_zh.mp4。Node 14/14。下列命令适用于本机，独立干净环境需先装 dev 和 bridge 依赖。

~~~powershell
$env:Path = "H:\video-project\tools\bin;$env:Path"
$env:COLUMNS = "180"
$env:YUEYING_BRIDGE_TEST_ASR = "1"
& .\.venv\Scripts\python.exe -m pytest -q -m "not net and not asr" --tb=short
node --test tests/extension.test.mjs
& .\.venv-lean\Scripts\python.exe scripts/bench_bridge.py
~~~

S4 的 100 MiB 同数据实测通过 Python 模拟浏览器 stdio、独立宿主进程、真实 Windows 命名管道及落盘 ACK。每次传输比对 SHA-256。256 KiB 宿主先启动 56.98 MiB/s，取消往返 0.90 ms。512 KiB MCP 先启动 47.82 MiB/s，取消往返 1.29 ms。传至 25%、50%、100% 时采样，MCP 测试进程工作集最大分别 35.41、36.56 MiB，宿主 11.62 MiB。取消测试在已确认一块后进行，临时文件清空。未测真实浏览器 JS、网络、在途阻塞时的取消与全程内存峰值。

## 复现隔离 Edge

需要本机可用的 Playwright、已安装的 Edge 和新分支 yueying-host.exe。脚本会在安装前检查当前用户是否已有配置/注册，有则退出。只在没有日常桥接注册时运行。使用临时解压扩展和独立临时 Edge 配置，拦截合成页面和媒体，不调用真实站点。仅测试期间将实际临时扩展 ID 注册到 HKCU，退出自动卸载。不要与日常浏览器模式 MCP 同时启动。

~~~powershell
$env:NODE_PATH = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules"
$env:Path = "H:\video-project\tools\bin;$env:Path"
node scripts/edge_smoke.cjs (Resolve-Path .\.venv-lean\Scripts\python.exe).Path (Resolve-Path .\.venv-lean\Scripts\yueying-host.exe).Path (Get-Command pwsh).Source
~~~

已排查的问题包括 Windows Store Python 看不到 PowerShell 写入的 LocalAppData 配置（改用用户主目录），同步管道双向读写死锁（改用 OVERLAPPED），初始化段写到当前目录（隔离 FFmpeg cwd），Playwright 覆盖文件名为 UUID（两次被交接拒绝，改为隔离浏览器默认下载行为）。旧回归的日志断行受 COLUMNS 影响，避免额外设置 YUEYING_VULKAN_MODELS 干扰旧环境隔离用例。不要放宽文件名或路径验证来消除错误。

## 接手顺序

1. 用用户确认有权处理的样本。D1–D3、B2/B3、P1/P2 授权未确认，不要下载。B1 标注原片 CC BY 3.0，转载内容另核。H1、H2 为同页同片的两种清单，站点条款和编码待核。未下载清单中的任何候选。不要把候选写成已授权。
2. 在真实 Edge 配置中核对猫抓及其外部接口。开发时默认配置没有找到匹配安装。按安装说明生成解压副本并确认实际 ID。先验证 Check 的真实 PING/PONG、退出重连、取消、实际下载根目录变更。自动测试验证了安装和卸载，完整 Check 仍缺实际猫抓。未更改用户下载偏好。
3. S1 用 5–10 条明确授权的短链、长短视频和预加载页逐条核对命中、静音、后台加载、弹窗、403。当前只允许精确 currentSrc，blob 或跳转链不明确就停。未测试原生直下签名 URL 和临时 Referer/Origin 规则的对比，不要假定可用。没有针对站点改头。
4. S2 用普通投稿加同一 BV 的两个 P 核对播放信息、CID 及完整轨。当前按 BV/P 复用已确认记录，保存 CID；如果投稿换源重排，同一 P 在缓存期内没有重新打开页面核对最新 CID。需在真实站点验证前处理这个边界。无法确认完整轨或主播放器就保持实验性。
5. S4 继续做真实授权 HLS 页面、真实 MV3 分块吞吐与浏览器内存峰值。目录页无法唯一定位播放器时应拒绝。现阶段未验证断电恢复、在途浏览器强退后的所有清理路径、长视频配额与系统休眠。重启时保守保留无法确认归属的页和文件。失败后检查自有目录和扩展状态，勿批量删除用户下载内容。
6. 不要把没有真实样本的支持路径改成正式可用。剩余重点是站点实测、用户接管和异常退出、在转写/合并中取消的无孤儿进程确认。测试中未把网页签名地址、请求头、登录凭证或私密媒体加入仓库。

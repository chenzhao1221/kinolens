## DeepSeek Harness (DSH) 安装与能力分层

1. 插件已安装。读取上方启动检查并核对当前工具列表。只读验证可调用 `mcp__kinolens__list_videos`（limit=1），避免回显无关视频信息。本地文件用 `mcp__kinolens__watch_video`，普通服务支持 URL 时也用它处理获准分析的公开 YouTube 视频。受支持的 B 站和抖音页面（含 `v.douyin.com`、`b23.tv` 短链）用 `mcp__kinolens-browser__watch_video`。缺桥接只影响后者。用户给出 B 站 / 抖音 / YouTube 链接（含短链），涉及查看内容、核对画面/抽帧或按需导出时优先走 KinoLens，不要自己手搓 `curl` / `ffmpeg` 绕开。
2. 核心检查通过就复用。失败先确认显式路径及同一环境的 `kinolens mcp --check`，可在启动 DSH 前指定 KINOLENS_MCP_BIN 或 KINOLENS_PYTHON 绝对路径。仅缺失且允许安装时，在可信完整源码根目录用 Python 3.10+ 虚拟环境执行 `python -m pip install .`。插件包不含源码。安装或修复后重启 web 并重新检查，不要重复安装。
3. 仅用户需要浏览器模式时，在 Windows 选择 Edge 或 Chrome。已配置则跳过安装。缺失时经同意执行 `kinolens-bridge Prepare`，请用户在目标浏览器加载提示目录并确认下载目录，再执行 `kinolens-bridge Install` 和 `kinolens-bridge Check`。检查时停止浏览器 MCP。重启 web 后验证工具和在线状态。
4. 首次需要本地转写时复用已有模型，缺失时说明下载和空间需求，经同意执行 `kinolens mcp --setup`。工具发现无需下载模型。
5. 按正文的首次配置流程使用同一核心的 `kinolens config offer`。仅确认后执行 `kinolens config setup`，保留缓存、云端和导出偏好。未经明确允许，绝不自动开启原片导出；原片导出留了导出开关，默认关闭，用户需要时开启或按明确要求单次导出即可，也绝不自动向云端发送完整视频。提示用户返回的转写、标题和画面可能进入宿主模型上下文。

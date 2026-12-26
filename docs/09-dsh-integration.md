# 09 · KinoLens（影镜）接入 DeepSeek Harness

2026-12-26 · 在 `feat/dsh-integration`（基线 `427ae65`，草稿 `76286c4`）上完成验收，之后已合入 `main`（合并提交 `3ecf216`）。`main` 已包含第 07、08、10 阶段。当前只支持已验证的 **Windows + DSH 0.2.2-rc.3 随附 CLI + web profile**。尚未发布。

**中文**　让 DeepSeek Harness 用本机 KinoLens 分析视频和音频，按时间点查转写、取关键帧。授权页面可选用 Edge / Chrome 桥接。

**English**　Analyze local video and audio in DeepSeek Harness with KinoLens. Search timestamped transcripts and inspect frames. An optional Edge or Chrome bridge handles authorized video pages.

## 从安装到第一次使用

关闭待更新的 web 实例，在 PowerShell 中用可信本地包安装。若从完整源码构建，先在仓库根目录执行 `npm.cmd pack --ignore-scripts`，把生成的 tgz 移到分发目录。下面假设当前目录已有该包。

```powershell
$dsh = 'H:\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd'
& $dsh plugin --profile web add "$PWD\kinolens-dsh-0.2.1.tgz" --offline
```

1. **插件**　上面一条 add 即完成安装。启动或重启 web，向 Agent 说「用 kinolens 检查本地和浏览器能力，只报告状态，不下载模型」。Skill 在启动时生成诊断。安装命令本身不会发起模型对话。
2. **核心**　自动查找并运行 `mcp --check`。优先用 `KINOLENS_MCP_BIN`，其次 `KINOLENS_PYTHON`（均为绝对文件路径），再找 PATH、Windows 安装器的 venv、用户 bin 和 PATH 中的 Python。显式路径错误时先修复，避免换错环境。核心可用就跳过安装。确实缺失时，Agent 经允许在可信完整源码根目录用 Python 3.10+ 虚拟环境执行 `python -m pip install .`。也可复用 Windows `install.cmd`，它还会安装 Claude Skill，可能安装 CUDA 依赖。配置路径后重启 web。
3. **可选浏览器扩展**　默认 Edge，Chrome 需在配置和启动前统一设置 `$env:KINOLENS_BRIDGE_BROWSER='Chrome'`。已有桥接先检查。缺失时按[桥接说明](browser-bridge.md)运行 `kinolens-bridge Prepare`，由用户加载解压扩展、确认下载目录和当前用户注册，再运行 `kinolens-bridge Install`、`kinolens-bridge Check`。Check 时停止浏览器 MCP。成功后重启 web。缺桥接不阻断本地文件。
4. **首次模型准备**　发现工具无需模型。转写前复用已有模型和缓存。缺失时说明下载量和网络需求，获准后执行 `kinolens mcp --setup` 做设备探测、模型准备和试跑。
5. **授权**　按原 Skill 完成首次交互。同一安装环境的 `kinolens config show` 只读，`kinolens config offer` 会记录已提示，仅在 ask_user 为真时提问。确认后用 `kinolens config setup` 保存选择。安装、更新、检查均不重置偏好。未明确允许不得开启原片导出或把完整视频发往云端。

### 最小示例与维护

```powershell
& $dsh web --dump-config | Select-String kinolens
& $dsh web --no-open --host 127.0.0.1 --port 0
```

使用 web 输出的本机地址，勿分享登录令牌。让 Agent 调用 `mcp__kinolens__list_videos`，参数 `{"limit":1}`。空目录返回 `No processed videos in … yet. Call watch_video first.`。准备好模型后可说「用影镜分析 C:\Videos\demo.mp4，给我三个关键时间点」，对应 `mcp__kinolens__watch_video`，参数 `{"video":"C:\\Videos\\demo.mp4","mode":"lean"}`。替换为有权使用的实际文件。

```powershell
# 本地更新，替换为新包的绝对路径
& $dsh plugin --profile web add 'C:\Build Output\kinolens-dsh-NEW.tgz' --offline
# 卸载插件，保留核心、模型、扩展、偏好及用户媒体
& $dsh plugin --profile web remove kinolens-dsh
# 仅限未来 npm 发布并从 registry 安装的版本
# & $dsh plugin --profile web add kinolens-dsh
# & $dsh plugin --profile web update kinolens-dsh
```

本机 pnpm 的 remove 不接受 --offline。无需手动编辑 profile。Desktop 由 Electron 初始化和管理，未启动 Desktop。headless、acp、sdk、其他系统及其他 DSH 版本均未验收，不声明支持。

## 规范与实现

依据预先核实的规范笔记、[对应版本源码](https://github.com/deepseek-ai/deepseek-harness/tree/dsh-v0.2.2-rc.3)、[Skill 示例](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.2.2-rc.3/packages/experimental/skill-badge/src/index.ts) 与本机 CLI 帮助、实际服务接口。

- 根 `package.json` 声明 kinolens-dsh 0.2.1、ESM、exports、files、engines.dsh 和 dsh.bundle.patch。版本范围暂锁实测版。`dsh/cordis.patch.yml` 只插入一次插件。`dsh/manifest.json` 仅为内部 Skill 元数据。
- `dsh/index.js` 导出 apply(ctx)，注入 skills、mcpManager。registerProvider 提供 rank 600 的 bundled Skill，正文复用 `src/kinolens/skill/SKILL.md`，去掉 YAML 头，附启动诊断和 `dsh/skill-dsh-addendum.md`。核心缺失仍能读 Skill。
- `dsh/launcher.mjs` 负责探测。由 mcpManager.register 直接管理 stdio 子进程与销毁，不用 Electron 的 process.execPath 启动 Node。普通 MCP 名为 kinolens，浏览器 MCP 名为 kinolens-browser，追加 --browser。只检查对应浏览器目录的 config.json、com.kinolens.bridge.json、宿主文件及扩展来源匹配。文件齐备不能证明注册表、扩展在线或握手成功。浏览器实际可用性以 Check 和工具返回为准。
- npm pack 实查共 10 文件，约 17.5 kB。仅清单、补丁、两个 JS 模块、Skill 元数据及两份正文、README、LICENSE、NOTICE。无 Python 源码、模型、FFmpeg、扩展、测试素材、运行缓存、用户配置或凭据。

## 权限、隐私与依赖

插件在宿主权限下运行，读取环境、安装路径及桥接配置，启动本机检查和 MCP 子进程。只使用可信安装源和可执行文件。工具调用受宿主授权控制。本地分析读取指定媒体并写入分析输出。刷新或缓存到期可能清理结果。浏览器安装涉及当前用户 Native Messaging 注册，获准的页面分析会使用浏览器会话、网络和下载目录。模型下载、URL 处理也需要网络。返回的文件名、转写和图像可能进入 DSH 模型上下文。默认 cloud_video_policy=ask_first、allow_media_export=false。详见[隐私说明](privacy.md)。

插件与核心为 [MITNC-1.1](../LICENSE)，保留[上游 MIT 许可与第三方声明](../THIRD_PARTY_NOTICES.md)及[第三方声明](../NOTICE)。插件仅用 Node 内置模块。核心单独安装 mcp、faster-whisper、imageio-ffmpeg、Pillow、av、yt-dlp 和 Windows pywin32，版本见 [pyproject.toml](../pyproject.toml)。FFmpeg、模型、可选 CUDA 和 Vulkan 后端各自适用其许可，分发二进制前单独复核。

## 验收记录

**真机**　Windows，指定 dsh.cmd 0.2.2-rc.3，pnpm 11.28.5。新建临时 DSH_HOME、HOME、USERPROFILE、APPDATA、LOCALAPPDATA、缓存及临时目录。临时 Python 3.13.14 venv 安装项目依赖（mcp 2.4.1），通过 .pth 指向本 worktree 的 src。指定 KINOLENS_PYTHON。web 只监听回环随机端口，未打开浏览器、未登录。隔离 profile 内另装临时观察插件，从真实宿主读取 skills.get、mcpManager.list、tools.get，调用注册工具的 execute；未经过模型决策或 UI 授权流程。

| 项目 | 观察结果 |
| --- | --- |
| 本地 tgz 安装 | add 成功，dependencies 和 dsh.profile.bundles 均有记录，dump-config 出现插件 |
| Skill 与缺桥接 | 读到 kinolens 正文及启动检查。仅有偏好文件时明确报告 Edge 缺 com.kinolens.bridge.json，未注册浏览器服务 |
| MCP | connected，6 个工具。watch_video、list_videos、get_transcript、search_transcript、get_frames、get_frame_at 均可发现 |
| 只读调用 | list_videos(limit=1) 经 DSH MCP 客户端返回隔离输出目录为空，未调用媒体分析 |
| 缺核心路径 | 指定不存在的解释器，Skill 提示 KINOLENS_PYTHON 需要有效绝对文件路径，服务和工具为空 |
| 重装 | 用 config setup 写入临时 ttl=9、cloud_video_policy=never、allow_media_export=false。换包 add、remove 后再 add，配置 SHA-256 全程相同，重新连接并成功调用 list_videos |
| 卸载 | remove 后依赖、bundle、模块链接和 dump-config 条目消失。重启 web 未找到 Skill、服务或工具。移除观察插件后仅剩两个内置 bundle。测试进程和临时目录清理，未手动清除日常缓存 |

**自动化与模拟**　`npm test` 4/4，通过清单检查、模拟宿主缺核心、路径优先级、临时 Edge/Chrome 文件及错误来源检查。合成文件仅验证分支。`python -m pytest -q tests/test_version_sync.py` 4/4。

**未验证**　真实浏览器和在线握手、带模型的聊天轮次、完整视频分析、首次模型下载、导出与云端发送、远程安装和 registry 更新。没有以普通 KinoLens 演示图充当 DSH 截图。

## 分发与合入待办

建议 Topics（未设置）为 `dsh-plugin`、`deepseek-harness`、`mcp`、`video-analysis`、`whisper`、`agent-skill`、`keyframes`。建议类别 Tools & Capabilities / tools。

[社区收录页](https://dsh-plugin.org/submit) 为非官方渠道。本轮仅准备材料。

- [x] 根 package.json、版本、描述、apply 入口、许可、兼容范围、README 本地命令、权限和示例输出。
- [ ] 07 已合入 `main`：同步首次交互配置逻辑、首次提示与已有偏好迁移，检查模型目录复用。
- [ ] 08、10 已合入 `main`：在合并后的 `main` 上做最终兼容性复测，覆盖本地分析、浏览器任务（含 `media_mode` / `quality`、平台字幕与共享 Broker）、模型、偏好、重装及卸载。
- [ ] 截取真实 web 插件与工具列表、本地时间戳和关键帧、缺桥接提示、授权浏览器任务结果。打码本机路径、账号、令牌及私人媒体。
- [ ] 维护者确认公开提交与包名，复验固定提交安装并更新 README。另行决定是否加入链接到社区站的收录授权声明、设置 Topic 和提交申请。Hub 还需匹配的 npm 包。未发版、未推送、未申请。

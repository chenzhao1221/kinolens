
## DeepSeek Harness (DSH) 安装与能力分层

在 DeepSeek Harness 中安装 `kinolens-dsh` 插件后，请严格区分以下 5 个独立阶段，**不要重复安装用户已可用的环境**：

1. **DSH 插件安装**（已完成）：`dsh plugin --profile web add github:chenzhao1221/kinolens`（或 npm 发布后 `dsh plugin --profile web add kinolens-dsh`）。仅挂载启动器与 Agent Skill，不包含模型、FFmpeg、扩展运行缓存或用户凭证。
2. **核心程序安装**：先检测本机是否已有 `kinolens-mcp` 或 `python -m kinolens`。已有则直接复用（可通过 `KINOLENS_MCP_BIN` 或 `KINOLENS_PYTHON` 指定），无需重装；缺失时引导或执行 `install.cmd`（Windows）或 `pip install git+https://github.com/chenzhao1221/kinolens.git`。
3. **浏览器扩展安装（可选，仅 Windows Edge / Chrome）**：用于需要浏览器登录态的视频页面。缺失浏览器桥接时明确告知缺失项（`kinolens-bridge Prepare` → 加载扩展 → `Install` → `Check`），**不影响本地视频与普通 MCP 的正常使用**。
4. **首次模型准备**：运行 `kinolens mcp --setup` 检查或下载本地 Whisper 模型；若本机已有缓存模型（如 `HF_HOME`、`KINOLENS_VULKAN_MODELS`），直接复用，不重复下载。
5. **用户授权与偏好配置**：运行 `kinolens config offer` 与 `kinolens config setup` 完成首次偏好确认。始终保留用户已有缓存、云端策略和原片导出偏好；**未经用户明确允许，绝不自动开启原片导出，也绝不自动向云端发送完整视频**。

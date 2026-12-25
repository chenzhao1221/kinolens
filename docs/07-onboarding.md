# KinoLens 第 07 阶段：首次安装与配置体验实现记录

本阶段目标：降低首次安装成本，改善配置体验与自检可靠性，不重构媒体下载、字幕、HLS、双轨处理或插件分发。基线 commit 为 `427ae65`。

## 1. 实现概要

### 1.1 Vulkan 量化模型与 `auto` 策略

- `src/kinolens/vulkan/download.py`
  - 模型目录新增 `large-v3-turbo-q5_0` → `ggml-large-v3-turbo-q5_0.bin`。
  - `canonical_name()` 改为精确表匹配 + 显式别名（`turbo`、`large`、`large-v3-turbo-q5-0`），删除“下划线转连字符 + 子串匹配”逻辑，避免量化版被误判为完整版 `large-v3-turbo`。
  - `AUTO_PREFERENCE = (large-v3-turbo, large-v3-turbo-q5_0, medium, small, base, tiny)`：`auto` 优先复用已有完整版，其次量化版，再按原兼容顺序复用其他已有模型；`DEFAULT_AUTO_MODEL = large-v3-turbo-q5_0` 作为无任何本地模型时的默认下载。
  - 新增 `auto_model_preview()`、`describe_auto_model()`、`verify_model_file()`；下载保留 `.part` + HTTP Range 断点续传，完成前按官方 HuggingFace `ggerganov/whisper.cpp` 元数据校验精确字节数与 SHA-256，校验失败删除损坏分片并报错。
  - 官方元数据（来自 `https://huggingface.co/api/models/ggerganov/whisper.cpp/tree/main` 的 LFS 字段）：
    - `ggml-large-v3-turbo-q5_0.bin`：574,041,195 字节，SHA-256 `394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2`
    - `ggml-large-v3-turbo.bin`：1,624,555,275 字节，SHA-256 `1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69`
    - 其余目录模型的官方大小与 SHA-256 也一并收录在 `MODEL_SIZE_BYTES` / `MODEL_SHA256`。
- `src/kinolens/vulkan/backend.py`：`auto` 无本地模型时下载 `large-v3-turbo-q5_0`；显式模型名原样服从；错误提示补充 `kinolens config set --vulkan-bin-dir`；`__main__` 默认自检展示实际 `auto` 模型。
- `src/kinolens/models.py`：新增 `VULKAN_MODEL_SIZES`、`VULKAN_ONLY_MODELS`、`DEFAULT_VULKAN_AUTO_MODEL`、`ALL_MODEL_NAMES`、`is_vulkan_only()`；`MODEL_SIZES` / `resolve_model("auto")` 保持 CPU/CUDA faster-whisper 行为不变；量化模型在 faster-whisper 路径给出明确错误。
- `src/kinolens/asr.py`：faster-whisper 路径拒绝仅限 Vulkan 的量化模型，不影响 CPU/CUDA 的 `auto` 选择。
- `src/kinolens/mcp_server.py`：`watch_video` 的 `model` 参数加入 `large-v3-turbo-q5_0` 并更新说明与缓存提示；`mcp --setup` 的模型显示、缓存大小提示与 `--model` 可选值一致；`auto` + Vulkan 的提示按实际复用/默认模型计算。
- `src/kinolens/cli.py`：`--model` 帮助列出 `large-v3-turbo-q5_0` 并说明 Vulkan 无已有模型时默认下载量化版。
- `README.md`、`llms-install.md` 同步默认模型与配置说明。

### 1.2 自定义 Vulkan 资源目录

- `src/kinolens/bridge/policy.py`：`Config` 新增 `vulkan_models_dir`、`vulkan_bin_dir` 字段（缺省空字符串，旧配置兼容）；校验为 Windows 绝对本地路径，支持中文和空格，拒绝相对路径、UNC、`..` 与非法字符；不创建、不移动、不删除、不覆盖已有文件。
- `src/kinolens/bridge/preferences.py`：配置项、`setup`/`set` 参数新增 `--vulkan-models-dir` / `--vulkan-bin-dir`；`show`/`reset` 纳入；`set` 即可修改，无需重新安装项目；不触发浏览器 MCP 重启提示。
- `src/kinolens/vulkan/paths.py`：解析优先级为**显式环境变量（保留 `KINOLENS_VULKAN_*`、`YUYING_VK_*`、`WHISPER_VK_MODELS` 等旧别名）> 用户配置（当前浏览器配置 `config.json` 只读解析）> 默认目录 `~/.kinolens-vulkan`**。`KINOLENS_VULKAN_HOME` 的隔离语义保持。已有 `whisper-cli.exe`、`ggml-*.bin` 直接引用原路径；模型下载/二进制解压/ICD 复制目标也走同一路径函数。
- CLI、MCP、浏览器桥接索引子进程（继承环境与配置）、`Bridge.ps1 Check` 的 ASR 就绪探测、`mcp --setup` 和 `config offer` 检测共用这套路径函数。未配置时完全兼容旧版默认目录。
- `llms-install.md` 增加安装 Agent 优先检测并复用现有随机资源的步骤与命令。

### 1.3 结构化首次配置（`kinolens config offer`）

- 保留原有平铺字段与核心七项（理解方式、工作区、原片缓存期限、分析结果缓存期限、缓存容量、原片导出权限、云端视频理解授权）。新增字段：
  - `offer_schema = 1`
  - `questions`：每项含 `id`、`type`（`single_choice` / `path` / `integer` / `boolean`）、`prompt`、`description`、`default`、`current`、`options`（每项含 `value`/`label`/`description`/`default`/`selected`）、`allow_custom`、`custom_input`（路径/整数类型、范围、单位、中文与空格支持等）、`cli_flag`、`sensitive`、`unit`。
  - `defaults`：全部偏好默认值；`display`：与写入分离的只读展示视图；`resource_detection`：Vulkan 资源自动探测结果。
- 资源目录问题 `vulkan_bin_dir` / `vulkan_models_dir` 仅在 `needs_bin_dir` / `needs_models_dir` 为真时加入 `questions`；自动发现成功时只展示 `discovered_bin_dir`、`whisper_cli`、`discovered_models_dir`、`models`、`auto_model`，不再追问。
- `offer` 仍只记录 `setup_prompted`，`setup` 才写 `setup_complete`；新增 `kinolens config offer --reopen` 用于取消/中断后主动重新进入（不标记完成）。问题构造和展示是独立纯逻辑，写入仍集中在 `configure()`；未开发 GUI、未引入新框架/依赖。
- `src/kinolens/skill/SKILL.md` 与 `llms-install.md` 更新为：支持原生交互式提问卡片的 Agent 优先使用原生组件，不支持时回退到集中式纯文本选项；提供全部默认选项；支持一句自然语言一次修改多个配置；未明确授权的敏感权限（尤其 `allow_media_export`）不得自动开启；不反复询问已提示/已完成配置；取消或中断可用 `--reopen` 再次进入；展示与写入解耦。

### 1.4 `BRIDGE_BUSY` 自检改进

- `src/kinolens/bridge/ipc.py`
  - `listen()` 不再捕获所有异常返回 `BRIDGE_BUSY`；`_classify_create_error()` 按 WinError + 管道存在性区分：已有繁忙/占用实例 → `BRIDGE_BUSY`；无现有管道的访问拒绝 → `BRIDGE_PERMISSION`；其他异常（含无 winerror 的未知异常）→ `BRIDGE_PIPE_ERROR`。
  - 每个 `Link` 创建与主管道相同“当前用户 DACL + `FILE_FLAG_FIRST_PIPE_INSTANCE` + `PIPE_REJECT_REMOTE_CLIENTS`”的只读状态侧通道 `<主管道>.status`；完整 HELLO/PING/PONG 握手通过后 `Link.online` 置位，状态响应中的 `online` 直接取自该事件，**不把管道占用等同于握手成功**。
  - `probe_status(extension, timeout_ms)` 校验状态管道所有者 SID 为当前用户，再查询并返回 `online` / `offline` / `unconfirmed` / `permission` / `error`；不触碰主通道，不终止任何已有进程。
- `src/kinolens/bridge/tools.py`：`serve(check=True)` 遇到 `BRIDGE_BUSY` 时调用 `probe_status`：
  - 已有实例且 `online=True`、扩展匹配 → 打印 `PING/PONG OK (existing MCP instance pid ... already verified online)` 并退出 0，解决 WorkBuddy 自动启动 MCP 后 `Bridge.ps1 Check` 误报安装失败的问题。
  - 已有实例但 `offline` / 无状态通道 / 超时 / 扩展不匹配 → `BRIDGE_BUSY`，退出 1。
  - 权限错误 → `BRIDGE_PERMISSION`；其他异常 → `BRIDGE_PIPE_ERROR`。
- `src/kinolens/bridge/policy.py`：新增 `BRIDGE_PERMISSION`、`BRIDGE_PIPE_ERROR` 公开错误码并更新 `BRIDGE_BUSY` 文案。

## 2. RX 7700 XT 完整版与量化版实测

测试环境：Windows 11，AMD Radeon RX 7700 XT（AMD proprietary driver，`Vulkan`，现有 `whisper-cli.exe` + 固定 ICD），音频 `test-media/test_zh_small.mp4`（24.0 s 中文 TTS，16 kHz WAV），`-t 8 -l zh --prompt "以下是普通话的句子，用简体中文书写。"`。模型下载到仓库外的临时目录 `H:\Work\kinolens-bench-tmp`（未写入日常目录，完成后清理），每个模型连续运行 3 次。显存为 Windows `GPU Process Memory(pid_*)\Dedicated Usage` 计数器在进程运行期间的采样峰值（可能因采样间隔略低于理论瞬时峰值）；时间为进程墙钟与 whisper.cpp 自报 `total time`。

| 模型 | 文件大小（官方校验） | 3 次墙钟 (s) | 墙钟中位数 | 3 次 whisper total (ms) | total 中位数 | 模型加载中位数 | 显存采样峰值 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `large-v3-turbo`（完整版 f16） | 1,624,555,275 B（1549.3 MiB） | 7.539 / 6.977 / 7.001 | 7.001 s | 6635.35 / 5944.93 / 5887.36 | 5944.93 ms | 1052.88 ms | 1,778,450,432 B（约 1696.1 MiB） |
| `large-v3-turbo-q5_0`（量化版） | 574,041,195 B（547.4 MiB） | 4.677 / 4.709 / 4.707 | 4.707 s | 3864.11 / 3874.44 / 4121.77 | 3874.44 ms | 446.85 ms | 725,778,432 B（约 692.2 MiB） |

结论（仅代表该样本与设备，不代表所有视频/语言的精度关系）：

- 量化版墙钟中位数约快 **1.49 倍**（减少约 32.8%），whisper 自报推理时间约快 **1.53 倍**（减少约 34.8%），模型加载约快 2.36 倍。
- 量化版显存采样峰值约为完整版的 **0.41 倍**（减少约 1003.9 MiB，约 59.2%），模型文件约小 64.7%。
- 中文转写：两者均为 5 段，3 次运行各自输出完全一致；全文 80 字，仅 1 处用字差异：“课劳**德**” vs “课劳**得**”（字符相似度 79/80 = 98.75%）。时间戳存在小幅差异：第 2/3/4 段起点完整版为 4.36 / 9.80 / 12.76 s，量化版为 4.40 / 10.04 / 12.78 s。
- **不得预设量化版与完整版精度完全一致**：本样本两者非常接近，但量化会引入数值近似，其他语种、噪声或长音频上的差异本阶段未做系统性 WER 评测。

## 3. 测试与自检结果

- Python：`\.venv\Scripts\python.exe -m pytest -q -m "not net and not asr" --tb=short` → **288 passed, 5 skipped, 3 deselected**（日志中 `asr` / `net` 用例按惯例跳过/反选）。
  - 新增/扩展覆盖：精确 `canonical_name` 防误差分、`auto` 复用与默认量化下载、显式模型、下载 SHA/大小校验、路径优先级（中文/空格/旧别名/配置/环境）、配置兼容与原子校验、结构化 `offer` 与自动发现跳过资源问题、`--reopen`、`BRIDGE_BUSY`/`BRIDGE_PERMISSION`/`BRIDGE_PIPE_ERROR` 分类、状态通道仅握手后返回在线、`Check` 在已有在线/未确认/权限/系统异常各分支。
- Node：`node --test tests/sniffer.test.mjs tests/extension.test.mjs` → **27 pass, 0 fail**。
- PowerShell：`Bridge.ps1` AST 语法检查 `PARSE_ERRORS=0`；`tests/test_bridge_ps1.py` → **10 passed**（其中兼容中文 Windows PowerShell 5.1 本地化错误码页解码的既有测试断言已加固）。
- 只读真实环境自检：
  - `python -m kinolens.vulkan.backend` 正常输出 whisper-cli、模型目录、ICD 与当前 `auto model: small (...)`，未修改日常目录。
  - `python -m kinolens.mcp_server --check` 正常输出 `kinolens-mcp 0.2.1 ok (...)`。
  - `scripts/Bridge.ps1 Check` 在本次执行时返回 `BRIDGE_BUSY ... Missing: Edge handshake`：本机日常环境 `H:\WorkBuddyData\kinolens` 已有多个旧版 `kinolens-mcp.exe --browser` 进程占用当前用户 Edge 主桥接管道，且旧进程没有本阶段新增的状态侧通道，因此被正确归类为“已有实例但无法确认浏览器连接”。按红线未强制结束这些进程；新版本“已有实例在线直接通过”的路径由真实命名管道集成测试（`tests/test_bridge_ipc.py`）验证，待旧实例正常重启后 `Check` 即可通过。
- 下载实测：通过 `kinolens.vulkan.backend --install-model large-v3-turbo-q5_0` 与 `--install-model large-v3-turbo` 下载到临时目录均成功，并输出“已完成官方大小与 SHA-256 完整性校验”。

## 4. 兼容性与遗留问题

### 兼容性

- 旧 `config.json` 无 `vulkan_models_dir` / `vulkan_bin_dir` 时默认空值并按旧默认目录/环境变量工作；旧环境变量 `KINOLENS_VULKAN_HOME`、`KINOLENS_VULKAN_BIN`、`KINOLENS_VULKAN_MODELS`、`YUYING_VK_*`、`WHISPER_VK_MODELS`、`WHISPER_VK_HOME` 保留，且显式环境变量优先于用户配置。
- `config offer` 保留全部旧平铺字段与 `ask_user` 行为；已有提示/完成标记逻辑兼容。
- CPU / CUDA 的 faster-whisper `resolve_model("auto")`（CUDA `large-v3-turbo`、CPU `small`）与 `models.MODEL_SIZES` 旧目录集合保持不变；仅显式传入量化 GGML 模型到 CPU/CUDA 时明确报错。
- 桥接主协议消息、DACL、用户隔离、域名白名单和媒体处理流程未改动。

### 遗留问题与下一阶段注意事项

1. **旧版已运行 MCP 进程无状态通道**：升级后若用户机器上仍有旧版浏览器 MCP 实例占用管道，`Check` 会报 `BRIDGE_BUSY`（应提示用户正常重启旧实例，而不是强杀）。后续可考虑给旧协议增加只读兼容探测或版本信息，但必须保持用户隔离、不得伪造握手成功。
2. **真实环境 `Bridge.ps1 Check` 未能完整通过**：受本机已有日常运行实例占用影响（见第 3 节），未执行 Install/Uninstall，也未强杀进程；需在日常客户端正常重启 KinoLens MCP 后复验。
3. **量化模型精度评测有限**：仅在一个 24 s 中文 TTS 样本上对比，未覆盖英文、方言、噪声、长音频与多说话人；后续如调整默认模型策略，建议扩充评测集并记录 WER/CER。
4. **显存采样精度**：Windows 性能计数器按约 120 ms 轮询，峰值可能略低于瞬时峰值；若需要精确值可在下一阶段引入更细粒度采样或驱动层指标。
5. **`auto` 模型选择预览与真实下载路径**：当前 `auto` 在同目录存在多个模型时按固定优先级选择，已存在但损坏的本地模型不会在发现阶段做全量哈希（避免每次启动扫描 GB 级文件）；只有下载写入后会做大小/SHA-256 校验。
6. **路径配置属于当前浏览器配置**：Edge 与 Chrome 各自保留独立 `config.json`；切换浏览器时仍需设置 `KINOLENS_BRIDGE_BROWSER=Chrome` 并单独配置对应目录。
7. **后续改动建议**：保持 `auto_model_preview()` / `describe_auto_model()` 作为默认模型单一来源，任何新增模型或默认策略同步更新 `MODEL_FILES`、`Vulkan` 提示、MCP 参数、CLI 帮助、文档与测试；修改桥接错误分类时先用 `ipc._classify_create_error` 单元测试覆盖 WinError/存在性组合。

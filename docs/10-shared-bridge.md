# 第 10 阶段：多客户端共享本地 Broker 桥接架构

## 1. 目标与架构边界

本阶段允许同一 Windows 用户下的多个 Agent 客户端（如 WorkBuddy、Codex、Claude Code、DSH 等）同时运行各自的 stdio MCP 进程（`kinolens-browser` / `python -m kinolens.mcp_server --browser`），并共享同一套 KinoLens 浏览器桥接与本地分析能力，无需用户手动启动后台服务或开放端口。

### 1.1 架构分层与模块职责

~~~text
  Agent A (stdio MCP) ──┐
  Agent B (stdio MCP) ──┼── Windows Named Pipe (.client, 当前用户 SID DACL)
  Agent C (stdio MCP) ──┘           │
                                    ▼
                     Shared Local Broker (broker.py)
               [会话隔离 / 订阅计数 / 帧租约 / 空闲生命周期]
                        │                       │
                        ▼                       ▼
              Link (ipc.py)               Manager (jobs.py)
         [主管道 + 状态管道]       [串行队列 / 缓存匹配 / 磁盘恢复 / 媒体引擎]
                │
                ▼
         Native Host ◄──► Edge / Chrome 扩展 (仍为单页串行采集)
~~~

- **Broker (`src/kinolens/bridge/broker.py`)**：只负责客户端会话管理、任务去重与订阅引用计数、帧读取租约和空闲生命周期，不堆积媒体嗅探、下载或转写实现。
- **媒体采集 (`Link` / `native_host.py` / `extension/`)** 与 **本地分析引擎 (`Manager` / `media.py` / `frames` / ASR)** 保持原有模块独立性。
- **纯本地 Named Pipe**：保留现有浏览器主管道（`address()`）与只读状态管道（`status_address()`），新增独立客户端 RPC 管道（`address() + ".client"`），沿用当前 Windows 用户 SID DACL 与 `PIPE_REJECT_REMOTE_CLIENTS`，不开放 TCP/HTTP 端口，不引入外部中间件或系统服务。
- **Edge 与 Chrome 严格隔离**：Chrome 实例继续使用 `.chrome` 管道后缀和独立配置/工作区（`jobs-chrome`）。

## 2. 自动启动与生命周期

1. **按需自动拉起**：MCP 客户端启动时先尝试连接已有 Broker 的 `.client` 管道；未发现可用实例时自动在后台启动 Broker。
2. **多客户端冷启动防并发竞争**：
   - 客户端冷启动阶段使用当前用户 SID 保护的按管道命名互斥量（`Local\com.kinolens.broker.start.<hash>`）协调拉起；
   - Broker 服务端在主管道与首个 `.client` 管道实例上同时使用 `FILE_FLAG_FIRST_PIPE_INSTANCE`，内核级保证同用户同浏览器最多存在一个有效 Broker 实例。
3. **脱离父进程存活（Windows 实测验证）**：
   - Broker 通过 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`（优先叠加 `CREATE_BREAKAWAY_FROM_JOB`，受限 Job Object 下自动安全降级）+ `STARTF_USESHOWWINDOW/SW_HIDE` + `stdin/stdout/stderr=DEVNULL, close_fds=True` 启动。
   - **不弹任何 CMD/控制台窗口**，且首个拉起 Broker 的 MCP 客户端退出并关闭 stdio 后，Broker 继续存活服务其他客户端。
4. **单客户端退出不影响全局**：单个 MCP 客户端退出仅关闭自身会话连接，不关闭 `Manager`。
5. **空闲自动退出**：当已连接客户端数为 0 且无排队/运行中任务时，Broker 在空闲超时后自动优雅退出（默认 **300 秒 / 5 分钟**，可通过环境变量 `KINOLENS_BROKER_IDLE_SECONDS` 调整以便测试或定制）。
6. **异常恢复与缓存恢复**：
   - 浏览器关闭/重启或 Native Host 断开时复用既有 `Link` 重连机制，无无限重启循环；
   - Broker 异常退出后，客户端在后续调用时自动重新拉起新 Broker，并从磁盘 `ready.json` 恢复既有分析缓存。

## 3. 多客户端任务语义与缓存匹配

### 3.1 会话隔离与防盲猜 `job_id`

- 每个客户端连接分配独立 `session_id`，维护自身的 `authorized_jobs` 集合（仅当该会话调用 `watch_video` 获取或命中缓存时绑定）。
- `get_job_status`、`get_transcript`、`get_frames`、`cancel_job`、`export_media` 均校验 `job_id in session.authorized_jobs`；未授权或猜测的 `job_id` 统一返回 `JOB_EXPIRED`，不泄露其他会话的任务存在性。
- 单个 MCP 客户端重启后，只需再次调用 `watch_video(url)` 命中兼容缓存即可重新获得权限，不会重复下载或转写。

### 3.2 共享任务订阅、排队与取消

- 保留单浏览器串行采集策略；不同视频按 FIFO 公平排队，`get_job_status` 补充返回 `queue_position`（排队时为 1-based 位次，运行中为 0，终态为 `null`）与 `queued_count`。
- 多个客户端请求同一兼容任务时共享同一底层 `job_id`，各自持有独立订阅关系：
  - 客户端 A 调用 `cancel_job` 仅解除 A 的订阅，不影响客户端 B；
  - 仅当所有订阅者均取消或断开时，才取消底层 `Manager` 任务；
  - 客户端异常崩溃/断连时，Broker 自动清理其会话、释放其帧租约，并仅取消失去全部订阅者的未完成任务。

### 3.3 `media_mode` 与 `quality` 缓存匹配修复

`Manager.watch()` 按实际媒体分辨率（短边 `min(width, height)`）与资源可用性判定缓存是否满足请求：

- **向下兼容**：高清可用缓存直接满足低清与 `text_only` 请求（如 1080p 满足 360p / standard / ocr / text_only）。
- **向上升级不浪费、不中断**：
  - `text_only`（`media_state="not_fetched"`）或低清缓存（如 360p）不会误命中 `full` 或更高清晰度（如 `ocr`/720p/1080p）请求；
  - 升级任务自动复用已有已校验转写，**0 次重复 ASR**（B 站升级优先 `video_only` 跳过音轨重下）；
  - 当客户端 A 正在执行低规格任务（如 `text_only` 或 360p）而客户端 B 并发请求高规格（`full` 或 1080p）时，**不中断 A 的在途任务**，B 在串行队列中平滑排队并在运行阶段自动复用 A 产出的转写。
- **严格隔离作品边界与过期原片**：不同 B 站分P、CID 不复用；已过期原片（`media_state="expired"`）不能满足显式 `full`/`quality`/`refresh_media=true` 请求，也不能直接抽取未缓存帧。

### 3.4 受控本地 JPEG 传输与防清理竞争

- 维持 `MAX_MESSAGE = 900_000` 字节 IPC 上限不变，**不在 IPC 中传输 JPEG 字节或 Base64**。
- Broker 在 `get_frames` 时提取/复用缓存目录内的帧文件，为该任务授予短期读取租约（`acquire_read_lease`），仅通过 IPC 返回 `metadata + cache_key + lease_id`（实测 10 张 1280px 高清帧 IPC 载荷 < 10 KB）。
- 客户端严格校验 `cache_key` 正则（`FRAME`）、目录所有权（`owned`）与路径安全（`media.safe`），直接读取本地 JPEG 返回 MCP `Image`，并在 `finally` 中调用 `release_lease`。
- `Manager.sweep()` 在任务存在活跃 `readers` 或未过期 `leases` 时跳过清理，避免“返回缓存键后文件即被回收”的竞争。

## 4. 配置、协议兼容与旧版冲突诊断

- **握手校验**：客户端 `HELLO` 携带 `BROKER_PROTOCOL_VERSION = 1` 与 `config_fingerprint`（包含 `browser`、`extension`、`workspace`、`downloads`、`allow_media_export`、`ttl`、`media_ttl`、`limit`、`capacity`、`chunk`）。
  - 协议不匹配返回 `BROKER_PROTOCOL_MISMATCH`；
  - 配置不匹配返回 `BROKER_CONFIG_MISMATCH`，提示关闭当前连接等待 Broker 空闲退出或重启后生效。
- **原片导出**：`export_media` 继续默认关闭，执行前重新校验会话权限与实时 `Config.load()`，禁止客户端传入任意内部路径作为任务源。
- **`Bridge.ps1 Check` / `--browser --check` 升级**：
  - 明确区分并输出：Broker 是否运行、协议是否兼容、Native Host 是否连接、扩展是否在线、当前客户端数、运行中与排队中任务数；
  - 检测到旧版独占式 MCP 占用主管道（无 Broker 协议元数据）时，明确报告 `BRIDGE_LEGACY_CONFLICT` 与升级指引，**绝不自动强杀已有进程**，也不将旧版独占实例误判为可共享 Broker。

## 5. 自动化验收与回归测试结果

全部 15 项验收场景已通过隔离测试（独立临时配置 `KINOLENS_BRIDGE_CONFIG` 与独立 Named Pipe 后缀 `KINOLENS_BRIDGE_PIPE_SUFFIX`，未触碰 `H:\WorkBuddyData\kinolens` 与日常 Edge）：

| 验收项 | 覆盖测试 | 结果 |
| --- | --- | --- |
| 1. 两独立 MCP 进程同时启动成功 | `tests/test_phase10_shared_broker.py::test_scenarios_1_2_6_multiprocess_cold_start_and_detached_survival` | 通过 |
| 2. 5 客户端同时冷启动仅产生 1 个 Broker | 同上（5 个并发子进程实测返回同一 `broker_pid`） | 通过 |
| 3. 两客户端提交同一视频仅执行 1 次采集 | `test_scenarios_3_4_5_7_sharing_queueing_cancel_and_disconnect` | 通过 |
| 4. 两客户端提交不同视频正常排队与位次反馈 | 同上（`queue_position=1, queued_count=1`） | 通过 |
| 5. A 取消共享任务不影响 B；盲猜 `job_id` 被拒 | 同上 | 通过 |
| 6. 首个启动 Broker 的客户端退出且关闭 stdio 后 Broker 仍存活 | `test_scenarios_1_2_6_multiprocess_cold_start_and_detached_survival`（Windows 真机进程存活验证） | 通过 |
| 7. 客户端异常退出后释放会话与孤儿任务 | `test_scenarios_3_4_5_7_sharing_queueing_cancel_and_disconnect` | 通过 |
| 8. Broker 异常终止后自动重建并恢复磁盘缓存 | `test_scenarios_8_and_14_broker_crash_recovery_and_idle_exit` | 通过 |
| 9. 浏览器 / Native Host 断开后重新建立连接 | `test_scenario_9_browser_reconnect_without_restart_loop` | 通过 |
| 10. 多客户端并发读取逐字稿与关键帧 | `test_scenarios_10_and_11_concurrent_frames_ipc_cap_and_sweep_race` | 通过 |
| 11. 大图/多图传输远低于 900 KB 上限 + 清理竞争租约保护 | 同上（10 张 1280px 帧 IPC 载荷 < 10 KB，租约期间 `sweep()` 不删文件） | 通过 |
| 12. `media_mode` / `quality` 完整缓存兼容矩阵 | `test_scenario_12_cache_compatibility_matrix` | 通过 |
| 13. 旧版独占实例冲突诊断 + 协议/配置不匹配 | `test_scenario_13_legacy_conflict_and_mismatch_diagnostics` | 通过 |
| 14. 空闲自动退出及再次自动启动 | `test_scenarios_8_and_14_broker_crash_recovery_and_idle_exit` | 通过 |
| 15. 07/08 全量回归 + 导出会话隔离 + Chrome/Edge 管道隔离 | Node 33/33 + Python 离线全量回归 + `test_export_media_session_isolation_and_browser_pipe_isolation` | 通过 |

## 6. 升级与回滚方式

- **升级**：
  1. 停止当前占用主桥接管道的旧版 MCP 客户端（或等待其退出）；
  2. 同步新版本代码并运行 `.\scripts\Bridge.ps1 Check` 确认状态正常；
  3. 后续各 Agent 客户端正常按既有 stdio MCP 配置启动即可自动共享 Broker，无需修改客户端命令或手动启停服务。
- **回滚**：
  - 仅需将本地分支切回第 08 阶段基线提交 `f04db56` 并重启各 MCP 客户端（旧版 `ready.json` 与新版向后兼容，可无损回滚）。

## 7. 已知限制与待完成真机站点验收

- **已知限制**：
  - 本阶段仅支持同一 Windows 用户下的多 Agent 协作，不涉及跨用户或跨主机访问；
  - 单个 MCP 客户端重启后需重新调用 `watch_video(url)` 获取会话内 `job_id` 授权（命中兼容缓存时不重复下载/转写）；
  - 浏览器采集仍保持单任务页串行策略，不同视频按队列顺序执行。
- **待验收项（真实站点浏览器端到端）**：
  - 本机只读核验显示 Chrome 独立桥接（`~/.kinolens-bridge/chrome/config.json`）尚未配置，且按约定未修改或中断日常运行中的 Edge（`H:\WorkBuddyData\kinolens`）环境。
  - 待后续同步到运行态并刷新扩展后，按以下清单补跑真实站点验收（含第 08 阶段遗留项）：
    - [ ] B 站有字幕作品：`media_mode="text_only"` 命中平台字幕直出（0 媒体下载、0 ASR）
    - [ ] B 站无字幕作品：`media_mode="text_only"` 回退仅音轨下载与转写
    - [ ] 延迟补拉视频：同一作品随后 `watch_video(url, refresh_media=true)` 按需拉取视频并跳过重转写，取帧正常
    - [ ] B 站多清晰度升级：360p 升级 1080p/ocr 复用文字且不中断并发任务
    - [ ] 抖音作品页/短链及公网 HLS 演示页有界并发拉取
    - [ ] 多 Agent（如 WorkBuddy + Codex）同时通过共享 Broker 并发调用 `Bridge.ps1 Check` 与工具验证

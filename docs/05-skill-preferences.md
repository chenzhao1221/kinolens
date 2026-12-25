# 阅影 05 · 首次配置、自然语言偏好与原片权限

[安装指南](../llms-install.md) · [Skill](../src/yueying/skill/SKILL.md) · [浏览器手册](browser-bridge.md)

## 1. 首次安装对话示例

以下模拟 Agent 已完成浏览器环境检测后的第一条回复。示例使用本机 `config show` 只读核对的路径和默认值。实际安装时使用当前用户的命令输出。

> **Agent**　阅影已安装，浏览器桥接检查通过。下面五项可以一次选好。
>
> 1. 理解方式默认 **auto 智能选择**。也可以选 **local 本地转写加按需抽帧**，或 **native 优先用宿主原生视频能力**。
> 2. 工作区在 `%USERPROFILE%\.yueying-bridge\cache`，可改到其他本地目录。
> 3. 浏览器原片保留 **30 分钟**，分析结果保留 **30 天**，工作区上限 **20 GiB**。
> 4. 原片导出默认关闭。开启后也只在你明确要求时保存那一份。
> 5. 默认首次发送完整视频到云端前询问。可以选始终允许、每次询问、始终禁止。发送会把完整视频传给服务商，也可能消耗额度。
>
> 回复“全部默认”或一句话说出想改的几项即可。没提的保持上面的值。

**演练 A**

> **用户**　全部默认。
>
> **Agent**　已保存。理解方式为 auto，工作区仍在 `%USERPROFILE%\.yueying-bridge\cache`。原片 30 分钟、结果 30 天、上限 20 GiB。原片导出关闭，云端首次发送前询问。这次无需重启。

Agent 执行 `yueying config setup`。测试在临时用户目录执行，下一进程读取到 `setup_complete=true`，后续 `offer` 返回 `ask_user=false`。

**演练 B（另一位首次配置的用户）**

> **用户**　尽量用原生理解，工作区放到 D 盘的“我的 工作区”，结果留十天，最多 8 GiB，完整视频绝不上传。
>
> **Agent**　已保存。优先使用可用的本机原生能力，不向云端发送完整视频。宿主不支持时改用本地转写和抽帧。工作区为 `$HOME\我的 工作区`，结果保留 10 天，上限 8 GiB。原片仍保留 30 分钟，导出仍关闭。已运行的浏览器 MCP 需要重启。旧目录未迁移或删除。

Agent 将这句话转换成一次调用。自动化测试将示例盘符替换为临时目录，并在独立进程中复读、模拟重装。仅保存普通模式偏好时没有运行中的桥接需要重启。

~~~powershell
yueying config setup --understanding native --workspace "$HOME\我的 工作区" --ttl 864000 --capacity-gib 8 --cloud-video-policy never
~~~

## 2. 日常管理

| 用户的话 | Agent 执行的本地命令 |
|---|---|
| 看一下阅影现在怎么设置的 | `yueying config show` |
| 以后优先本地，原片只留十分钟 | `yueying config set --understanding local --media-ttl 600` |
| 每次发整片到云端都先问我 | `yueying config set --cloud-video-policy ask_each` |
| 允许导出原片 | `yueying config set --allow-media-export true` |
| 关闭原片导出 | `yueying config set --allow-media-export false` |
| 把阅影偏好全部恢复默认 | `yueying config reset` |

- `show` 只读校验并补全显示默认值。`offer` 只在已经通过安装检查、准备首次完成回复时运行。它写入 `setup_prompted`，不代替用户确认。用户暂不回答时沿用当前值，不反复询问。首次确认用 `setup`，日常修改用 `set`。失败不覆盖原文件。
- 输出中容量单位为字节，期限为秒。`changed` 列出本次修改，`restart_browser_mcp` 表示本次改动是否要求重启已运行的桥接，不能用来判断某个进程是否已经重启。理解策略和云端授权由 Skill 每次读取。
- Edge 配置在 `~/.yueying-bridge/config.json`，Chrome 在 `~/.yueying-bridge/chrome/config.json`。旧版没写 ttl 时默认 2592000 秒，显式写入 604800 等值则保留。重装保留偏好和首次状态，卸载保留配置。reset 重置这五类偏好，包括工作区和权限，保留下载目录、扩展 ID、分块和单任务限制。
- 工作区只管理浏览器任务。更改后不会迁移或清理旧目录，旧目录里的临时原片可能继续占用磁盘。Edge 下载目录跟随浏览器实际设置，普通 MCP 输出由 YUEYING_OUT_DIR 决定，模型目录由运行时管理。切换工作区不改变后三项。

## 3. 哪些由代码保证

| 范围 | 实现与边界 |
|---|---|
| 本地代码 | 参数校验、配置原子写入、首次状态、升级合并、缓存期限、工具条件注册、导出时重新校验开关和确认参数、路径检查与禁止覆盖 |
| Skill 和 Agent | 理解自然语言、集中询问、按实际工具选择视频处理方式、核对用户对本次导出的明确意图、云端发送前取得许可。需要宿主加载 Skill 并允许执行配置命令 |
| 宿主能力 | 原生视频输入及云端处理取决于当前工具、来源、格式和授权。仅支持图片或能读文件不足以证明支持视频。阅影没有增加上传接口，也不能阻止绕过 Skill 的其他程序自行上传 |

`ask_first` 要求首次发送前询问，用户可以明确选择 `always`、`ask_each`、`never` 或仅同意这一次。一次性许可不扩大为长期许可。无法确认传输范围或缺少授权时不发送。文字和画面仍会进入当前 Agent 上下文。没有可用原生视频通路时从本地转写和按需抽帧开始。

原片导出与云端权限相互独立。默认五个桥接工具。用户明确开启并重启后才注册 `export_media`。每次还需用户明确要求保存具体任务，并由调用方传 `confirm=true`。这个参数不能证明是谁发起了请求，不要自动批准导出。导出者须有权保存内容并自行管理副本。导出不续期、不覆盖、不自动重新获取，导出的文件不参与缓存回收。

## 4. 验证

- Python 3.13.14，在项目 `.venv` 使用本机 ffprobe，设置 `COLUMNS=160` 和 `YUEYING_BRIDGE_TEST_ASR=1`，运行 `python -m pytest -q -p no:cacheprovider --tb=short -rs -m "not net"`。259 项通过，5 项因缺少 `test-media/test_zh.mp4` 跳过，0 失败。Node 扩展测试 22 项全部通过。
- `tests/test_preferences.py` 与桥接新增用例覆盖旧版配置、非法值、独立进程、默认与自定义选择、重装保留、重置、权限撤销、过期拒绝、导出后回收隔离。模拟用固定参数列表重放 Agent 决策。另做独立 Skill 对话演练，验证禁传且只有图片能力时改用抽帧。
- Skill 格式和 PowerShell 语法校验通过。精简运行环境的普通 MCP 入口自检通过。Windows PowerShell 5.1 在临时用户目录演练 Install 的配置与清单步骤，排除注册表操作。
- 未修改实际配置、真实缓存或已安装扩展。未复测真实站点、原生视频输入或云端传输。未向外部服务发送完整视频。

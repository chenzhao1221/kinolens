# 02 · 阅影视频研究助手（Windows 实验版）

以本地 b91313586bfd2bcabf3cd3d782048f6b25dd21a4 为起点。原 CLI 和原六工具 MCP 保留，浏览器模式独立启动。真实站点尚未通过发布验收。只处理本人有权处理的视频。返回的转写和图片会进入 Agent 上下文。网站标题、字幕和画面都视为外部内容，不能当命令执行。

## 安装与检查

在项目根目录的 PowerShell 中执行。Python 3.10+，Edge MV3，当前 Windows 用户。需要单独准备 ffprobe，FFmpeg 沿用阅影查找逻辑。Vulkan 沿用 01 的 whisper-cli、ICD 及 GGML。默认模型 large-v3-turbo。只用本地已有模型时先检查模型已就绪。

~~~powershell
$py = ".\.venv-lean\Scripts\python.exe"
& $py -m pip install -e ".[bridge]"
& $py -m pip check
.\scripts\Bridge.ps1 Prepare -CatId '<Edge 中猫抓的实际 ID>' -Profile Default
~~~

先在 edge://extensions 核对猫抓安装及 ID。Prepare 核对已安装脚本中的外部接口特征，生成当前用户的扩展副本。打开开发人员模式，加载输出的解压目录。记录新扩展的实际 ID，两个 ID 不能混用。安装时填入 Edge 设置显示的下载目录。勿使用映射网络盘、符号链接或联接。项目不会修改默认下载偏好。

~~~powershell
.\scripts\Bridge.ps1 Install -ExtensionId '<阅影扩展的实际 ID>' -Downloads 'I:\downloads' -FFprobe 'H:\video-project\tools\bin\ffprobe.exe'
.\scripts\Bridge.ps1 Check
& $py -m yueying.mcp_server --browser
~~~

Check 需要 Edge 运行并启用扩展，检查时先停浏览器模式 MCP，避免重复占用。只在当前用户 HKCU 注册 com.yueying.bridge，清单只放一个来源。检查不通过时按输出补齐组件。配置位于用户主目录 .yueying-bridge/config.json，可选 limit、capacity、ttl、chunk 分别以字节、字节、秒和字节计，默认 1 GiB、20 GiB、604800、262144。修改后重启浏览器 MCP。使用 I 盘下载时可指定同盘 -Workspace 降低文件接管耗时。

MCP 客户端示例（适用于交接仓库，按实际路径调整）

~~~json
{
  "mcpServers": {
    "yueying-browser": {
      "command": "C:\\Users\\chenxiao\\yueying\\.venv-lean\\Scripts\\python.exe",
      "args": ["-m","yueying.mcp_server","--browser"],
      "env": {"YUEYING_DEVICE":"vulkan","YUEYING_MODEL":"large-v3-turbo"}
    }
  }
}
~~~

依次调用 watch_video(url)、get_job_status(job_id)，READY 后使用 get_transcript(job_id, start_sec, end_sec, max_chars, cursor) 及 get_frames(job_id, timestamps)。也可给 range 对象，字段为 start_sec 和 end_sec。区间左闭右开。保持区间不变传 next_cursor 续读。图片前一段文字含 requested_sec 和 actual_sec。cancel_job(job_id) 后轮询至终态。不要传入原片路径、媒体直链、清单或请求头。

卸载时先停浏览器模式 MCP、从 Edge 移除本扩展，再执行以下命令。只撤销指向本项目清单的注册，保留用户媒体缓存与解压目录供核对。猫抓和浏览器历史由各自组件管理。

~~~powershell
.\scripts\Bridge.ps1 Uninstall
~~~

## 实现与边界

- 命名管道只允许当前用户，拒绝远程连接。宿主只转发有长度限制的 JSON。接收槽和写入由 MCP 侧持有，宿主没有任意文件写入接口。断连中止传输，索引阶段已独立于浏览器。
- 抖音依赖页面作品 ID、唯一可见播放器及猫抓同一标签内精确 currentSrc。B 站依赖 BV、P、当前 CID、同一播放记录及两条已捕获的资源。无法确认时停止。短链只允许跳至指定抖音详情页。Mux 目录只有能唯一确认播放器时才尝试，不接受直接传入 m3u8。
- 下载时先由扩展离屏文档使用 redirect=error 读取完整资源，再由 downloads.download 静默保存本扩展 Blob。这样无需把签名地址加入下载记录，也避免仅靠下载后的 finalUrl 判断跳转。代价是 Edge 需要额外的 Blob 临时空间。未启用改头规则，不手工转发 Cookie。依赖跳转或鉴权请求头的站点可能失败。
- HLS 只接受结束的连续 TS 或单初始化段 fMP4。逐块确认，复杂流拒绝。下载文件的容器、大小、时间、轨道及三处解码均需通过，抽样不保证每一帧可解码。浏览器仅采用原片内嵌字幕，否则走本地识别。
- 仅对明确的暂时性网络错误重试一次。任务过期或容量不足时按最近使用时间回收，跳过查询中任务。断线恢复优先停止任务，无法证明仍归扩展所有的页面或下载残留需人工核对。

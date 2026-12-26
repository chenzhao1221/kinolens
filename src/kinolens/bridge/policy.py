"""Trusted configuration, public failure codes and canonical page identities."""
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

GIB = 1024 ** 3
MODES = ("auto", "local", "native")
CLOUD = ("ask_first", "always", "ask_each", "never")
MEDIA_MODES = ("full", "text_only", "audio_only", "video_only")
QUALITIES = ("auto", "standard", "ocr", "screen", "tutorial", "high", "detail", "low", "360p", "480p", "720p", "1080p", "4k")
QUALITY_HEIGHTS = {
    "low": 360,
    "360p": 360,
    "480p": 480,
    "standard": 480,
    "auto": 480,
    "720p": 720,
    "ocr": 720,
    "screen": 720,
    "tutorial": 720,
    "1080p": 1080,
    "high": 1080,
    "detail": 1080,
    "4k": 2160,
}


def quality_min_height(quality):
    return QUALITY_HEIGHTS.get((quality or "standard").lower(), 480)
CONFIG = Path.home() / ".kinolens-bridge" / "config.json"


def browser():
    name = os.getenv("KINOLENS_BRIDGE_BROWSER", "Edge").strip().title()
    if name not in ("Edge", "Chrome"):
        raise ValueError("KINOLENS_BRIDGE_BROWSER must be Edge or Chrome")
    return name


def config_path():
    override = os.getenv("KINOLENS_BRIDGE_CONFIG", "").strip()
    if override:
        return Path(override)
    # Preserve the existing Edge installation and its cache.
    return CONFIG if browser() == "Edge" else CONFIG.parent / "chrome" / "config.json"


MESSAGES = {
    "DOMAIN_NOT_ALLOWED": "只接受受支持站点的 HTTPS 视频页面。",
    "BRIDGE_OFFLINE": "请打开所选浏览器，检查扩展和当前用户的 Native Host 注册。",
    "BRIDGE_BUSY": "已有 KinoLens MCP 实例占用桥接管道，但无法确认浏览器连接；请检查该实例或稍后重试。",
    "BRIDGE_PERMISSION": "当前用户无法创建或访问桥接管道，请检查本机权限和管道访问控制。",
    "BRIDGE_PIPE_ERROR": "创建或访问本机桥接管道时发生系统错误，请稍后重试。",
    "BRIDGE_LEGACY_CONFLICT": "检测到旧版独占式 KinoLens MCP 实例正在占用主桥接管道，无法共享连接。请升级并重启该旧版客户端，本工具不会自动结束用户进程。",
    "BROKER_PROTOCOL_MISMATCH": "本地共享 Broker 协议版本不兼容，请关闭或升级旧客户端，待 Broker 空闲退出后重试。",
    "BROKER_CONFIG_MISMATCH": "本地共享 Broker 的配置与当前配置不一致，请关闭当前连接并等待 Broker 空闲退出，或重启后重试。",
    "BROKER_START_FAILED": "无法自动启动本地共享 Broker，请检查本机权限和 Python 环境后重试。",
    "AMBIGUOUS_MEDIA": "无法确认当前作品或音视频轨归属。",
    "FAILED_SNIFF_TIMEOUT": "未找到目标媒体，请检查后台播放权限。",
    "UNSUPPORTED_STREAM_TYPE": "不支持这种播放清单、加密或直播。",
    "FAILED_DOWNLOAD_AUTH": "下载未获授权，请检查访问权限。",
    "FAILED_INTEGRITY_CHECK": "媒体不完整、音画不同步或无法解码。",
    "HANDOFF_REJECTED": "文件交接失败，请核对浏览器 下载目录和文件名。",
    "QUOTA_EXCEEDED": "媒体过大或工作区空间不足。",
    "INDEX_FAILED": "索引失败，请检查本地模型和设备。",
    "CANCELED": "已取消。",
    "INTERRUPTED_BROWSER_CLOSED": "浏览器连接中断，请重新打开所选浏览器。",
    "TAB_RELEASED": "任务页已被接管或导航离开。",
    "NETWORK_TEMPORARY": "网络传输中断。",
    "DOWNLOAD_FAILED": "下载失败，请检查静默保存设置、跳转和站点权限。",
    "MEDIA_EXPIRED": "原片已过期，仍可读取文字和已缓存画面。如需新画面，请确认有权处理后调用 watch_video(refresh_media=true)。",
    "VIDEO_NOT_FETCHED": "当前任务仅获取了文字或音轨，尚未获取原始视频。如需查看画面，请调用 watch_video(url, refresh_media=true) 按需获取视频（不重复转写）。",
    "JOB_EXPIRED": "任务不存在或已过期，请重新提交。",
    "EXPORT_DISABLED": "原片导出已关闭，须由用户明确开启并重启浏览器模式。",
    "EXPORT_FAILED": "请指定工作区外已有的本地文件夹，检查权限及同名文件。",
    "NOT_READY": "任务尚未就绪。",
    "INVALID_ARGUMENT": "请核对参数名称、类型、时间范围和数量。",
    "SETUP_REQUIRED": "请运行 kinolens-bridge Install 并检查 FFmpeg 和 PyAV。",
    "TIMEOUT": "处理超时，请检查浏览器和本地工具。",
}
RETRY = {"NETWORK_TEMPORARY", "BRIDGE_OFFLINE", "INTERRUPTED_BROWSER_CLOSED",
         "FAILED_SNIFF_TIMEOUT", "TIMEOUT", "NOT_READY"}


class Failure(Exception):
    def __init__(self, code="FAILED_INTEGRITY_CHECK"):
        self.code = code if isinstance(code, str) and code in MESSAGES else "DOWNLOAD_FAILED"
        super().__init__(self.code)

    def public(self):
        return {"code": self.code, "message": MESSAGES[self.code], "retryable": self.code in RETRY}


def require(ok, code="FAILED_INTEGRITY_CHECK"):
    if not ok:
        raise Failure(code)


def number(x):
    return type(x) in (int, float) and 0 <= x < math.inf


def local_directory(path):
    """Allow a new local folder, checking the existing ancestry before creating anything."""
    from . import media
    p = Path(path)
    require(p.is_absolute() and not str(p).startswith(("\\\\", "//")) and ".." not in p.parts)
    if os.name == "nt":
        import ctypes
        require(ctypes.windll.kernel32.GetDriveTypeW(p.anchor) in (2, 3, 6))
        require(not any(re.search(r'[<>:"|?*\x00-\x1f]|[ .]$', part) for part in p.parts[1:]))
    parent = p
    while not os.path.lexists(parent) and parent.parent != parent:
        parent = parent.parent
    media.safe(parent)
    return p


@dataclass(frozen=True)
class Config:
    downloads: Path | None = None
    workspace: Path = field(default_factory=lambda: config_path().parent / "cache")
    extension: str = ""
    limit: int = GIB
    capacity: int = 20 * GIB
    ttl: int = 30 * 86400
    chunk: int = 256 * 1024
    ffprobe: str = ""  # accepted for legacy configs, no longer executed
    media_ttl: int = 1800
    understanding: str = "auto"
    allow_media_export: bool = False
    cloud_video_policy: str = "ask_first"
    setup_prompted: bool = False
    setup_complete: bool = False
    vulkan_models_dir: str = ""
    vulkan_bin_dir: str = ""

    @classmethod
    def parse(cls, obj, *, require_bridge=True):
        require(isinstance(obj, dict))
        data = obj.copy()
        data["workspace"] = local_directory(data.get("workspace", config_path().parent / "cache"))
        for key in ("vulkan_models_dir", "vulkan_bin_dir"):
            value = data.get(key, "")
            require(isinstance(value, str))
            if value.strip():
                data[key] = str(local_directory(value.strip()))
            else:
                data[key] = ""
        if require_bridge or "downloads" in data or "extension" in data:
            require(re.fullmatch("[a-p]{32}", data.get("extension", "")))
            data["downloads"] = local_directory(data.get("downloads", ""))
        c = cls(**data)
        require(c.chunk in (262144, 524288) and isinstance(c.ffprobe, str))
        require(all(type(i) is int and i > 0 for i in (c.ttl, c.media_ttl, c.limit, c.capacity)))
        require(c.understanding in MODES and c.cloud_video_policy in CLOUD)
        require(all(type(b) is bool for b in (c.allow_media_export, c.setup_prompted, c.setup_complete)))
        require(isinstance(c.vulkan_models_dir, str) and isinstance(c.vulkan_bin_dir, str))
        return c

    @classmethod
    def load(cls):
        try:
            return cls.parse(json.loads(config_path().read_text(encoding="utf-8-sig")))
        except Exception:
            raise Failure("SETUP_REQUIRED") from None


def page(url):
    """Strip tracking fields. Never propagate arbitrary query strings to the browser."""
    err = "DOMAIN_NOT_ALLOWED"
    require(isinstance(url, str) and 0 < len(url) <= 2048 and not re.search(r"[\s\\\x00-\x1f]", url), err)
    try:
        u = urlsplit(url)
        q = parse_qs(u.query, keep_blank_values=True, max_num_fields=64)
    except ValueError:
        raise Failure(err) from None
    require(u.scheme == "https", err)
    path = u.path.rstrip("/")
    if url in ("https://test-streams.mux.dev/", "https://hlsjs.video-dev.org/demo/"):
        return url, None
    if u.netloc in ("www.douyin.com", "douyin.com") and re.fullmatch(r"/video/[0-9]{1,24}", path):
        return "https://www.douyin.com" + path, "dy:" + path[7:]
    if u.netloc == "v.douyin.com" and re.fullmatch("/[a-zA-Z0-9_-]{3,40}", path):
        return "https://v.douyin.com" + path + "/", None
    if u.netloc == "b23.tv" and re.fullmatch("/[a-zA-Z0-9_-]{3,40}", path):
        return "https://b23.tv" + path + "/", None
    if u.netloc in ("www.bilibili.com", "bilibili.com") and re.fullmatch("/video/BV[A-Za-z0-9]{10}", path):
        p = q.get("p", ["1"])
        require(len(p) == 1 and re.fullmatch("[1-9][0-9]{0,4}", p[0]), err)
        return f"https://www.bilibili.com{path}/?p={p[0]}", f"bili:{path[7:]}:{p[0]}"
    raise Failure(err)


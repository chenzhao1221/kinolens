"""Trusted configuration, public failure codes and canonical page identities."""
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

GIB = 1024 ** 3
CONFIG = Path.home() / ".yueying-bridge" / "config.json"
MESSAGES = {
    "DOMAIN_NOT_ALLOWED": "只接受受支持站点的 HTTPS 视频页面。",
    "BRIDGE_OFFLINE": "请打开 Edge，检查扩展和当前用户的 Native Host 注册。",
    "BRIDGE_BUSY": "当前用户已有一个浏览器模式实例。",
    "CAT_CATCH_UNAVAILABLE": "请安装或启用猫抓，并核对扩展 ID。",
    "CAT_CATCH_TIMEOUT": "猫抓没有响应，请检查扩展。",
    "AMBIGUOUS_MEDIA": "无法确认当前作品或音视频轨归属。",
    "FAILED_SNIFF_TIMEOUT": "未找到目标媒体，请检查后台播放权限。",
    "UNSUPPORTED_STREAM_TYPE": "不支持这种播放清单、加密或直播。",
    "FAILED_DOWNLOAD_AUTH": "下载未获授权，请检查访问权限。",
    "FAILED_INTEGRITY_CHECK": "媒体不完整、音画不同步或无法解码。",
    "HANDOFF_REJECTED": "文件交接失败，请核对 Edge 下载目录和文件名。",
    "QUOTA_EXCEEDED": "媒体过大或工作区空间不足。",
    "INDEX_FAILED": "索引失败，请检查本地模型和设备。",
    "CANCELED": "已取消。",
    "INTERRUPTED_BROWSER_CLOSED": "浏览器连接中断，请重新打开 Edge。",
    "TAB_RELEASED": "任务页已被接管或导航离开。",
    "NETWORK_TEMPORARY": "网络传输中断。",
    "DOWNLOAD_FAILED": "下载失败，请检查静默保存设置、跳转和站点权限。",
    "MEDIA_EXPIRED": "原片已过期，仍可读取文字和已缓存画面。如需新画面，请确认有权处理后调用 watch_video(refresh_media=true)。",
    "JOB_EXPIRED": "任务不存在或已过期，请重新提交。",
    "NOT_READY": "任务尚未就绪。",
    "INVALID_ARGUMENT": "请核对参数名称、类型、时间范围和数量。",
    "SETUP_REQUIRED": "请检查桥接配置、FFmpeg 和 ffprobe。",
    "TIMEOUT": "处理超时，请检查浏览器和本地工具。",
}
RETRY = {"NETWORK_TEMPORARY", "BRIDGE_OFFLINE", "INTERRUPTED_BROWSER_CLOSED",
         "FAILED_SNIFF_TIMEOUT", "CAT_CATCH_TIMEOUT", "TIMEOUT", "NOT_READY"}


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


@dataclass(frozen=True)
class Config:
    downloads: Path
    workspace: Path
    extension: str
    limit: int = GIB
    capacity: int = 20 * GIB
    ttl: int = 7 * 86400
    chunk: int = 256 * 1024
    ffprobe: str = "ffprobe"
    media_ttl: int = 1800

    @classmethod
    def load(cls):
        try:
            obj = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
            for key in ("downloads", "workspace"):
                p = Path(obj[key])
                require(p.is_absolute() and not str(p).startswith("\\\\") and ".." not in p.parts)
                obj[key] = p
            c = cls(**obj)
            require(re.fullmatch("[a-p]{32}", c.extension) and c.chunk in (262144, 524288))
            require(all(type(i) is int and i > 0 for i in (c.ttl, c.media_ttl, c.limit, c.capacity)))
            return c
        except Exception:
            raise Failure("SETUP_REQUIRED") from None


def page(url):
    """Strip tracking fields. Never propagate arbitrary query strings to Edge."""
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
    if u.netloc in ("www.bilibili.com", "bilibili.com") and re.fullmatch("/video/BV[A-Za-z0-9]{10}", path):
        p = q.get("p", ["1"])
        require(len(p) == 1 and re.fullmatch("[1-9][0-9]{0,4}", p[0]), err)
        return f"https://www.bilibili.com{path}/?p={p[0]}", f"bili:{path[7:]}:{p[0]}"
    raise Failure(err)

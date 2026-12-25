"""Local-only intake, HLS receiver and bounded PyAV/FFmpeg validation."""
import base64
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from kinolens import ffm
from .policy import Failure, require, number

HANDOFF = "HANDOFF_REJECTED"
QUOTA = "QUOTA_EXCEEDED"
NAMES = {"raw.mp4", "raw.webm", "video.m4s", "audio.m4s"}
FORMATS = {".mp4": "mov", ".m4s": "mov", ".webm": "matroska", ".ts": "mpegts"}


def safe(path, file=False):
    """Inspect before resolving. Reject reparse points, including junctions and file links."""
    try:
        for p in [*reversed(path.parents), path]:
            s = p.lstat()
            require(not stat.S_ISLNK(s.st_mode) and not getattr(s, "st_file_attributes", 0) & 1024, HANDOFF)
            if p == path and file:
                require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, HANDOFF)
            else:
                require(stat.S_ISDIR(s.st_mode), HANDOFF)
    except OSError:
        raise Failure(HANDOFF) from None
    return s.st_size


def take(cfg, root, item, remaining, check):
    name = item.get("name")
    require(name in NAMES and type(item.get("id")) is int and item["id"] >= 0, HANDOFF)
    src = cfg.downloads / "agent-video-bridge" / root.name / name
    require(isinstance(item.get("path"), str) and Path(item["path"]) == src, HANDOFF)
    safe(root)
    size = safe(src, True)
    require(size > 0 and size == item.get("bytes") and size == item.get("total", size))
    require(size <= remaining and size < shutil.disk_usage(root).free, QUOTA)
    dest = root / name
    require(not os.path.lexists(dest), HANDOFF)
    check()
    if os.stat(src).st_dev == os.stat(root).st_dev:
        src.rename(dest)
    else:
        part = root / (name + ".part")
        with src.open("rb") as f, part.open("xb") as g:
            while data := f.read(1024 * 1024):
                check()
                require(g.tell() + len(data) <= size)
                g.write(data)
            g.flush()
            os.fsync(g.fileno())
        require(safe(part, True) == size == safe(src, True))
        check()
        part.rename(dest)
        src.unlink()
    with contextlib.suppress(OSError):
        src.parent.rmdir()
    require(safe(dest, True) == size)
    return dest


class Chunks:
    """One outstanding ACK. Only the last packet may be replayed."""
    def __init__(self, root, kind, limit, chunk):
        require(kind in ("ts", "fmp4"), "UNSUPPORTED_STREAM_TYPE")
        self.path = root / ("stream.ts" if kind == "ts" else "stream.mp4")
        self.limit, self.chunk = limit, chunk
        self.seq = self.total = self.parts = 0
        self.last = None
        self.f = self.path.open("xb")

    def append(self, m):
        seq, end = m["seq"], m["last"]
        require(type(seq) is int and type(end) is bool and type(m["byte_count"]) is int)
        data = base64.b64decode(m["data"], validate=True)
        require(0 < len(data) <= self.chunk and len(data) == m["byte_count"])
        signature = (seq, end, hashlib.sha256(data).digest())
        if signature == self.last:
            return
        require(seq == self.seq)
        require(self.total + len(data) <= self.limit, QUOTA)
        self.f.write(data)
        self.f.flush()
        self.last = signature
        self.total += len(data)
        self.parts += int(end)
        self.seq += 1

    def finish(self, m):
        require(self.last and self.last[1] and m["parts"] == self.parts and m["bytes"] == self.total
                and m["seq"] == self.seq)
        os.fsync(self.f.fileno())
        self.f.close()
        require(safe(self.path, True) == self.total)
        return self.path

    def close(self):
        if not self.f.closed:
            self.f.close()
            self.path.unlink(missing_ok=True)


def signature(path):
    require(safe(path, True) > 0)
    with path.open("rb") as f:
        b = f.read(377)
    if path.suffix == ".ts":
        require(b[::188] == b"GGG")
    elif path.suffix == ".webm":
        require(b.startswith(b"\x1aE\xdf\xa3"))
    else:
        require(b[4:8] == b"ftyp")


def run(cmd, root, check, timeout=120):
    from kinolens.mcp_server import _kill_tree, _NO_WINDOW
    check()
    try:
        p = subprocess.Popen(cmd, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW, start_new_session=os.name != "nt")
    except OSError:
        raise Failure("SETUP_REQUIRED") from None
    deadline = time.monotonic() + timeout
    try:
        while True:
            check()
            require(time.monotonic() < deadline, "TIMEOUT")
            try:
                out = p.communicate(timeout=.2)[0]
                require(p.returncode == 0)
                return out
            except subprocess.TimeoutExpired:
                continue
    finally:
        if p.poll() is None:
            _kill_tree(p)


def local(path):
    return ["-protocol_whitelist", "file", "-f", FORMATS[path.suffix], "-i", str(path)]


def aligned(v, a):
    require(abs(v[0] - a[0]) <= .5 and abs(sum(v) - sum(a)) <= .75)


def probe(path, check, role="final"):
    signature(path)
    # Isolate native demuxing just like FFmpeg. Keep cancellation and timeouts.
    data = json.loads(run([sys.executable, "-I", str(Path(__file__).with_name("_probe.py")),
                           FORMATS[path.suffix], str(path)], path.parent, check))
    fmt = data["format"]
    duration = float(fmt["duration"])
    require(math.isfinite(duration) and duration > 0)
    streams = data["streams"]
    videos = [s for s in streams if s["codec_type"] == "video"]
    audios = [s for s in streams if s["codec_type"] == "audio"]
    require(len(videos) == int(role != "audio") and len(audios) <= 1)
    if role != "final":
        require(len(audios) == int(role == "audio"))

    def timing(s):
        start = float(s.get("start_time", fmt.get("start_time", 0)))
        length = float(s.get("duration", duration))
        require(math.isfinite(start) and math.isfinite(length) and length > 0)
        return start, length

    if role == "audio":
        return timing(audios[0])
    v = videos[0]
    require(not v.get("disposition", {}).get("attached_pic") and v["width"] > 0 and v["height"] > 0)
    vt = timing(v)
    if role == "video":
        return vt
    if audios:
        aligned(vt, timing(audios[0]))
    return dict(duration=duration, width=v["width"], height=v["height"], has_audio=bool(audios))


def verify(inputs, cfg, expected, check, remux=False):
    cmd = [ffm.ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror"]
    path = inputs[0]
    root = path.parent
    dual = len(inputs) == 2
    if dual:
        aligned(probe(path, check, "video"), probe(inputs[1], check, "audio"))
    if dual or remux:
        for p in inputs:
            signature(p)
        size = sum(p.stat().st_size for p in inputs)
        require(shutil.disk_usage(root).free > size * 1.1, QUOTA)
        out = root / "source.part.mp4"
        args = [a for p in inputs for a in local(p)]
        run([*cmd, *args, "-map", "0:v:0", "-map", "1:a:0" if dual else "0:a:0?",
             "-c", "copy", "-n", str(out)], root, check, 600)
        path = out
    info = probe(path, check)
    require(not dual or info["has_audio"])
    duration = info["duration"]
    if expected is not None:
        require(number(expected) and expected > 0 and abs(duration - expected) <= max(2, expected * .05))
    for t in sorted({0, duration / 2, max(0, duration - 3)}):
        log = run([*cmd, "-abort_on", "empty_output", "-progress", "pipe:1", "-nostats",
                   "-ss", str(t), *local(path), "-map", "0:v:0", "-an", "-t", "2", "-f", "null", "-"],
                  root, check)
        require(any(int(n) > 0 for n in re.findall(rb"(?m)^frame=\s*(\d+)", log)))
    if dual or remux:
        path = path.rename(root / "source.mp4")
        for p in inputs:
            p.unlink()
    return path, info



def verify_audio(path, expected, check):
    """Validate an audio-only split track (e.g. Bilibili audio.m4s) without requiring a video stream."""
    _, duration = probe(path, check, "audio")
    if expected is not None:
        require(number(expected) and expected > 0 and abs(duration - expected) <= max(2, expected * .05))
    return path, dict(duration=duration, width=0, height=0, has_audio=True, has_video=False)


def verify_video_only(path, cfg, expected, check):
    """Validate and remux a video-only split track (e.g. deferred Bilibili video.m4s) to source.mp4."""
    probe(path, check, "video")
    return verify([path], cfg, expected, check, remux=True)

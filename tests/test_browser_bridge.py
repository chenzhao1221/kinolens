"""Pure offline coverage plus real local media. No browser profile or network."""
import asyncio
import base64
import io
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kinolens import ffm
from kinolens.bridge import media, ipc, tools, jobs
from kinolens.bridge.policy import Config, Failure, page

VIDEO = Path(__file__).resolve().parents[1] / "test-media" / "test_zh_small.mp4"
URL = "https://www.douyin.com/video/123"


class Fake:
    def __init__(self):
        self.online = threading.Event()
        self.online.set()
        self.inbox, self.out = queue.Queue(), queue.Queue()

    def begin(self, *args):
        self.active = args

    def send(self, msg):
        self.out.put(msg)
        if msg["type"] == "CANCEL":
            self.inbox.put({"type": "CANCELED"})

    def next(self):
        try:
            return self.inbox.get(timeout=.03)
        except queue.Empty:
            return None

    def close(self):
        pass


@pytest.fixture
def mgr(tmp_path):
    m = jobs.Manager(Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32), Fake())
    yield m
    m.shutdown()


def wait(m, jid, target=jobs.FINAL):
    start = time.monotonic()
    while time.monotonic() - start < 120:
        status = m.status(jid)
        if status["state"] in target:
            return status
        time.sleep(.03)
    pytest.fail("timeout")


def fixture(m, jid, src):
    folder = m.cfg.downloads / "agent-video-bridge" / jid
    folder.mkdir(parents=True)
    p = folder / "raw.mp4"
    shutil.copyfile(src, p)
    return dict(type="FILE_READY", key="dy:123", title="本地样片", duration=24,
                files=[dict(path=str(p), name=p.name, bytes=p.stat().st_size, id=1)])


def ff(*args):
    subprocess.run([ffm.ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(VIDEO), *args], check=True, cwd=Path(args[-1]).parent)


def call(app, name, **args):
    return asyncio.run(app.call_tool(name, args))


@pytest.mark.parametrize("url", ["C:/test.mp4", "https://127.0.0.1", "https://www.douyin.com@evil.com/video/123",
                                 "https://evil@www.douyin.com/video/123", "http://www.douyin.com/video/123",
                                 "https://www.bilibili.com/video/BV1234567890/?p=2&p=3", "file:///secret",
                                 "http://b23.tv/AbC123", "https://b23.tv@evil.com/AbC123", "https://b23.tv/"])
def test_url(url):
    with pytest.raises(Failure, match="DOMAIN_NOT_ALLOWED"):
        page(url)


def test_canonical():
    b = "https://www.bilibili.com/video/BV1234567890/"
    assert page(b)[1] != page(b + "?p=2")[1]
    assert page(URL + "?extra=secret")[0] == URL
    assert page("https://v.douyin.com/Abc/")[1] is None
    assert page("https://b23.tv/AbC123") == ("https://b23.tv/AbC123/", None)
    assert page("https://b23.tv/AbC123/?share_source=copy") == ("https://b23.tv/AbC123/", None)


def test_b23_short_link_requires_bilibili_landing(mgr):
    jid = mgr.watch("https://b23.tv/AbC123")["job_id"]
    mgr.link.inbox.put(dict(type="FILE_READY", key="dy:123", title="t", duration=24,
                             files=[dict(path="x", name="raw.mp4", bytes=1, id=1)]))
    assert wait(mgr, jid)["error"]["code"] == "AMBIGUOUS_MEDIA"


def test_wire():
    msg = dict(v=1, type="PING", title="中")
    data = io.BytesIO(ipc.encode(msg))
    assert ipc.receive(lambda n: data.read(1)) == msg
    with pytest.raises(Failure):
        ipc.receive(io.BytesIO(b"\xff" * 4).read)


def test_paging():
    m = dict(segments=[dict(start=0, end=1, text="a"), dict(start=1, end=2, text="你好世界"),
                       dict(start=2, end=3, text="b")])
    a = tools.transcript(m, 3, 1, 2, 2)
    b = tools.transcript(m, 3, 1, 2, 2, a["next_cursor"])
    assert a["segments"][0]["text"] + b["segments"][0]["text"] == "你好世界"
    assert b["next_cursor"] is None
    for x in [float("nan"), float("inf"), -1, 4, 3]:
        with pytest.raises(Failure):
            tools.transcript(m, 3, x)


def test_tools(mgr):
    app = tools.browser_tools(mgr)
    assert {t.name for t in asyncio.run(app.list_tools())} == {
        "watch_video", "get_job_status", "get_transcript", "get_frames", "cancel_job"}
    r = call(app, "watch_video", url=URL, headers={"Authorization": "test-secret"})
    assert r.is_error and "test-secret" not in str(r)
    mgr.link.online.clear()
    assert "BRIDGE_OFFLINE" in str(call(app, "watch_video", url=URL))


def test_cancel(mgr):
    jid = mgr.watch(URL)["job_id"]
    assert mgr.link.out.get(timeout=3)["type"] == "START"
    assert jid == mgr.watch(URL)["job_id"]
    q = mgr.watch(URL + "1")["job_id"]
    assert mgr.cancel(q)["state"] == "CANCELED"
    mgr.cancel(jid)
    assert wait(mgr, jid)["state"] == mgr.cancel(jid)["state"] == "CANCELED"
    assert not (mgr.base / jid).exists() and not (mgr.base / q).exists()


def test_retry(mgr):
    jid = mgr.watch(URL)["job_id"]
    assert mgr.link.out.get(timeout=3)["attempt"] == 1
    mgr.link.inbox.put(dict(type="ERROR", code="NETWORK_TEMPORARY"))
    assert mgr.link.out.get(timeout=3)["attempt"] == 2
    mgr.link.inbox.put(dict(type="ERROR", code="FAILED_DOWNLOAD_AUTH"))
    assert wait(mgr, jid)["error"]["code"] == "FAILED_DOWNLOAD_AUTH"


def test_chunks(tmp_path):
    c = media.Chunks(tmp_path, "ts", 4, 4)
    first = dict(seq=0, byte_count=3, data="YWJj", last=True)
    c.append(first)
    c.append(first)
    assert c.total == 3
    for mod in [dict(seq=2), dict(byte_count=2), dict(seq=1), dict(data="YWJk")]:
        with pytest.raises(Failure):
            c.append(first | mod)
    c.close()
    assert not c.path.exists()


def test_reject_paths(mgr, tmp_path):
    root = mgr.base / "123"
    root.mkdir()
    raw = tmp_path / "raw.mp4"
    raw.write_bytes(b"secret")
    item = dict(path=str(raw), name="raw.mp4", id=1, bytes=6)
    with pytest.raises(Failure, match="HANDOFF_REJECTED"):
        media.take(mgr.cfg, root, item, 20, lambda: None)
    target = mgr.cfg.downloads / "agent-video-bridge" / root.name / "raw.mp4"
    target.parent.mkdir(parents=True)
    os.link(raw, target)
    with pytest.raises(Failure):
        media.take(mgr.cfg, root, item | {"path": str(target)}, 20, lambda: None)
    assert raw.read_bytes() == b"secret"


@pytest.mark.parametrize("bad", [b"<html>", b'{"msg":"forbidden"}', b"\0\0\0\x14ftypisom"])
def test_bad_media(tmp_path, mgr, bad):
    f = tmp_path / "bad.mp4"
    f.write_bytes(bad)
    with pytest.raises(Failure):
        media.verify([f], mgr.cfg, None, lambda: None)


def test_mixed_cid(mgr):
    jid = mgr.watch("https://www.bilibili.com/video/BV1234567890/?p=2")["job_id"]
    mgr.link.inbox.put(dict(type="FILE_READY", key="bili:BV1234567890:2", cid="45",
                             files=[dict(name="video.m4s", cid="45"), dict(name="audio.m4s", cid="46")]))
    assert wait(mgr, jid)["error"]["code"] == "AMBIGUOUS_MEDIA"


def test_dual(mgr, tmp_path):
    video, audio = tmp_path / "video.m4s", tmp_path / "audio.m4s"
    ff("-an", "-c", "copy", "-f", "mp4", video)
    ff("-vn", "-c", "copy", "-f", "mp4", audio)
    with pytest.raises(Failure):
        media.verify([audio], mgr.cfg, None, lambda: None)
    path, info = media.verify([video, audio], mgr.cfg, 24, lambda: None)
    assert info["has_audio"] and path.name == "source.mp4"
    assert not video.exists() and not audio.exists()


@pytest.mark.parametrize("kind", ["ts", "fmp4"])
def test_segmented(mgr, tmp_path, kind):
    pieces = hls(tmp_path, kind)
    c = media.Chunks(mgr.base, kind, 2**30, 262144)
    for packet in packets(pieces, kind):
        c.append(packet)
    path = c.finish(dict(seq=c.seq, parts=len(pieces), bytes=sum(map(len, pieces))))
    assert path.read_bytes() == b"".join(pieces)
    _, info = media.verify([path], mgr.cfg, 24, lambda: None, True)
    assert info["has_audio"] and not path.exists()


def hls(root, kind):
    args = ["-c", "copy", "-f", "hls", "-hls_time", "4", "-hls_list_size", "0"]
    if kind == "fmp4":
        args += ["-hls_segment_type", "fmp4"]
    ff(*args, root / "vod.m3u8")
    files = [root / line for line in (root / "vod.m3u8").read_text().splitlines() if not line.startswith("#")]
    if kind == "fmp4":
        files.insert(0, root / "init.mp4")
    return [p.read_bytes() for p in files]


def packets(pieces, kind):
    seq = 0
    for piece in pieces:
        for pos in range(0, len(piece), 262144):
            data = piece[pos:pos + 262144]
            yield dict(type="CHUNK", kind=kind, seq=seq, data=base64.b64encode(data).decode(),
                       byte_count=len(data), last=pos + len(data) == len(piece))
            seq += 1


@pytest.mark.parametrize("kind", ["silent", "direct", "dual", "ts", "fmp4"])
def test_pipeline(mgr, tmp_path, kind):
    if kind != "silent" and not os.getenv("KINOLENS_BRIDGE_TEST_ASR"):
        pytest.skip("opt-in local ASR integration")
    t = time.perf_counter()
    app = tools.browser_tools(mgr)
    url = URL if kind != "dual" else "https://www.bilibili.com/video/BV1234567890/?p=2"
    r = call(app, "watch_video", url=url)
    jid = json.loads(r.content[0].text)["job_id"]
    mgr.link.out.get(timeout=4)
    if kind in ("ts", "fmp4"):
        pieces = hls(tmp_path, kind)
        for packet in packets(pieces, kind):
            mgr.link.inbox.put(packet)
        msg = dict(type="END", key="dy:123", duration=24, seq=packet["seq"] + 1,
                   parts=len(pieces), bytes=sum(map(len, pieces)))
    elif kind == "dual":
        folder = mgr.cfg.downloads / "agent-video-bridge" / jid
        folder.mkdir(parents=True)
        items = []
        for idx, (name, flag) in enumerate([("video.m4s", "-an"), ("audio.m4s", "-vn")]):
            p = folder / name
            ff(flag, "-c", "copy", "-f", "mp4", p)
            items.append(dict(path=str(p), name=name, cid="45", id=idx, bytes=p.stat().st_size))
        msg = dict(type="FILE_READY", key="bili:BV1234567890:2", cid="45", files=items, duration=24)
    else:
        src = VIDEO
        if kind == "silent":
            src = tmp_path / "silent.mp4"
            ff("-an", "-c", "copy", src)
        msg = fixture(mgr, jid, src)
    mgr.link.inbox.put(msg)
    status = wait(mgr, jid)
    assert status["state"] == "READY", status
    assert not list((mgr.base / jid / "index").glob("audio.wav*"))
    r = call(app, "get_transcript", job_id=jid, start_sec=12, end_sec=16)
    assert not r.is_error and bool(json.loads(r.content[0].text)["segments"]) == (kind != "silent"), r
    ready = time.perf_counter()
    f = call(app, "get_frames", job_id=jid, timestamps=[12.34])
    assert not f.is_error and f.content[1].type == "image", str(f)[:200]
    print(kind, round(ready-t, 3), round(time.perf_counter()-t, 3), f.content[0].text, status["text_source"])
    assert call(app, "get_frames", job_id=jid, timestamps=[12], range={"start_sec": 1, "end_sec": 2}).is_error
    assert mgr.cancel(jid)["state"] == "READY"
    assert mgr.watch(url)["job_id"] == jid
    with mgr.read(jid) as (j, m):
        assert m["frames"] == []
        if kind != "silent":
            print(m["text_source"].get("device"), m["text_source"].get("engine"))
        j.used = 0
        mgr.sweep()
        assert j.source.exists()
    with pytest.raises(Failure, match="JOB_EXPIRED"):
        mgr.status(jid)


@pytest.mark.skipif(os.name != "nt", reason="Windows pipe")
def test_pipe(monkeypatch):
    address = ipc.address() + ".test-" + str(os.getpid())
    monkeypatch.setattr(ipc, "address", lambda: address)
    s = ipc.Link("x")
    try:
        with pytest.raises(Failure, match="BRIDGE_BUSY"):
            ipc.Link("x")
        for _ in range(2):
            h = ipc.connect()
            ipc.write_pipe(h, dict(v=1, type="HELLO", extension="x"))
            assert ipc.read_pipe(h)["type"] == "PING"
            ipc.write_pipe(h, dict(v=1, type="PONG"))
            assert s.online.wait(2)
            s.begin("a", 2)
            for attempt in (1, 2):
                ipc.write_pipe(h, dict(v=1, type="PROGRESS", job_id="a", attempt=attempt))
            assert s.next(1)["attempt"] == 2
            h.Close()
            assert s.active[3].wait(2)
    finally:
        s.close()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1_800_000_000.0)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: now.value, monotonic=time.monotonic))
    return now


@pytest.fixture
def ready(mgr, clock, monkeypatch):
    """Real queue, intake, persistence and JPEGs, without needing a model or a browser."""
    def index(j, root):
        folder = root / "index"
        folder.mkdir()
        for name in ("audio.wav", "audio.wav.json", "audio.wav.txt", "audio.wav.srt"):
            (folder / name).write_bytes(b"temporary")
        data = dict(source=str(j.source), **j.info, text_source={"kind": "asr"},
                    segments=[dict(start=0, end=1, text="hello")])
        path = folder / "manifest.json"
        path.write_text(json.dumps(data), encoding="utf8")
        os.utime(path, (clock.value, clock.value))

    monkeypatch.setattr(media, "verify", lambda paths, *_: (paths[0], dict(duration=24, has_audio=True)))
    monkeypatch.setattr(mgr, "index", index)

    def finish(jid=None, src=VIDEO, url=URL):
        if jid is None:
            jid = mgr.watch(url)["job_id"]
        assert mgr.link.out.get(timeout=3)["type"] == "START"
        mgr.link.inbox.put(fixture(mgr, jid, src))
        assert wait(mgr, jid)["state"] == "READY"
        assert mgr.link.out.get(timeout=3)["type"] == "ACCEPTED"
        return mgr.tasks[jid]

    return finish


def test_media_config(tmp_path, monkeypatch):
    from kinolens.bridge import policy
    path = tmp_path / "config.json"
    monkeypatch.setattr(policy, "CONFIG", path)
    data = dict(downloads=str(tmp_path), workspace=str(tmp_path), extension="a" * 32)
    path.write_text(json.dumps(data))
    assert Config.load().ttl == 2592000 and Config.load().media_ttl == 1800
    path.write_text(json.dumps(data | {"media_ttl": 90}))
    assert Config.load().media_ttl == 90
    for invalid in (0, -1, True, 1.5):
        path.write_text(json.dumps(data | {"media_ttl": invalid}))
        with pytest.raises(Failure, match="SETUP_REQUIRED"):
            Config.load()


def test_media_and_analysis_expiry(mgr, ready, clock, tmp_path):
    original = tmp_path / "raw.mp4"
    original.write_bytes(b"local video")
    j = ready(src=original)
    root = mgr.base / j.id
    assert not list((root / "index").glob("audio.wav*"))
    app = tools.browser_tools(mgr)
    expiry = clock.value + 1800
    size = j.size
    for offset in (1, 600, 1799):
        clock.value = expiry - 1800 + offset
        status = json.loads(call(app, "get_job_status", job_id=j.id).content[0].text)
        assert status["media_available"] is True and status["media_expires_at"] == expiry
        assert "hello" in str(call(app, "get_transcript", job_id=j.id))
        assert mgr.watch(URL)["job_id"] == j.id
    clock.value = expiry
    status = mgr.status(j.id)
    assert status["state"] == "READY" and status["excerpt"] == "hello"
    assert status["media_available"] is False and status["media_expires_at"] is None
    assert not j.source.exists() and j.size == mgr._size(j) == size - len(b"local video")
    assert "hello" in str(call(app, "get_transcript", job_id=j.id))
    clock.value += 2591999
    mgr.sweep()
    assert (root / "index/manifest.json").exists()
    clock.value += 1
    with pytest.raises(Failure, match="JOB_EXPIRED"):
        mgr.status(j.id)
    assert not root.exists() and original.read_bytes() == b"local video"


def test_frame_cache_restart_and_expiry(mgr, ready, clock, monkeypatch):
    j = ready()
    size = j.size
    clock.value += 1000
    app = tools.browser_tools(mgr)
    extract = tools.frames.extract_one
    calls = []

    def fallback(video, t, *args, **kwargs):
        calls.append(t)
        return t != 1 and extract(video, t, *args, **kwargs)

    monkeypatch.setattr(tools.frames, "extract_one", fallback)
    args = dict(job_id=j.id, timestamps=[1], resolution=320)
    first = call(app, "get_frames", **args)
    assert not first.is_error and calls == [1, .75]
    meta = json.loads(first.content[0].text)
    assert meta["requested_sec"] == 1 and meta["actual_sec"] < 1
    assert list(j.frames.values()) == [meta | {"resolution": 320}]
    assert j.size == mgr._size(j) > size
    expiry = clock.value + 1800
    clock.value += 1000
    repeat = call(app, "get_frames", job_id=j.id, range=dict(start_sec=0, end_sec=2),
                  resolution=320, max_frames=1)
    assert repeat.content == first.content and calls == [1, .75]
    assert mgr.status(j.id)["media_expires_at"] == expiry
    mgr.shutdown()
    restored = jobs.Manager(mgr.cfg, Fake())
    try:
        assert restored.status(j.id)["media_expires_at"] == expiry
        clock.value = expiry
        restored.sweep()
        assert not j.source.exists()
    finally:
        restored.shutdown()
    restored = jobs.Manager(mgr.cfg, Fake())
    try:
        restored.link.online.clear()
        app = tools.browser_tools(restored)
        assert restored.status(j.id)["state"] == "READY"
        assert "hello" in str(call(app, "get_transcript", job_id=j.id))
        assert call(app, "get_frames", **args).content == first.content
        for change in (dict(timestamps=[1, 2]), dict(resolution=640)):
            failure = call(app, "get_frames", **(args | change))
            assert failure.is_error and json.loads(failure.content[0].text)["error"]["code"] == "MEDIA_EXPIRED"
        assert calls == [1, .75] and restored.link.out.empty()
        clock.value += 2592000
        restored.sweep()
        assert not (mgr.base / j.id).exists()
    finally:
        restored.shutdown()


@pytest.mark.parametrize("missing", [False, True])
def test_legacy_ready(mgr, ready, clock, missing):
    j = ready()
    mgr.shutdown()
    path = mgr.base / j.id / "ready.json"
    old = json.loads(path.read_text(encoding="utf8"))
    old["key"] = "mux:player"
    path.write_text(json.dumps({k: old[k] for k in ("name", "info", "key", "cid", "title")}))
    expiry = clock.value + 1800
    clock.value += 1700
    os.utime(path, (clock.value, clock.value))
    if missing:
        j.source.unlink()
    restored = jobs.Manager(mgr.cfg, Fake())
    try:
        assert restored.watch("https://hlsjs.video-dev.org/demo/")["job_id"] == j.id
        assert restored.status(j.id)["media_expires_at"] == (None if missing else expiry)
        clock.value = expiry
        assert restored.status(j.id)["state"] == "READY"
        assert not j.source.exists()
    finally:
        restored.shutdown()


def test_concurrent_frame_read_across_deadline(mgr, ready, clock, monkeypatch):
    j = ready()
    started, release = threading.Event(), threading.Event()
    extract = tools.frames.extract_one
    calls = []

    def blocked(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return extract(*args, **kwargs)

    def picture():
        with mgr.read(j.id):
            return tools.pictures(mgr, j, [1], None, 1, 320)

    monkeypatch.setattr(tools.frames, "extract_one", blocked)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(picture)
        assert started.wait(5)
        clock.value += 1800
        second = pool.submit(picture)
        mgr.sweep()
        assert j.source.exists()
        release.set()
        assert first.result()[0] == second.result()[0]
    assert len(calls) == 1 and mgr.status(j.id)["media_expires_at"] == clock.value + 1800
    assert j.size == mgr._size(j)


def test_frame_quota_and_reader_protection(mgr, ready, clock):
    mgr.cfg = replace(mgr.cfg, media_ttl=10)
    j = ready()
    mgr.cfg = replace(mgr.cfg, capacity=j.size)
    result = call(tools.browser_tools(mgr), "get_frames", job_id=j.id, timestamps=[1])
    assert result.is_error and "QUOTA_EXCEEDED" in str(result)
    assert not j.frames and not list(j.source.parent.glob("*.jpg")) and mgr._size(j) == j.size
    with mgr.read(j.id):
        clock.value += 10
        mgr.sweep()
        assert j.source.exists()
    mgr.sweep(1)
    assert not j.source.exists() and j.id in mgr.tasks and j.size == mgr._size(j)


@pytest.mark.parametrize("url", [URL, "https://v.douyin.com/Abc/"])
def test_refresh_media(mgr, ready, clock, url):
    j = ready(url=url)
    app = tools.browser_tools(mgr)
    assert mgr.watch(url, refresh_media=True)["job_id"] == j.id
    clock.value += 1800
    mgr.link.online.clear()
    assert mgr.watch(url)["job_id"] == j.id
    assert "BRIDGE_OFFLINE" in str(call(app, "watch_video", url=url, refresh_media=True))
    mgr.link.online.set()
    assert call(app, "watch_video", url=url, refresh_media="true").is_error
    res = call(app, "watch_video", url=url, refresh_media=True)
    new = json.loads(res.content[0].text)["job_id"]
    assert new != j.id and mgr.watch(url, refresh_media=True)["job_id"] == new
    assert mgr.watch(url)["job_id"] == j.id
    ready(new)
    assert mgr.watch(url)["job_id"] == new
    assert mgr.status(j.id)["excerpt"] == "hello"
    mgr.shutdown()
    restored = jobs.Manager(mgr.cfg, Fake())
    try:
        assert restored.watch(url)["job_id"] == new
    finally:
        restored.shutdown()


@pytest.mark.parametrize("cancel", [True, False])
def test_interrupted_index_cleanup(mgr, ready, monkeypatch, cancel):
    def interrupt(j, root):
        folder = root / "index"
        folder.mkdir()
        for name in ("audio.wav", "audio.wav.json", "manifest.json.tmp", ".job.tmp"):
            (folder / name).write_bytes(b"partial")
        if cancel:
            mgr.cancel(j.id)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(mgr, "index", interrupt)
    jid = mgr.watch(URL)["job_id"]
    mgr.link.inbox.put(fixture(mgr, jid, VIDEO))
    assert wait(mgr, jid)["state"] == ("CANCELED" if cancel else "FAILED")
    assert not (mgr.base / jid).exists()


def test_export_requires_opt_in_and_explicit_request(mgr, ready, clock, tmp_path, monkeypatch):
    from kinolens.bridge import policy
    from kinolens.bridge.preferences import configure

    monkeypatch.setattr(policy, "CONFIG", tmp_path / "config.json")
    configure("install", downloads=mgr.cfg.downloads, workspace=mgr.cfg.workspace,
              extension=mgr.cfg.extension, ffprobe=mgr.cfg.ffprobe)
    j = ready()
    expiry = j.media_expires_at
    output = tmp_path / "用户导出"
    output.mkdir()
    args = dict(job_id=j.id, directory=str(output), confirm=True)
    assert call(tools.browser_tools(mgr), "export_media", **args).is_error
    configure("set", allow_media_export=True)
    mgr.cfg = Config.load()
    app = tools.browser_tools(mgr)
    assert "export_media" in {t.name for t in asyncio.run(app.list_tools())}
    assert not list(output.iterdir())
    for change in (dict(confirm=False), dict(confirm="true"), dict(directory=str(j.source.parent)),
                   dict(directory="relative"), dict(directory=str(tmp_path / "absent"))):
        assert call(app, "export_media", **(args | change)).is_error
    assert not list(output.iterdir())
    clock.value += 900
    result = call(app, "export_media", **args)
    exported = Path(json.loads(result.content[0].text)["path"])
    assert exported.parent == output and exported.read_bytes() == VIDEO.read_bytes()
    assert call(app, "export_media", **args).is_error  # no overwrite
    assert j.media_expires_at == expiry and j.size == mgr._size(j)
    configure("set", allow_media_export=False)
    assert "EXPORT_DISABLED" in str(call(app, "export_media", **args))
    configure("set", allow_media_export=True)
    clock.value = expiry
    assert "MEDIA_EXPIRED" in str(call(app, "export_media", **args))
    clock.value += mgr.cfg.ttl
    mgr.sweep()
    assert not j.source.parent.exists() and exported.read_bytes() == VIDEO.read_bytes()


def test_crash_cleanup_only_owned_files(mgr, ready):
    j = ready()
    mgr.shutdown()
    root = j.source.parent
    orphan = root / "frame-320-0000000000000000.jpg"
    for path in (orphan, root / "ready.tmp", root / "index/audio.wav"):
        path.write_bytes(b"partial")
    crashed = mgr.base / str(uuid.uuid4())
    (crashed / "index").mkdir(parents=True)
    (crashed / ".kinolens").write_text(crashed.name)
    for name in ("raw.webm", "video.m4s", "source.part.mp4", "stream.ts", "index/audio.wav", "ready.tmp"):
        (crashed / name).write_bytes(b"partial")
    unowned = mgr.base / str(uuid.uuid4())
    unowned.mkdir()
    local = unowned / "raw.mp4"
    local.write_bytes(b"mine")
    restored = jobs.Manager(mgr.cfg, Fake())
    try:
        assert restored.status(j.id)["state"] == "READY" and not orphan.exists()
        assert not (root / "ready.tmp").exists() and not (root / "index/audio.wav").exists()
        assert not crashed.exists() and local.read_bytes() == b"mine"
    finally:
        restored.shutdown()


def test_bili_stale_cid_eviction(mgr):
    from kinolens.bridge.jobs import Task
    url = "https://www.bilibili.com/video/BV1234567890/?p=2"
    cid_state = {"cid": "45"}
    mgr.cid_resolver = lambda bv, p: cid_state["cid"]
    jid = str(uuid.uuid4())
    root = mgr.base / jid
    root.mkdir(parents=True, exist_ok=True)
    (root / ".kinolens").write_text(jid)
    src = root / "source.mp4"
    src.write_bytes(b"x")
    (root / "ready.json").write_text("{}")
    with mgr.lock:
        mgr.tasks[jid] = Task(jid, "", "bili:BV1234567890:2", state="READY", cid="45", source=src)
    assert mgr.watch(url)["job_id"] == jid
    cid_state["cid"] = "99"
    jid2 = mgr.watch(url)["job_id"]
    assert jid2 != jid
    assert jid not in mgr.tasks


def test_policy_allows_hlsjs_demo_exact_only():
    from kinolens.bridge import policy
    assert policy.page("https://hlsjs.video-dev.org/demo/") == ("https://hlsjs.video-dev.org/demo/", None)
    with pytest.raises(policy.Failure) as exc:
        policy.page("https://hlsjs.video-dev.org/demo/?src=https://evil.example/a.m3u8")
    assert exc.value.code == "DOMAIN_NOT_ALLOWED"


@pytest.mark.skipif(os.name != "nt", reason="Windows named pipes")
def test_parallel_browsers(monkeypatch, tmp_path):
    from kinolens.bridge import policy
    from kinolens.bridge.preferences import configure
    monkeypatch.setattr(policy, "CONFIG", tmp_path / "config.json")
    real_address = ipc.address
    monkeypatch.setattr(ipc, "address", lambda: real_address() + ".test-" + str(os.getpid()))
    links, handles = [], []
    try:
        for browser, letter in (("Edge", "a"), ("Chrome", "b")):
            monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", browser)
            configure("install", downloads=tmp_path / browser, extension=letter * 32)
            links.append(ipc.Link(letter * 32))
        for i, browser in enumerate(("Edge", "Chrome")):
            monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", browser)
            cfg = Config.load()
            assert cfg.downloads == tmp_path / browser
            h = ipc.connect()
            handles.append(h)
            ipc.write_pipe(h, dict(v=1, type="HELLO", extension=cfg.extension))
            assert ipc.read_pipe(h)["type"] == "PING"
            ipc.write_pipe(h, dict(v=1, type="PONG"))
            assert links[i].online.wait(3)
        assert all(link.online.is_set() for link in links)
    finally:
        for handle in handles:
            handle.Close()
        for link in links:
            link.close()


def test_unsupported_platform_and_binary(monkeypatch, capsys):
    from kinolens import mcp_server
    from kinolens.vulkan import download
    monkeypatch.setattr(mcp_server, "_WIN", False)
    with pytest.raises(SystemExit):
        mcp_server.main(["--browser"])
    assert "requires Windows" in capsys.readouterr().err
    monkeypatch.setattr(download.sys, "platform", "linux")
    monkeypatch.setattr(download, "fetch", lambda *a, **k: pytest.fail("unexpected download"))
    with pytest.raises(RuntimeError, match="Windows x64"):
        download.install_binaries(force=True)

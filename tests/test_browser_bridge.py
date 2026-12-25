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
from pathlib import Path

import pytest

from yueying import ffm
from yueying.bridge import media, ipc, tools, jobs
from yueying.bridge.policy import Config, Failure, page

VIDEO = Path(__file__).resolve().parents[1] / "test-media" / "test_zh_small.mp4"
URL = "https://www.douyin.com/video/123"
probe = pytest.mark.skipif(not shutil.which("ffprobe"), reason="requires ffprobe")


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
                                 "https://www.bilibili.com/video/BV1234567890/?p=2&p=3", "file:///secret"])
def test_url(url):
    with pytest.raises(Failure, match="DOMAIN_NOT_ALLOWED"):
        page(url)


def test_canonical():
    b = "https://www.bilibili.com/video/BV1234567890/"
    assert page(b)[1] != page(b + "?p=2")[1]
    assert page(URL + "?extra=secret")[0] == URL
    assert page("https://v.douyin.com/Abc/")[1] is None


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
@probe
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


@probe
def test_dual(mgr, tmp_path):
    video, audio = tmp_path / "video.m4s", tmp_path / "audio.m4s"
    ff("-an", "-c", "copy", "-f", "mp4", video)
    ff("-vn", "-c", "copy", "-f", "mp4", audio)
    with pytest.raises(Failure):
        media.verify([audio], mgr.cfg, None, lambda: None)
    path, info = media.verify([video, audio], mgr.cfg, 24, lambda: None)
    assert info["has_audio"] and path.name == "source.mp4"


@probe
@pytest.mark.parametrize("kind", ["ts", "fmp4"])
def test_segmented(mgr, tmp_path, kind):
    pieces = hls(tmp_path, kind)
    c = media.Chunks(mgr.base, kind, 2**30, 262144)
    for packet in packets(pieces, kind):
        c.append(packet)
    path = c.finish(dict(seq=c.seq, parts=len(pieces), bytes=sum(map(len, pieces))))
    assert path.read_bytes() == b"".join(pieces)
    _, info = media.verify([path], mgr.cfg, 24, lambda: None, True)
    assert info["has_audio"]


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


@probe
@pytest.mark.parametrize("kind", ["silent", "direct", "dual", "ts", "fmp4"])
def test_pipeline(mgr, tmp_path, kind):
    if kind != "silent" and not os.getenv("YUEYING_BRIDGE_TEST_ASR"):
        pytest.skip("opt-in local Vulkan integration")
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


def test_bili_stale_cid_eviction(mgr):
    import uuid
    from yueying.bridge.jobs import Task
    url = "https://www.bilibili.com/video/BV1234567890/?p=2"
    cid_state = {"cid": "45"}
    mgr.cid_resolver = lambda bv, p: cid_state["cid"]
    jid = str(uuid.uuid4())
    root = mgr.base / jid
    root.mkdir(parents=True, exist_ok=True)
    (root / ".yueying").write_text(jid)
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
    from yueying.bridge import policy
    assert policy.page("https://hlsjs.video-dev.org/demo/") == ("https://hlsjs.video-dev.org/demo/", None)
    with pytest.raises(policy.Failure) as exc:
        policy.page("https://hlsjs.video-dev.org/demo/?src=https://evil.example/a.m3u8")
    assert exc.value.code == "DOMAIN_NOT_ALLOWED"

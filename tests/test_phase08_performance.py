"""Phase 08 tests: platform subtitles, audio-only, deferred video fetch, no re-ASR, cache compat."""
import asyncio
import json
import queue
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest

from kinolens import ffm
from kinolens.bridge import jobs, media, tools
from kinolens.bridge.policy import Config, Failure

VIDEO = Path(__file__).resolve().parents[1] / "test-media" / "test_zh_small.mp4"
BILI_URL = "https://www.bilibili.com/video/BV1234567890/?p=1"
BILI_KEY = "bili:BV1234567890:1"
BILI_CID = "778899"


class FakeLink:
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
            return self.inbox.get(timeout=0.03)
        except queue.Empty:
            return None

    def close(self):
        pass


@pytest.fixture
def mgr(tmp_path):
    m = jobs.Manager(Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32), FakeLink())
    yield m
    m.shutdown()


def wait_final(m, jid, timeout=60):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        st = m.status(jid)
        if st["state"] in jobs.FINAL:
            return st
        time.sleep(0.03)
    pytest.fail("timed out waiting for job " + jid)


def make_split_tracks(dst_dir: Path):
    dst_dir.mkdir(parents=True, exist_ok=True)
    v_path = dst_dir / "video.m4s"
    a_path = dst_dir / "audio.m4s"
    ff = ffm.ffmpeg_exe()
    subprocess.run([ff, "-nostdin", "-v", "error", "-i", str(VIDEO), "-an", "-c:v", "copy", "-f", "mp4", str(v_path)], check=True)
    subprocess.run([ff, "-nostdin", "-v", "error", "-i", str(VIDEO), "-vn", "-c:a", "copy", "-f", "mp4", str(a_path)], check=True)
    return v_path, a_path


def call(app, name, **args):
    return asyncio.run(app.call_tool(name, args))


def test_platform_subtitle_hit_skips_asr_and_video_download(mgr, monkeypatch):
    asr_calls = []
    monkeypatch.setattr(mgr, "index", lambda *a, **kw: asr_calls.append(a))

    app = tools.browser_tools(mgr)
    res = call(app, "watch_video", url=BILI_URL, media_mode="text_only")
    assert not res.is_error
    jid = json.loads(res.content[0].text)["job_id"]

    start_msg = mgr.link.out.get(timeout=5)
    assert start_msg["type"] == "START"
    assert start_msg["media_mode"] == "text_only"

    mgr.link.inbox.put({
        "type": "SUBTITLE_READY",
        "key": BILI_KEY,
        "cid": BILI_CID,
        "title": "B站字幕测试",
        "duration": 24.0,
        "subtitle": {
            "provider": "bilibili",
            "source_kind": "platform_manual",
            "language": "zh-CN",
            "language_doc": "中文（中国）",
            "bvid": "BV1234567890",
            "cid": BILI_CID,
            "part": 1,
            "segments": [
                {"start": 0.5, "end": 3.0, "text": "第一句人工字幕"},
                {"start": 3.2, "end": 6.0, "text": "第二句人工字幕"},
            ],
        },
    })

    st = wait_final(mgr, jid)
    assert st["state"] == "READY"
    assert asr_calls == []
    assert st["transcript_available"] is True
    assert st["video_available"] is False
    assert st["media_available"] is False
    assert st["media_state"] == "not_fetched"
    assert st["requires_media_reauthorization"] is False
    assert st["text_source"] == "subtitle"
    assert st["text_source_kind"] == "platform_manual"
    assert st["has_cached_frames"] is False

    # Transcript works immediately
    tr = json.loads(call(app, "get_transcript", job_id=jid).content[0].text)
    assert tr["segments"][0]["text"] == "第一句人工字幕"

    # get_frames clearly distinguishes VIDEO_NOT_FETCHED from MEDIA_EXPIRED
    fr = call(app, "get_frames", job_id=jid, timestamps=[2.0])
    assert fr.is_error
    assert json.loads(fr.content[0].text)["error"]["code"] == "VIDEO_NOT_FETCHED"


def test_wrong_cid_and_wrong_part_subtitle_rejected(mgr):
    for bad_sub in (
        {"bvid": "BV1234567890", "cid": "999999", "part": 1},  # wrong CID
        {"bvid": "BV1234567890", "cid": BILI_CID, "part": 2},  # wrong part
    ):
        res = mgr.watch(BILI_URL, media_mode="text_only")
        jid = res["job_id"]
        mgr.link.out.get(timeout=5)
        mgr.link.inbox.put({
            "type": "SUBTITLE_READY",
            "key": BILI_KEY,
            "cid": BILI_CID,
            "title": "错误字幕测试",
            "duration": 24.0,
            "subtitle": {
                "provider": "bilibili",
                "source_kind": "platform_auto",
                "language": "ai-zh",
                **bad_sub,
                "segments": [{"start": 0.0, "end": 2.0, "text": "错误归属字幕"}],
            },
        })
        st = wait_final(mgr, jid)
        assert st["state"] == "FAILED"
        assert st["error"]["code"] == "AMBIGUOUS_MEDIA"


def test_audio_only_fallback_then_deferred_video_fetch_skips_re_asr(mgr, monkeypatch):
    asr_calls = []

    def fake_index(j, root, source_override=None):
        asr_calls.append(str(source_override or j.source))
        jobs._write_manifest_atomic(
            root, source_override or j.source, j.info,
            [{"start": 0.0, "end": 5.0, "text": "本地音频转写结果"}],
            {"kind": "asr", "source_kind": "local_asr", "model": "q5_0", "device": "vulkan", "count": 1},
            title=j.title,
        )

    monkeypatch.setattr(mgr, "index", fake_index)
    app = tools.browser_tools(mgr)

    # Step 1: text_only with no subtitle -> extension delivers audio.m4s only
    res1 = call(app, "watch_video", url=BILI_URL, media_mode="text_only")
    jid1 = json.loads(res1.content[0].text)["job_id"]
    start1 = mgr.link.out.get(timeout=5)
    assert start1["media_mode"] == "text_only"

    dl1 = mgr.cfg.downloads / "agent-video-bridge" / jid1
    _, a1 = make_split_tracks(dl1)
    mgr.link.inbox.put({
        "type": "FILE_READY",
        "key": BILI_KEY,
        "cid": BILI_CID,
        "title": "纯文字音频回退",
        "duration": 24.0,
        "files": [{"path": str(a1), "name": "audio.m4s", "bytes": a1.stat().st_size, "id": 1, "cid": BILI_CID}],
    })
    st1 = wait_final(mgr, jid1)
    assert st1["state"] == "READY"
    assert len(asr_calls) == 1
    assert st1["transcript_available"] is True
    assert st1["video_available"] is False
    assert st1["media_state"] == "not_fetched"
    assert st1["text_source_kind"] == "local_asr"
    # Temporary audio.m4s should be cleaned up
    assert not (mgr.base / jid1 / "audio.m4s").exists()

    # Step 2: user later asks for frames -> watch_video(refresh_media=True) fetches video.m4s ONLY and skips ASR!
    res2 = call(app, "watch_video", url=BILI_URL, refresh_media=True, quality="ocr")
    assert not res2.is_error
    jid2 = json.loads(res2.content[0].text)["job_id"]
    assert jid2 != jid1
    start2 = mgr.link.out.get(timeout=5)
    while start2["type"] != "START":
        start2 = mgr.link.out.get(timeout=5)
    assert start2["media_mode"] == "video_only"
    assert start2["quality"] == "ocr"

    dl2 = mgr.cfg.downloads / "agent-video-bridge" / jid2
    v2, _ = make_split_tracks(dl2)
    mgr.link.inbox.put({
        "type": "FILE_READY",
        "key": BILI_KEY,
        "cid": BILI_CID,
        "title": "纯文字音频回退",
        "duration": 24.0,
        "files": [{"path": str(v2), "name": "video.m4s", "bytes": v2.stat().st_size, "id": 2, "cid": BILI_CID}],
    })
    st2 = wait_final(mgr, jid2)
    assert st2["state"] == "READY"
    # Critical: ASR was NOT run a second time!
    assert len(asr_calls) == 1
    assert st2["transcript_available"] is True
    assert st2["video_available"] is True
    assert st2["media_state"] == "available"
    assert st2["excerpt"] == "本地音频转写结果"

    # Frame extraction now succeeds!
    fr = call(app, "get_frames", job_id=jid2, timestamps=[2.0])
    assert not fr.is_error
    st2_after = mgr.status(jid2)
    assert st2_after["has_cached_frames"] is True


def test_full_video_with_attached_platform_subtitle_skips_asr(mgr, monkeypatch):
    asr_calls = []
    monkeypatch.setattr(mgr, "index", lambda *a, **kw: asr_calls.append(a))

    res = mgr.watch(BILI_URL, media_mode="full", quality="standard")
    jid = res["job_id"]
    mgr.link.out.get(timeout=5)
    dl = mgr.cfg.downloads / "agent-video-bridge" / jid
    v, a = make_split_tracks(dl)
    mgr.link.inbox.put({
        "type": "FILE_READY",
        "key": BILI_KEY,
        "cid": BILI_CID,
        "title": "完整视频带AI字幕",
        "duration": 24.0,
        "files": [
            {"path": str(v), "name": "video.m4s", "bytes": v.stat().st_size, "id": 1, "cid": BILI_CID},
            {"path": str(a), "name": "audio.m4s", "bytes": a.stat().st_size, "id": 2, "cid": BILI_CID},
        ],
        "subtitle": {
            "provider": "bilibili",
            "source_kind": "platform_auto",
            "language": "ai-zh",
            "bvid": "BV1234567890",
            "cid": BILI_CID,
            "part": 1,
            "segments": [{"start": 1.0, "end": 4.0, "text": "平台AI字幕直接建索引"}],
        },
    })
    st = wait_final(mgr, jid)
    assert st["state"] == "READY"
    assert asr_calls == []
    assert st["video_available"] is True
    assert st["transcript_available"] is True
    assert st["text_source_kind"] == "platform_auto"


def test_legacy_cache_compatibility_and_quality_validation(tmp_path):
    cfg = Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32)
    jobs_dir = cfg.workspace / "jobs"
    jid = str(uuid.uuid4())
    root = jobs_dir / jid
    (root / "index").mkdir(parents=True)
    (root / ".kinolens").write_text(jid)
    src = root / "raw.mp4"
    shutil.copyfile(VIDEO, src)
    # Legacy manifest + ready.json without media_state
    manifest_data = {
        "schema": 2,
        "source": str(src),
        "duration": 24.0,
        "width": 640,
        "height": 360,
        "has_audio": True,
        "text_source": {"kind": "asr", "model": "small", "device": "vulkan"},
        "segments": [{"start": 0.0, "end": 2.0, "text": "旧缓存文字"}],
    }
    (root / "index" / "manifest.json").write_text(json.dumps(manifest_data), encoding="utf8")
    ready_data = {
        "key": "dy:123",
        "title": "旧任务",
        "cid": "",
        "info": {"duration": 24.0, "width": 640, "height": 360, "has_audio": True},
        "name": "raw.mp4",
        "media_expires_at": time.time() + 1800,
        "frames": {},
    }
    (root / "ready.json").write_text(json.dumps(ready_data), encoding="utf8")

    m = jobs.Manager(cfg, FakeLink())
    try:
        st = m.status(jid)
        assert st["state"] == "READY"
        assert st["media_state"] == "available"
        assert st["transcript_available"] is True
        assert st["video_available"] is True
        assert st["text_source_kind"] == "local_asr"
        assert st["requires_media_reauthorization"] is False

        # Invalid quality rejected
        with pytest.raises(Failure, match="INVALID_ARGUMENT"):
            m.watch(BILI_URL, quality="ultra_8k_invalid")
    finally:
        m.shutdown()


def test_h3_refresh_pins_source_transcript_against_sweep_and_forbids_silent_index_fallback(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32, capacity=500_000)
    m = jobs.Manager(cfg, FakeLink())
    asr_calls = []
    monkeypatch.setattr(m, "index", lambda *a, **kw: asr_calls.append(a))
    try:
        # Step 1: Create a READY text_only job via subtitle
        res1 = m.watch(BILI_URL, media_mode="text_only")
        jid1 = res1["job_id"]
        m.link.out.get(timeout=5)
        m.link.inbox.put({
            "type": "SUBTITLE_READY",
            "key": BILI_KEY,
            "cid": BILI_CID,
            "title": "防回收测试",
            "duration": 24.0,
            "subtitle": {
                "provider": "bilibili",
                "source_kind": "platform_manual",
                "language": "zh-CN",
                "bvid": "BV1234567890",
                "cid": BILI_CID,
                "part": 1,
                "segments": [{"start": 1.0, "end": 3.0, "text": "受保护的旧字幕"}],
            },
        })
        st1 = wait_final(m, jid1)
        assert st1["state"] == "READY"
        # Step 2: Start refresh_media=True; verified transcript is snapshotted without pinning jid1
        res2 = m.watch(BILI_URL, refresh_media=True)
        jid2 = res2["job_id"]
        m.link.out.get(timeout=5)
        assert m.tasks[jid1].has_active_leases() is False
        assert m.tasks[jid2].reuse_transcript_snapshot is not None

        # Make jid1 look expired/old and trigger sweep() while refresh is in-flight -> jid1 CAN be evicted,
        # yet jid2 still preserves the snapshotted transcript without losing it!
        m.tasks[jid1].used = time.time() - cfg.ttl - 100
        m.sweep()
        assert jid1 not in m.tasks

        # Complete refresh -> reuses snapshotted transcript without running ASR
        dl = cfg.downloads / "agent-video-bridge" / jid2
        v2, _ = make_split_tracks(dl)
        m.link.inbox.put({
            "type": "FILE_READY",
            "key": BILI_KEY,
            "cid": BILI_CID,
            "title": "防回收测试",
            "duration": 24.0,
            "files": [{"path": str(v2), "name": "video.m4s", "bytes": v2.stat().st_size, "id": 1, "cid": BILI_CID}],
        })
        st2 = wait_final(m, jid2)
        assert st2["state"] == "READY"
        assert asr_calls == []
        assert st2["excerpt"] == "受保护的旧字幕"

        # Step 3: If reuse fails at indexing time (e.g. CID changed mid-refresh), MUST fail explicitly
        # with INDEX_FAILED and never silently fall back to index()!
        m.tasks[jid2].media_expires_at = time.time() - 10
        m.tasks[jid2].media_state = "expired"
        res3 = m.watch(BILI_URL, refresh_media=True)
        jid3 = res3["job_id"]
        m.link.out.get(timeout=5)
        dl3 = cfg.downloads / "agent-video-bridge" / jid3
        v3, _ = make_split_tracks(dl3)
        m.link.inbox.put({
            "type": "FILE_READY",
            "key": BILI_KEY,
            "cid": "999999999",
            "title": "防回退测试",
            "duration": 24.0,
            "files": [{"path": str(v3), "name": "video.m4s", "bytes": v3.stat().st_size, "id": 2, "cid": "999999999"}],
        })
        st3 = wait_final(m, jid3)
        assert st3["state"] == "FAILED"
        assert st3["error"]["code"] == "INDEX_FAILED"
        assert st3["media_state"] == "failed"  # L1 check too!
        assert asr_calls == []
    finally:
        m.shutdown()


def test_h4_m3_l1_diag_allowlist_subtitle_bounds_and_terminal_media_state(mgr):
    # H4: _sanitize_diag strips URL paths, page titles, rawErr, and unknown fields
    sanitized = jobs._sanitize_diag({
        "stage": "SNIFFING",
        "errCode": "AMBIGUOUS_MEDIA",
        "rawErr": "leaked https://secret.example.com/token=xyz",
        "tabStatus": "complete",
        "obsCount": 1,
        "obsSummary": [{"host": "upos-sz-estgcos.bilivideo.com", "path": "/signed/secret", "type": "video/mp4", "status": 206, "reqType": "media"}],
        "dom": {
            "host": "www.bilibili.com",
            "href": "https://www.bilibili.com/video/BV1234567890?t=1",
            "title": "Sensitive Title",
            "visState": "hidden",
            "readyState": "complete",
            "videoCount": 1,
            "videos": [{"rs": 4, "ns": 1, "paused": False, "muted": True, "w": 640, "h": 360, "vw": 640, "vh": 360, "vis": "visible", "dur": 10.0, "srcKind": "https", "srcHost": "upos-sz-estgcos.bilivideo.com", "srcPathPrefix": "/secret/prefix", "enc": False}],
        },
    })
    dumped = json.dumps(sanitized, ensure_ascii=False)
    assert "rawErr" not in dumped
    assert "secret" not in dumped
    assert "Sensitive Title" not in dumped
    assert "srcPathPrefix" not in dumped
    assert sanitized["errCode"] == "AMBIGUOUS_MEDIA"

    # M3: _validate_subtitle rejects segments starting >= duration and non-string text, clamps tail end
    bad_oob = {
        "provider": "bilibili", "source_kind": "platform_auto", "bvid": "BV1234567890", "cid": BILI_CID, "part": 1,
        "segments": [{"start": 31.0, "end": 32.0, "text": "beyond video"}],
    }
    assert jobs._validate_subtitle(bad_oob, BILI_KEY, BILI_CID, 30.0) is None
    bad_obj = {
        "provider": "bilibili", "source_kind": "platform_auto", "bvid": "BV1234567890", "cid": BILI_CID, "part": 1,
        "segments": [{"start": 1.0, "end": 2.0, "text": {"bad": 1}}],
    }
    assert jobs._validate_subtitle(bad_obj, BILI_KEY, BILI_CID, 30.0) is None
    tail_sub = {
        "provider": "bilibili", "source_kind": "platform_auto", "bvid": "BV1234567890", "cid": BILI_CID, "part": 1,
        "segments": [{"start": 29.0, "end": 30.5, "text": "tail line"}],
    }
    res = jobs._validate_subtitle(tail_sub, BILI_KEY, BILI_CID, 30.0)
    assert res is not None and res[0][0]["end"] == 30.0

    # L1: CANCELED job reports media_state == "canceled" (never "pending" or "refreshing")
    res_c = mgr.watch(BILI_URL, media_mode="text_only")
    jid_c = res_c["job_id"]
    mgr.cancel(jid_c)
    st_c = wait_final(mgr, jid_c)
    assert st_c["state"] == "CANCELED"
    assert st_c["media_state"] == "canceled"


def test_m5_empty_transcript_ready_cache_does_not_fail_upgrade(tmp_path):
    """M5: READY cache with empty segments (silent/no-subtitle video) must not be set as reuse_transcript_from."""
    cfg = Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32)
    m = jobs.Manager(cfg, FakeLink())
    try:
        jid_empty = str(uuid.uuid4())
        root = m.base / jid_empty
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid_empty, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
        info = {"duration": 10.0, "width": 640, "height": 360, "has_audio": False}
        jobs._write_manifest_atomic(root, src, info, [], {"kind": "none"}, title="Silent")
        t_empty = jobs.Task(
            jid_empty, "", BILI_KEY, state="READY", title="Silent", cid=BILI_CID,
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with m.lock:
            m.tasks[jid_empty] = t_empty
            m._persist(t_empty, t_empty.media_expires_at, {})

        # Upgrading to 720p must NOT set reuse_transcript_from and must stay in full mode
        up = m.watch(BILI_URL, quality="720p")
        t_up = m.tasks[up["job_id"]]
        assert t_up.reuse_transcript_from is None
        assert t_up.reuse_transcript_snapshot is None
        assert t_up.media_mode == "full"
    finally:
        m.shutdown()


def test_m6_upgrade_under_tight_quota_evicts_old_media_and_reuses_transcript(tmp_path, monkeypatch):
    """M6: Transcript snapshot lets sweep() evict old media under tight quota without false QUOTA_EXCEEDED."""
    # Capacity 400KB; old media is 250KB; new download reserves 300KB -> fits only if old media can be evicted!
    cfg = Config(tmp_path / "downloads", tmp_path / "workspace", "a" * 32, capacity=400_000)
    m = jobs.Manager(cfg, FakeLink())
    asr_calls = []
    monkeypatch.setattr(m, "index", lambda *a, **kw: asr_calls.append(a))
    try:
        jid_old = str(uuid.uuid4())
        root = m.base / jid_old
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid_old, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 250_000)
        info = {"duration": 24.0, "width": 640, "height": 360, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.5, "end": 3.0, "text": "高配额压力下仍可复用"}],
            {"kind": "subtitle", "source_kind": "platform_manual", "provider": "bilibili", "language": "zh-CN", "count": 1},
            title="TightQuota",
        )
        t_old = jobs.Task(
            jid_old, "", BILI_KEY, state="READY", title="TightQuota", cid=BILI_CID,
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with m.lock:
            m.tasks[jid_old] = t_old
            m._persist(t_old, t_old.media_expires_at, {})

        # Start 720p upgrade -> snapshots transcript without pinning t_old
        up = m.watch(BILI_URL, quality="720p")
        jid_new = up["job_id"]
        m.link.out.get(timeout=5)
        assert not m.tasks[jid_old].has_active_leases()

        # Simulate tight download reservation (300KB): sweep() MUST evict jid_old instead of raising QUOTA_EXCEEDED!
        m.sweep(reserve=300_000)
        assert jid_old not in m.tasks

        # Complete upgrade -> still reuses snapshotted transcript with zero ASR!
        dl = cfg.downloads / "agent-video-bridge" / jid_new
        v2, _ = make_split_tracks(dl)
        m.link.inbox.put({
            "type": "FILE_READY",
            "key": BILI_KEY,
            "cid": BILI_CID,
            "title": "TightQuota",
            "duration": 24.0,
            "files": [{"path": str(v2), "name": "video.m4s", "bytes": v2.stat().st_size, "id": 1, "cid": BILI_CID}],
        })
        st = wait_final(m, jid_new)
        assert st["state"] == "READY"
        assert asr_calls == []
        assert st["excerpt"] == "高配额压力下仍可复用"
    finally:
        m.shutdown()

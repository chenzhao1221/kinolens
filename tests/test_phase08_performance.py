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

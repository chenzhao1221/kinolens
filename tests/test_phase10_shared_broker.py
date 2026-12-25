"""Phase 10 shared local Broker acceptance tests (isolated pipes, configs & workspaces).

Covers all 15 scenarios without touching live Edge/WorkBuddy runtime environments.
"""
import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from kinolens.bridge import broker, ipc, jobs, media, policy, tools
from kinolens.bridge.policy import Config, Failure

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows Named Pipe shared Broker")


def _write_test_config(tmp_path: Path, *, allow_export: bool = False, media_ttl: int = 1800,
                       ttl: int = 3600, capacity: int = 512 * 1024 * 1024) -> tuple[Path, Config]:
    ws = tmp_path / "workspace"
    dl = tmp_path / "downloads"
    ws.mkdir(parents=True, exist_ok=True)
    dl.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "config.json"
    data = {
        "extension": "a" * 32,
        "workspace": str(ws),
        "downloads": str(dl),
        "allow_media_export": allow_export,
        "ttl": ttl,
        "media_ttl": media_ttl,
        "limit": 128 * 1024 * 1024,
        "capacity": capacity,
        "chunk": 262144,
    }
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    return cfg_path, Config.parse(data)


def _unique_suffix(tag: str) -> str:
    return f"p10-{tag}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _isolated_env(cfg_path: Path, suffix: str, *, idle_seconds: str = "15") -> dict[str, str]:
    env = dict(os.environ)
    env["KINOLENS_BRIDGE_CONFIG"] = str(cfg_path)
    env["KINOLENS_BRIDGE_PIPE_SUFFIX"] = suffix
    env["KINOLENS_BRIDGE_BROWSER"] = "Edge"
    env["KINOLENS_BROKER_IDLE_SECONDS"] = idle_seconds
    return env


def _pid_alive(pid: int) -> bool:
    import win32api
    import win32con
    import win32process
    try:
        h = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    except Exception:
        return False
    try:
        code = win32process.GetExitCodeProcess(h)
        return code == 259  # STILL_ACTIVE
    finally:
        win32api.CloseHandle(h)


def _terminate_pid(pid: int):
    import win32api
    import win32con
    import win32process
    try:
        h = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, int(pid))
    except Exception:
        return
    try:
        win32process.TerminateProcess(h, 1)
    except Exception:
        pass
    finally:
        win32api.CloseHandle(h)


def _hidden_subprocess_kwargs() -> dict:
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": subprocess.CREATE_NO_WINDOW, "startupinfo": si}


def _make_sample_video(path: Path, *, width: int = 640, height: int = 360, duration: float = 2.0):
    """Generate a valid local MP4 test video using FFmpeg (offline, fast)."""
    from kinolens import ffm
    cmd = [
        ffm.ffmpeg_exe(), "-y", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=10:duration={duration}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, **_hidden_subprocess_kwargs())


class FakeLink:
    """In-process fake Link for deterministic multi-client Broker & Manager tests."""
    def __init__(self, *, delay: float = 0.05, auto_mode: str = "subtitle"):
        self.online = threading.Event()
        self.online.set()
        self.native_connected = threading.Event()
        self.native_connected.set()
        self.status_provider = None
        self.started: list[dict] = []
        self.canceled: list[tuple[str, int]] = []
        self.delay = delay
        self.auto_mode = auto_mode
        self.gate: threading.Event | None = None
        self._lock = threading.Lock()
        self._q = None
        self._abort = None
        self.active = None

    def begin(self, job_id, attempt):
        import queue as _q
        self._q = _q.Queue(16)
        self._abort = threading.Event()
        self.active = (job_id, attempt, self._q, self._abort)

    def send(self, msg):
        if msg["type"] == "START":
            with self._lock:
                self.started.append(msg)
            threading.Thread(target=self._respond, args=(msg,), daemon=True).start()
        elif msg["type"] == "CANCEL":
            with self._lock:
                self.canceled.append((msg["job_id"], msg["attempt"]))
            if self._q is not None:
                self._q.put({"v": 1, "type": "CANCELED", "job_id": msg["job_id"], "attempt": msg["attempt"]})

    def _respond(self, msg):
        if self.gate is not None:
            self.gate.wait(5)
        if self.delay:
            time.sleep(self.delay)
        if self._q is None:
            return
        url = msg["url"]
        key = policy.page(url)[1] or "dy:123456"
        cid = "1001" if key.endswith(":1") else "2002"
        if self.auto_mode == "subtitle" and key.startswith("bili:"):
            bv = key.split(":")[1]
            part = int(key.split(":")[2])
            self._q.put({
                "v": 1, "type": "SUBTITLE_READY",
                "job_id": msg["job_id"], "attempt": msg["attempt"],
                "key": key, "cid": cid, "title": f"Title-{key}", "duration": 10.0,
                "subtitle": {
                    "bvid": bv, "cid": cid, "page": part,
                    "source_kind": "platform_manual", "lang": "zh-CN",
                    "segments": [{"start": 0.0, "end": 5.0, "text": f"hello from {key}"}],
                },
            })

    def next(self, timeout=0.1):
        import queue as _q
        try:
            return self._q.get(timeout=timeout)
        except _q.Empty:
            return None

    def close(self):
        self.online.clear()


def _wait_ready(client: broker.BrokerClient, jid: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = client.status(jid)
        if st["state"] in jobs.FINAL:
            return st
        time.sleep(0.05)
    raise TimeoutError(f"job {jid} did not finish in time")


# ---------------------------------------------------------------------------
# Scenarios 1, 2, 6: Multi-process concurrent startup, 5-client cold start,
# and empirical Windows detached Broker survival after first client exits.
# ---------------------------------------------------------------------------

def test_scenarios_1_2_6_multiprocess_cold_start_and_detached_survival(tmp_path):
    cfg_path, _ = _write_test_config(tmp_path)
    suffix = _unique_suffix("cold5")
    env = _isolated_env(cfg_path, suffix, idle_seconds="15")

    client_script = (
        "import json, sys; "
        "from kinolens.bridge.policy import Config; "
        "from kinolens.bridge.broker import BrokerClient; "
        "c = BrokerClient(Config.load()); "
        "res = c.call('ping'); "
        "print(json.dumps({'broker_pid': c.broker_pid, 'session_id': c.session_id, 'ok': res['ok']})); "
        "sys.stdout.flush(); "
        "c.shutdown()"
    )

    broker_pid = None
    try:
        # Scenario 2: 5 clients cold-start simultaneously -> exactly ONE Broker.
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", client_script],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, **_hidden_subprocess_kwargs(),
            )
            for _ in range(5)
        ]
        results = []
        for p in procs:
            out, err = p.communicate(timeout=20)
            assert p.returncode == 0, f"client failed: {err}"
            results.append(json.loads(out.strip()))

        pids = {r["broker_pid"] for r in results}
        assert len(pids) == 1, f"expected exactly 1 Broker PID, got {pids}"
        broker_pid = next(iter(pids))
        assert all(r["ok"] is True for r in results)
        assert len({r["session_id"] for r in results}) == 5

        # Scenario 6: All 5 spawning clients (including the first one) have exited and closed stdio.
        # Verify the detached Broker is STILL alive on Windows and serves a new client!
        time.sleep(0.3)
        assert _pid_alive(broker_pid), "Broker died after first spawning client exited!"

        # Scenario 1: Two more independent MCP processes start simultaneously and share the live Broker.
        p_a = subprocess.Popen(
            [sys.executable, "-c", client_script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, **_hidden_subprocess_kwargs(),
        )
        p_b = subprocess.Popen(
            [sys.executable, "-c", client_script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, **_hidden_subprocess_kwargs(),
        )
        out_a, err_a = p_a.communicate(timeout=15)
        out_b, err_b = p_b.communicate(timeout=15)
        assert p_a.returncode == 0, err_a
        assert p_b.returncode == 0, err_b
        assert json.loads(out_a.strip())["broker_pid"] == broker_pid
        assert json.loads(out_b.strip())["broker_pid"] == broker_pid
    finally:
        if broker_pid is not None:
            _terminate_pid(broker_pid)


# ---------------------------------------------------------------------------
# Scenarios 3, 4, 5, 7: Dedup, fair queueing, shared cancel, session isolation
# (no blind job_id guessing), and abnormal client disconnect cleanup.
# ---------------------------------------------------------------------------

def test_scenarios_3_4_5_7_sharing_queueing_cancel_and_disconnect(tmp_path, monkeypatch):
    cfg_path, cfg = _write_test_config(tmp_path)
    suffix = _unique_suffix("share")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)

    gate = threading.Event()
    link = FakeLink(delay=0.05)
    link.gate = gate
    brk = broker.Broker(cfg, link=link, idle_seconds=30)
    try:
        c1 = broker.BrokerClient(cfg, auto_start=False)
        c2 = broker.BrokerClient(cfg, auto_start=False)
        c3 = broker.BrokerClient(cfg, auto_start=False)
        try:
            url1 = "https://www.bilibili.com/video/BV1234567890/?p=1"
            url2 = "https://www.bilibili.com/video/BV1234567890/?p=2"

            # Scenario 3: Two clients submit the same video -> single acquisition task.
            r1 = c1.watch(url1, media_mode="text_only")
            r2 = c2.watch(url1, media_mode="text_only")
            assert r1["job_id"] == r2["job_id"]
            jid1 = r1["job_id"]

            # Blind job_id guessing by unauthorized client c3 MUST be rejected!
            with pytest.raises(Failure) as exc_guess:
                c3.status(jid1)
            assert exc_guess.value.code == "JOB_EXPIRED"
            with pytest.raises(Failure) as exc_cancel:
                c3.cancel(jid1)
            assert exc_cancel.value.code == "JOB_EXPIRED"

            # Scenario 4: Another video queues behind jid1 with fair queue_position feedback.
            r3 = c3.watch(url2, media_mode="text_only")
            jid2 = r3["job_id"]
            assert jid2 != jid1
            st2 = c3.status(jid2)
            assert st2["state"] == "QUEUED"
            assert st2["queue_position"] == 1
            assert st2["queued_count"] == 1

            # Scenario 5: c1 cancels shared jid1 -> c2's shared request stays alive!
            c1.cancel(jid1)
            st_c2 = c2.status(jid1)
            assert st_c2["state"] not in ("CANCELED", "FAILED")

            # Release gate so jid1 and jid2 complete in FIFO order.
            gate.set()
            done1 = _wait_ready(c2, jid1)
            done2 = _wait_ready(c3, jid2)
            assert done1["state"] == "READY"
            assert done2["state"] == "READY"
            assert len([m for m in link.started if m["url"] == url1]) == 1
            assert len([m for m in link.started if m["url"] == url2]) == 1

            # Scenario 7: Abrupt disconnect of a solo subscriber cancels its in-flight job
            # without affecting another client.
            gate.clear()
            url3 = "https://www.bilibili.com/video/BV9999999999/?p=1"
            r_solo = c1.watch(url3, media_mode="text_only")
            jid_solo = r_solo["job_id"]
            # Simulate abrupt client crash by closing raw pipe handle without graceful shutdown.
            c1._handle.Close()
            c1._handle = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if brk.manager.tasks[jid_solo].cancel.is_set():
                    break
                time.sleep(0.05)
            assert brk.manager.tasks[jid_solo].cancel.is_set()
            # c2 is completely unaffected and can still read jid1's transcript.
            tr = c2.get_transcript(jid1)
            assert "hello from bili:BV1234567890:1" in tr["segments"][0]["text"]
            gate.set()
        finally:
            c1.shutdown()
            c2.shutdown()
            c3.shutdown()
    finally:
        gate.set()
        brk.shutdown()


# ---------------------------------------------------------------------------
# Scenarios 8 & 14: Broker abnormal kill -> auto-respawn + disk cache recovery,
# and idle auto-exit -> subsequent auto-respawn.
# ---------------------------------------------------------------------------

def test_scenarios_8_and_14_broker_crash_recovery_and_idle_exit(tmp_path, monkeypatch):
    cfg_path, cfg = _write_test_config(tmp_path)
    suffix = _unique_suffix("life")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)
    monkeypatch.setenv("KINOLENS_BROKER_IDLE_SECONDS", "0.6")

    # Seed a valid disk cache entry (ready.json + manifest.json) so we also verify cache recovery!
    base = cfg.workspace / "jobs"
    jid_disk = str(uuid.uuid4())
    root = base / jid_disk
    (root / "index").mkdir(parents=True, exist_ok=True)
    (root / ".kinolens").write_text(jid_disk, encoding="utf-8")
    jobs._write_manifest_atomic(
        root, None,
        {"duration": 12.0, "width": 0, "height": 0, "has_audio": True, "has_video": False},
        [{"start": 0.0, "end": 4.0, "text": "restored from disk"}],
        {"kind": "subtitle", "source_kind": "platform_manual"},
        title="Disk Cached",
    )
    (root / "ready.json").write_text(json.dumps({
        "key": "bili:BV1111111111:1", "title": "Disk Cached", "cid": "111",
        "info": {"duration": 12.0, "width": 0, "height": 0, "has_audio": True, "has_video": False},
        "name": None, "media_expires_at": None, "media_state": "not_fetched",
        "media_mode": "text_only", "quality": "standard", "frames": {}, "page_id": "",
    }), encoding="utf-8")

    pid1 = pid2 = pid3 = None
    try:
        c = broker.BrokerClient(cfg)
        pid1 = c.broker_pid
        assert pid1 is not None and _pid_alive(pid1)
        # Disk cache hit works immediately without needing browser online!
        hit = c.watch("https://www.bilibili.com/video/BV1111111111/?p=1", media_mode="text_only")
        assert hit["job_id"] == jid_disk and hit["state"] == "READY"
        assert "restored from disk" in c.get_transcript(jid_disk)["segments"][0]["text"]

        # Scenario 8: Kill Broker abnormally -> client auto-respawns a new Broker and recovers disk cache!
        _terminate_pid(pid1)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and _pid_alive(pid1):
            time.sleep(0.05)
        assert not _pid_alive(pid1)

        hit2 = c.watch("https://www.bilibili.com/video/BV1111111111/?p=1", media_mode="text_only")
        pid2 = c.broker_pid
        assert pid2 != pid1 and _pid_alive(pid2)
        assert hit2["job_id"] == jid_disk and hit2["state"] == "READY"

        # Scenario 14: Disconnect last client -> Broker auto-exits after idle timeout (0.6s)!
        c.shutdown()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _pid_alive(pid2):
            time.sleep(0.1)
        assert not _pid_alive(pid2), f"Broker pid {pid2} did not auto-exit after idle timeout"

        # Subsequent client auto-respawns a fresh Broker (pid3 != pid2).
        c_new = broker.BrokerClient(cfg)
        try:
            pid3 = c_new.broker_pid
            assert pid3 != pid2 and _pid_alive(pid3)
            assert c_new.call("ping")["ok"] is True
        finally:
            c_new.shutdown()
    finally:
        for p in (pid1, pid2, pid3):
            if p is not None:
                _terminate_pid(p)


# ---------------------------------------------------------------------------
# Scenario 9: Browser / Native Host disconnects & reconnects cleanly.
# ---------------------------------------------------------------------------

def test_scenario_9_browser_reconnect_without_restart_loop(tmp_path, monkeypatch):
    cfg_path, cfg = _write_test_config(tmp_path)
    suffix = _unique_suffix("reconn")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)

    brk = broker.Broker(cfg, idle_seconds=30)
    try:
        # First Native Host connection
        h1 = ipc.connect()
        ipc.write_pipe(h1, {"v": 1, "type": "HELLO", "extension": cfg.extension})
        assert ipc.read_pipe(h1)["type"] == "PING"
        ipc.write_pipe(h1, {"v": 1, "type": "PONG"})
        assert brk.link.online.wait(3)
        st1 = ipc.probe_status(cfg.extension)
        assert st1["state"] == "online" and st1["mode"] == "broker" and st1["native_host_connected"] is True

        # Simulate browser restart: disconnect h1
        h1.Close()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and brk.link.online.is_set():
            time.sleep(0.05)
        assert not brk.link.online.is_set()
        st_off = ipc.probe_status(cfg.extension)
        assert st_off["state"] == "offline" and st_off["mode"] == "broker"

        # Reconnect new Native Host h2 -> Link recovers cleanly!
        h2 = ipc.connect()
        try:
            ipc.write_pipe(h2, {"v": 1, "type": "HELLO", "extension": cfg.extension})
            assert ipc.read_pipe(h2)["type"] == "PING"
            ipc.write_pipe(h2, {"v": 1, "type": "PONG"})
            assert brk.link.online.wait(3)
            st2 = ipc.probe_status(cfg.extension)
            assert st2["state"] == "online" and st2["extension_online"] is True
        finally:
            h2.Close()
    finally:
        brk.shutdown()


# ---------------------------------------------------------------------------
# Scenarios 10 & 11: Concurrent transcript/frame reads, large multi-frame
# retrieval << 900KB IPC limit, AND cache-sweep race protection via read-lease!
# ---------------------------------------------------------------------------

def test_scenarios_10_and_11_concurrent_frames_ipc_cap_and_sweep_race(tmp_path, monkeypatch):
    cfg_path, cfg = _write_test_config(tmp_path)
    suffix = _unique_suffix("frames")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)

    link = FakeLink()
    brk = broker.Broker(cfg, link=link, idle_seconds=30)
    try:
        # Seed a real READY video job with a 1280x720 MP4
        jid = str(uuid.uuid4())
        root = brk.manager.base / jid
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid, encoding="utf-8")
        src = root / "source.mp4"
        _make_sample_video(src, width=1280, height=720, duration=3.0)
        info = {"duration": 3.0, "width": 1280, "height": 720, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.0, "end": 3.0, "text": "concurrent frame test"}],
            {"kind": "asr", "source_kind": "local_asr"},
            title="HD Video",
        )
        t_obj = jobs.Task(
            jid, "", "dy:777777", state="READY", title="HD Video",
            source=src, info=info, progress=1, media_mode="full", quality="720p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with brk.manager.lock:
            brk.manager.tasks[jid] = t_obj
            brk.manager._persist(t_obj, t_obj.media_expires_at, {})

        # Spy on ipc.encode to prove EVERY IPC message stays tiny << 900,000 B even for 10 HD frames!
        max_ipc_bytes = [0]
        orig_encode = ipc.encode

        def _spy_encode(msg):
            raw = orig_encode(msg)
            max_ipc_bytes[0] = max(max_ipc_bytes[0], len(raw))
            return raw

        monkeypatch.setattr(ipc, "encode", _spy_encode)

        c1 = broker.BrokerClient(cfg, auto_start=False)
        c2 = broker.BrokerClient(cfg, auto_start=False)
        try:
            assert c1.watch("https://www.douyin.com/video/777777")["job_id"] == jid
            assert c2.watch("https://www.douyin.com/video/777777")["job_id"] == jid

            # Scenario 10 & 11: Concurrent transcript + 10 HD (1280px) frame reads across 2 clients.
            ts_list = [0.2 + i * 0.25 for i in range(10)]
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                f_tr1 = ex.submit(c1.get_transcript, jid)
                f_tr2 = ex.submit(c2.get_transcript, jid)
                f_fr1 = ex.submit(c1.get_frames, jid, ts_list, None, 10, 1280)
                f_fr2 = ex.submit(c2.get_frames, jid, ts_list[:6], None, 6, 960)
                assert "concurrent frame test" in f_tr1.result()["segments"][0]["text"]
                assert "concurrent frame test" in f_tr2.result()["segments"][0]["text"]
                imgs1 = f_fr1.result()
                imgs2 = f_fr2.result()

            assert len(imgs1) == 20  # 10 (meta, Image) pairs
            assert len(imgs2) == 12  # 6 (meta, Image) pairs
            assert max_ipc_bytes[0] < 10_000, f"IPC payload unexpectedly large: {max_ipc_bytes[0]} B"
            assert max_ipc_bytes[0] < ipc.MAX_MESSAGE

            # Sweep-race test: acquire frame lease via raw RPC, expire job + force sweep(),
            # confirm files survive until lease is released!
            res = c1.call("get_frames", {"job_id": jid, "timestamps": [0.5], "interval": None, "max_frames": 1, "resolution": 960})
            lease_id = res["lease_id"]
            cache_key = res["frames"][0]["cache_key"]
            frame_path = root / cache_key
            assert frame_path.is_file()

            with brk.manager.lock:
                t_obj.media_expires_at = time.time() - 10
                t_obj.used = time.time() - (cfg.ttl + 100)
            brk.manager.sweep()
            # Job and JPEG MUST still exist while lease is active!
            assert jid in brk.manager.tasks
            assert frame_path.is_file()
            assert src.is_file()

            # Once client releases lease, sweep() reclaims it cleanly.
            c1.call("release_lease", {"job_id": jid, "lease_id": lease_id})
            brk.manager.sweep()
            assert jid not in brk.manager.tasks
            assert not frame_path.exists()
        finally:
            c1.shutdown()
            c2.shutdown()
    finally:
        brk.shutdown()


# ---------------------------------------------------------------------------
# Scenario 12: Full media_mode & quality cache compatibility matrix
# (downward compat, upward upgrade with 0 re-ASR, concurrent upgrade doesn't
# interrupt in-flight task, expired media, Bilibili part/CID mismatch).
# ---------------------------------------------------------------------------

def test_scenario_12_cache_compatibility_matrix(tmp_path, monkeypatch):
    _, cfg = _write_test_config(tmp_path)
    link = FakeLink(delay=0.02)
    mgr = jobs.Manager(cfg, link)
    asr_calls = []
    monkeypatch.setattr(mgr, "index", lambda j, root, source_override=None: asr_calls.append(j.id))

    try:
        url_p1 = "https://www.bilibili.com/video/BV1234567890/?p=1"
        url_p2 = "https://www.bilibili.com/video/BV1234567890/?p=2"

        # 1) Seed a READY text_only job (not_fetched) -> full request MUST NOT hit it,
        #    and MUST schedule upgrade reusing transcript (0 re-ASR).
        j_txt = jobs.Task(
            str(uuid.uuid4()), "", "bili:BV1234567890:1", state="READY", title="V", cid="1001",
            source=None, info={"duration": 10.0, "width": 0, "height": 0, "has_audio": True, "has_video": False},
            progress=1, media_mode="text_only", quality="standard", media_state="not_fetched",
        )
        root_txt = mgr.base / j_txt.id
        (root_txt / "index").mkdir(parents=True, exist_ok=True)
        (root_txt / ".kinolens").write_text(j_txt.id, encoding="utf-8")
        jobs._write_manifest_atomic(
            root_txt, None, j_txt.info,
            [{"start": 0.0, "end": 5.0, "text": "cached transcript"}],
            {"kind": "subtitle", "source_kind": "platform_manual"}, title="V",
        )
        with mgr.lock:
            mgr.tasks[j_txt.id] = j_txt
            mgr._persist(j_txt, None, {})

        # Another text_only hits j_txt
        assert mgr.watch(url_p1, media_mode="text_only")["job_id"] == j_txt.id
        # Full request misses j_txt and reuses its transcript!
        link.gate = threading.Event()
        up = mgr.watch(url_p1, media_mode="full", quality="360p")
        assert up["job_id"] != j_txt.id
        t_up = mgr.tasks[up["job_id"]]
        assert t_up.reuse_transcript_from == j_txt.id
        assert t_up.media_mode == "video_only"  # Bilibili optimization skips audio track!

        # 2) Concurrent upgrade: t_up is in-flight at 360p; B requests 1080p!
        #    t_up MUST NOT be interrupted/canceled; B queues behind it!
        up_hd = mgr.watch(url_p1, media_mode="full", quality="1080p")
        assert up_hd["job_id"] != up["job_id"]
        assert not t_up.cancel.is_set(), "In-flight 360p task was interrupted by concurrent 1080p upgrade!"
        mgr.cancel(up["job_id"])
        mgr.cancel(up_hd["job_id"])
        link.gate.set()

        # 3) Seed a READY 360p video -> 1080p/ocr misses it and reuses transcript; 360p/text_only hits it.
        j_360 = jobs.Task(
            str(uuid.uuid4()), "", "bili:BV2222222222:1", state="READY", title="Low", cid="3001",
            info={"duration": 10.0, "width": 640, "height": 360, "has_audio": True},
            progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        r360 = mgr.base / j_360.id
        (r360 / "index").mkdir(parents=True, exist_ok=True)
        (r360 / ".kinolens").write_text(j_360.id, encoding="utf-8")
        src360 = r360 / "source.mp4"
        src360.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        j_360.source = src360
        jobs._write_manifest_atomic(
            r360, src360, j_360.info,
            [{"start": 0.0, "end": 5.0, "text": "360p transcript"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="Low",
        )
        with mgr.lock:
            mgr.tasks[j_360.id] = j_360
            mgr._persist(j_360, j_360.media_expires_at, {})

        url_low = "https://www.bilibili.com/video/BV2222222222/?p=1"
        assert mgr.watch(url_low, media_mode="full", quality="360p")["job_id"] == j_360.id
        assert mgr.watch(url_low, media_mode="text_only")["job_id"] == j_360.id
        link.gate = threading.Event()
        hd_req = mgr.watch(url_low, media_mode="full", quality="1080p")
        assert hd_req["job_id"] != j_360.id
        assert mgr.tasks[hd_req["job_id"]].reuse_transcript_from == j_360.id
        # Verify _try_reuse_transcript succeeds with 0 ASR calls!
        test_root = mgr.base / hd_req["job_id"]
        (test_root / "index").mkdir(parents=True, exist_ok=True)
        t_hd = mgr.tasks[hd_req["job_id"]]
        t_hd.source = test_root / "source.mp4"
        t_hd.source.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        t_hd.info = {"duration": 10.0, "width": 1920, "height": 1080, "has_audio": True}
        t_hd.cid = "3001"
        assert mgr._try_reuse_transcript(t_hd, test_root) is True
        assert asr_calls == []
        mgr.cancel(hd_req["job_id"])
        link.gate.set()

        # 4) Downward compatibility: 1080p READY cache satisfies 360p, standard, ocr, and text_only!
        j_1080 = jobs.Task(
            str(uuid.uuid4()), "", "bili:BV3333333333:1", state="READY", title="HD", cid="4001",
            info={"duration": 10.0, "width": 1920, "height": 1080, "has_audio": True},
            progress=1, media_mode="full", quality="1080p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        r1080 = mgr.base / j_1080.id
        (r1080 / "index").mkdir(parents=True, exist_ok=True)
        (r1080 / ".kinolens").write_text(j_1080.id, encoding="utf-8")
        src1080 = r1080 / "source.mp4"
        src1080.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        j_1080.source = src1080
        jobs._write_manifest_atomic(
            r1080, src1080, j_1080.info,
            [{"start": 0.0, "end": 5.0, "text": "1080p transcript"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="HD",
        )
        with mgr.lock:
            mgr.tasks[j_1080.id] = j_1080
            mgr._persist(j_1080, j_1080.media_expires_at, {})

        url_hd = "https://www.bilibili.com/video/BV3333333333/?p=1"
        assert mgr.watch(url_hd, media_mode="full", quality="360p")["job_id"] == j_1080.id
        assert mgr.watch(url_hd, media_mode="full", quality="standard")["job_id"] == j_1080.id
        assert mgr.watch(url_hd, media_mode="full", quality="ocr")["job_id"] == j_1080.id
        assert mgr.watch(url_hd, media_mode="text_only")["job_id"] == j_1080.id

        # 5) Different Bilibili part (p=2) NEVER reuses p=1!
        link.gate = threading.Event()
        p2_req = mgr.watch(url_p2, media_mode="text_only")
        assert p2_req["job_id"] != j_txt.id
        mgr.cancel(p2_req["job_id"])

        # 6) Expired media NEVER satisfies explicit media_mode="full" or quality="1080p"!
        with mgr.lock:
            j_1080.media_expires_at = time.time() - 5
        exp_req = mgr.watch(url_hd, media_mode="full", quality="1080p")
        assert exp_req["job_id"] != j_1080.id
        mgr.cancel(exp_req["job_id"])
        link.gate.set()
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------------------
# Scenario 13: Legacy exclusive MCP pipe conflict diagnostic (no auto-kill) +
# protocol & config mismatch checks.
# ---------------------------------------------------------------------------

def test_scenario_13_legacy_conflict_and_mismatch_diagnostics(tmp_path, monkeypatch, capsys):
    cfg_path, cfg = _write_test_config(tmp_path)
    suffix = _unique_suffix("legacy")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)

    # Start a legacy exclusive Link (no status_provider -> mode="legacy", no .client pipe)
    legacy_link = ipc.Link(cfg.extension)
    try:
        # BrokerClient MUST detect legacy exclusive conflict without killing legacy_link!
        with pytest.raises(Failure) as exc:
            broker.BrokerClient(cfg, auto_start=True, connect_timeout=2.0)
        assert exc.value.code == "BRIDGE_LEGACY_CONFLICT"
        assert not legacy_link.stop.is_set()

        # tools.serve(check=True) MUST report BRIDGE_LEGACY_CONFLICT and NOT misclassify as shared Broker!
        rc = tools.serve(check=True)
        assert rc == 1
        err = capsys.readouterr().err
        assert "BRIDGE_LEGACY_CONFLICT" in err
        assert "Legacy exclusive MCP" in err
        assert not legacy_link.stop.is_set()
    finally:
        legacy_link.close()

    # Now test Broker config mismatch, protocol mismatch, and live --check diagnostics
    brk = broker.Broker(cfg, idle_seconds=30)
    nh = None
    try:
        nh = ipc.connect()
        ipc.write_pipe(nh, {"v": 1, "type": "HELLO", "extension": cfg.extension})
        assert ipc.read_pipe(nh)["type"] == "PING"
        ipc.write_pipe(nh, {"v": 1, "type": "PONG"})
        assert brk.link.online.wait(3)
        # Check diagnostic output when Broker is running and online
        rc_ok = tools.serve(check=True)
        assert rc_ok == 0
        err_ok = capsys.readouterr().err
        assert "Broker: running" in err_ok
        assert "protocol v1 compatible" in err_ok
        assert "Clients: 0" in err_ok

        # Config mismatch rejected with BROKER_CONFIG_MISMATCH
        _, cfg_other = _write_test_config(tmp_path / "other", allow_export=True)
        with pytest.raises(Failure) as exc_cfg:
            broker.BrokerClient(cfg_other, auto_start=False)
        assert exc_cfg.value.code == "BROKER_CONFIG_MISMATCH"

        # Protocol mismatch rejected with BROKER_PROTOCOL_MISMATCH
        h = ipc.connect_pipe(ipc.client_address(), timeout_ms=500)
        try:
            ipc.write_pipe(h, {
                "v": 1, "type": "HELLO", "protocol": 999,
                "client_pid": os.getpid(), "config_fingerprint": broker.config_fingerprint(cfg),
            })
            reply = ipc.read_pipe(h)
            assert reply["type"] == "HELLO_ERR" and reply["error"] == "BROKER_PROTOCOL_MISMATCH"
        finally:
            h.Close()
    finally:
        if nh is not None:
            nh.Close()
        brk.shutdown()


def test_export_media_session_isolation_and_browser_pipe_isolation(tmp_path, monkeypatch):
    # Verify Edge and Chrome client pipes remain strictly isolated.
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", "iso-check")
    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Edge")
    edge_client = ipc.client_address()
    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Chrome")
    chrome_client = ipc.client_address()
    assert ".chrome." in chrome_client and ".chrome." not in edge_client
    assert edge_client != chrome_client

    # Verify export_media enforces both session authorization and config re-validation.
    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Edge")
    cfg_path, cfg = _write_test_config(tmp_path, allow_export=True)
    suffix = _unique_suffix("export")
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", suffix)

    brk = broker.Broker(cfg, link=FakeLink(), idle_seconds=30)
    try:
        jid = str(uuid.uuid4())
        root = brk.manager.base / jid
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
        info = {"duration": 5.0, "width": 640, "height": 360, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.0, "end": 5.0, "text": "exportable"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="Exp",
        )
        t_obj = jobs.Task(
            jid, "", "dy:888888", state="READY", title="Exp",
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with brk.manager.lock:
            brk.manager.tasks[jid] = t_obj
            brk.manager._persist(t_obj, t_obj.media_expires_at, {})

        out_dir = tmp_path / "export_out"
        out_dir.mkdir()

        c_owner = broker.BrokerClient(cfg, auto_start=False)
        c_other = broker.BrokerClient(cfg, auto_start=False)
        try:
            assert c_owner.watch("https://www.douyin.com/video/888888", quality="360p")["job_id"] == jid
            # Unauthorized session c_other cannot export jid even with valid confirm=True!
            with pytest.raises(Failure) as exc_unauth:
                c_other.export_media(jid, str(out_dir), True)
            assert exc_unauth.value.code == "JOB_EXPIRED"

            # Authorized session c_owner succeeds when allow_media_export=True.
            res = c_owner.export_media(jid, str(out_dir), True)
            assert Path(res["path"]).is_file()

            # Re-validation catches config flip to allow_media_export=False immediately!
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw["allow_media_export"] = False
            cfg_path.write_text(json.dumps(raw), encoding="utf-8")
            out_dir2 = tmp_path / "export_out2"
            out_dir2.mkdir()
            with pytest.raises(Failure) as exc_dis:
                c_owner.export_media(jid, str(out_dir2), True)
            assert exc_dis.value.code == "EXPORT_DISABLED"
        finally:
            c_owner.shutdown()
            c_other.shutdown()
    finally:
        brk.shutdown()


# ---------------------------------------------------------------------------
# Phase 10 Codex Review Regression Tests (H1, H2, M1-M4, M7, L1, L3)
# ---------------------------------------------------------------------------

def test_h1_atomic_watch_and_last_subscriber_cancel_race(tmp_path, monkeypatch):
    """H1: Concurrent sole-subscriber cancel and new client watch must never kill the new subscriber's job."""
    cfg_path, cfg = _write_test_config(tmp_path)
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", _unique_suffix("h1race"))

    brk = broker.Broker(cfg, link=FakeLink(), idle_seconds=30)
    try:
        c_a = broker.BrokerClient(cfg, auto_start=False)
        c_b = broker.BrokerClient(cfg, auto_start=False)
        try:
            for i in range(15):
                url = f"https://www.douyin.com/video/77700{i:03d}"
                r_a = c_a.watch(url)
                jid_a = r_a["job_id"]
                barrier = threading.Barrier(2)
                b_out = {}

                def _cancel_a():
                    barrier.wait()
                    c_a.cancel(jid_a)

                def _watch_b():
                    barrier.wait()
                    b_out["res"] = c_b.watch(url)

                t1 = threading.Thread(target=_cancel_a)
                t2 = threading.Thread(target=_watch_b)
                t1.start()
                t2.start()
                t1.join(timeout=10)
                t2.join(timeout=10)

                jid_b = b_out["res"]["job_id"]
                st_b = c_b.status(jid_b)
                # Whether B joined before A's cancel (same jid) or after A's cancel (new jid),
                # B's subscribed job MUST NOT be canceled!
                assert st_b["state"] != "CANCELED"
                assert not brk.manager.tasks[jid_b].cancel.is_set()
                c_b.cancel(jid_b)
        finally:
            c_a.shutdown()
            c_b.shutdown()
    finally:
        brk.shutdown()


def test_h2_high_res_request_does_not_match_lower_res_actual_cache():
    """H2: Known actual dimensions govern _task_satisfies; 360p actual file cannot satisfy 720p/1080p even if j.quality='1080p'."""
    t_360 = jobs.Task(
        str(uuid.uuid4()), "", "dy:3601080", state="READY",
        source=Path("source.mp4"),
        info={"duration": 10.0, "width": 640, "height": 360, "has_audio": True},
        media_mode="full", quality="1080p",
        media_expires_at=time.time() + 1800, media_state="available",
    )
    # Mock media_available() since Path("source.mp4") is synthetic
    t_360.media_available = lambda: True
    assert jobs._task_satisfies(t_360, "full", "360p") is True
    assert jobs._task_satisfies(t_360, "full", "720p") is False
    assert jobs._task_satisfies(t_360, "full", "1080p") is False
    assert jobs._task_satisfies(t_360, "full", "ocr") is False

    # When actual dimensions are unknown (0x0), fallback to j.quality still works.
    t_unknown = jobs.Task(
        str(uuid.uuid4()), "", "dy:0001080", state="READY",
        source=Path("source.mp4"),
        info={"duration": 10.0, "width": 0, "height": 0, "has_audio": True},
        media_mode="full", quality="1080p",
        media_expires_at=time.time() + 1800, media_state="available",
    )
    t_unknown.media_available = lambda: True
    assert jobs._task_satisfies(t_unknown, "full", "1080p") is True


def test_m1_frame_lease_starts_after_extraction_finishes(tmp_path, monkeypatch):
    """M1: Frame read lease must be acquired AFTER extraction completes and BEFORE releasing readers."""
    cfg_path, cfg = _write_test_config(tmp_path)
    mgr = jobs.Manager(cfg, FakeLink())
    try:
        jid = str(uuid.uuid4())
        root = mgr.base / jid
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
        info = {"duration": 10.0, "width": 640, "height": 360, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.0, "end": 5.0, "text": "frame"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="LeaseTiming",
        )
        t_obj = jobs.Task(
            jid, "", "dy:909090", state="READY", title="LeaseTiming",
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with mgr.lock:
            mgr.tasks[jid] = t_obj
            mgr._persist(t_obj, t_obj.media_expires_at, {})

        observed = {}

        def _slow_extract(manager, j, t, width, path):
            observed["readers_during"] = j.readers
            observed["leases_during"] = dict(j.leases)
            time.sleep(0.25)
            path.write_bytes(b"\xff\xd8\xff\xd9")
            meta = {"requested_sec": t, "actual_sec": t, "resolution": width}
            manager.store_frame(j, path, meta)
            observed["extract_done_at"] = time.time()
            return meta

        monkeypatch.setattr(broker, "_extract_frame_file", _slow_extract)
        items, lease_id = broker.prepare_frames_metadata(mgr, jid, [1.0], None, 6, 640, lease_ttl=30.0)
        assert len(items) == 1
        assert observed["readers_during"] >= 1
        assert observed["leases_during"] == {}
        assert lease_id in t_obj.leases
        assert t_obj.leases[lease_id] >= observed["extract_done_at"] + 29.0
        assert t_obj.readers == 0
    finally:
        mgr.shutdown()


def test_m2_release_lease_enforces_session_ownership(tmp_path, monkeypatch):
    """M2: Session B subscribed to shared job cannot release Session A's frame read lease."""
    cfg_path, cfg = _write_test_config(tmp_path)
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", _unique_suffix("m2lease"))

    brk = broker.Broker(cfg, link=FakeLink(), idle_seconds=30)
    try:
        jid = str(uuid.uuid4())
        root = brk.manager.base / jid
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
        info = {"duration": 10.0, "width": 640, "height": 360, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.0, "end": 5.0, "text": "shared"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="M2",
        )
        t_obj = jobs.Task(
            jid, "", "dy:222222", state="READY", title="M2",
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with brk.manager.lock:
            brk.manager.tasks[jid] = t_obj
            brk.manager._persist(t_obj, t_obj.media_expires_at, {})

        def _fake_extract(manager, j, t, width, path):
            path.write_bytes(b"\xff\xd8\xff\xd9")
            meta = {"requested_sec": t, "actual_sec": t, "resolution": width}
            manager.store_frame(j, path, meta)
            return meta

        monkeypatch.setattr(broker, "_extract_frame_file", _fake_extract)

        c_a = broker.BrokerClient(cfg, auto_start=False)
        c_b = broker.BrokerClient(cfg, auto_start=False)
        try:
            assert c_a.watch("https://www.douyin.com/video/222222", quality="360p")["job_id"] == jid
            assert c_b.watch("https://www.douyin.com/video/222222", quality="360p")["job_id"] == jid
            res = c_a.call("get_frames", {"job_id": jid, "timestamps": [1.0], "max_frames": 6, "resolution": 640})
            lease_id = res["lease_id"]
            assert lease_id in t_obj.leases

            # Session B tries to release Session A's lease -> MUST fail and keep A's lease intact!
            with pytest.raises(Failure) as exc:
                c_b.call("release_lease", {"job_id": jid, "lease_id": lease_id})
            assert exc.value.code == "JOB_EXPIRED"
            assert lease_id in t_obj.leases

            # Session A releases its own lease -> succeeds
            assert c_a.call("release_lease", {"job_id": jid, "lease_id": lease_id}) == {"ok": True}
            assert lease_id not in t_obj.leases
        finally:
            c_a.shutdown()
            c_b.shutdown()
    finally:
        brk.shutdown()


def test_m3_startup_mutex_timeout_does_not_spawn_broker(tmp_path, monkeypatch):
    """M3: When _startup_mutex times out (acquired=False), client must not spawn a duplicate Broker."""
    cfg_path, cfg = _write_test_config(tmp_path)
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", _unique_suffix("m3mutex"))

    import contextlib

    @contextlib.contextmanager
    def _timed_out_mutex(*a, **kw):
        yield False

    spawned = []
    monkeypatch.setattr(broker, "_startup_mutex", _timed_out_mutex)
    monkeypatch.setattr(broker, "spawn_broker_process", lambda *a, **kw: spawned.append(1))
    monkeypatch.setattr(ipc, "_pipe_exists", lambda name: False)

    with pytest.raises(Failure) as exc:
        broker.BrokerClient(cfg, auto_start=True, connect_timeout=0.5)
    assert exc.value.code == "BROKER_START_FAILED"
    assert spawned == []


def test_m4_pipe_io_deadlines_timeout_stalled_peer_and_half_frame(tmp_path, monkeypatch):
    """M4: Stalled HELLO peer and stalled half-frame must time out cleanly without hanging Broker."""
    cfg_path, cfg = _write_test_config(tmp_path)
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", _unique_suffix("m4timeout"))

    brk = broker.Broker(cfg, link=FakeLink(), idle_seconds=30, handshake_timeout_ms=300, io_timeout_ms=300)
    try:
        # 1) Stalled handshake: connect and send nothing -> Broker closes after ~300ms
        h_stall = ipc.connect_pipe(ipc.client_address(), timeout_ms=500)
        try:
            time.sleep(0.55)
            with pytest.raises(Exception):
                ipc.read_pipe(h_stall, timeout_ms=300)
        finally:
            h_stall.Close()

        # 2) Half-frame after valid HELLO: send 4-byte length claiming 500 bytes, then stall -> session cleaned up
        h_half = ipc.connect_pipe(ipc.client_address(), timeout_ms=500)
        try:
            ipc.write_pipe(h_half, {
                "v": 1, "type": "HELLO", "protocol": broker.BROKER_PROTOCOL_VERSION,
                "client_pid": os.getpid(), "config_fingerprint": broker.config_fingerprint(cfg),
            }, timeout_ms=500)
            ok = ipc.read_pipe(h_half, timeout_ms=500)
            assert ok["type"] == "HELLO_OK"
            import struct as _struct
            import win32file as _wf
            op = ipc.operation()
            _wf.WriteFile(h_half, _struct.pack("=I", 500) + b"{", op)
            _wf.GetOverlappedResult(h_half, op, True)
            op.hEvent.Close()
            time.sleep(0.6)
            with brk.lock:
                assert len(brk.sessions) == 0
        finally:
            h_half.Close()

        # 3) Healthy client still connects and pings immediately
        c = broker.BrokerClient(cfg, auto_start=False)
        try:
            assert c.call("ping")["ok"] is True
        finally:
            c.shutdown()
    finally:
        brk.shutdown()


def test_m7_non_legacy_probe_errors_not_misclassified_as_legacy_conflict(tmp_path, monkeypatch):
    """M7: Only confirmed mode=='legacy' raises BRIDGE_LEGACY_CONFLICT; timeout/error probes do not."""
    cfg_path, cfg = _write_test_config(tmp_path)
    client = object.__new__(broker.BrokerClient)
    client.cfg = cfg

    monkeypatch.setattr(ipc, "_pipe_exists", lambda name: name == ipc.address())

    # Timeout / unconfirmed -> must NOT raise BRIDGE_LEGACY_CONFLICT
    monkeypatch.setattr(ipc, "probe_status", lambda ext, timeout_ms=500: {"state": "unconfirmed", "reason": "status query timed out"})
    client._check_legacy_conflict()

    # Transient pipe error -> must NOT raise BRIDGE_LEGACY_CONFLICT
    monkeypatch.setattr(ipc, "probe_status", lambda ext, timeout_ms=500: {"state": "error", "reason": "transient"})
    client._check_legacy_conflict()

    # Permission error -> raises BRIDGE_PERMISSION (not legacy conflict)
    monkeypatch.setattr(ipc, "probe_status", lambda ext, timeout_ms=500: {"state": "permission", "reason": "denied"})
    with pytest.raises(Failure) as exc_perm:
        client._check_legacy_conflict()
    assert exc_perm.value.code == "BRIDGE_PERMISSION"

    # Confirmed legacy -> raises BRIDGE_LEGACY_CONFLICT
    monkeypatch.setattr(ipc, "probe_status", lambda ext, timeout_ms=500: {"state": "online", "mode": "legacy"})
    with pytest.raises(Failure) as exc_leg:
        client._check_legacy_conflict()
    assert exc_leg.value.code == "BRIDGE_LEGACY_CONFLICT"


def test_l1_custom_pipe_suffix_namespaced_no_browser_or_control_collision(monkeypatch):
    """L1: KINOLENS_BRIDGE_PIPE_SUFFIX is namespaced under .instance.<suffix> so it cannot collide with chrome/client/status."""
    monkeypatch.delenv("KINOLENS_BRIDGE_PIPE_SUFFIX", raising=False)
    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Edge")
    edge_default = ipc.address()
    edge_client = ipc.client_address()
    edge_status = ipc.status_address()

    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Chrome")
    chrome_default = ipc.address()

    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Edge")
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", "chrome")
    edge_suf_chrome = ipc.address()
    assert ".instance.chrome" in edge_suf_chrome
    assert edge_suf_chrome != chrome_default

    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", "client")
    assert ipc.address() != edge_client
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", "status")
    assert ipc.address() != edge_status
    assert edge_default.endswith(ipc.address().split(".instance.")[0].split("com.kinolens.bridge.")[-1])


def test_l3_export_media_requires_both_startup_and_live_config(tmp_path, monkeypatch):
    """L3: Enabling allow_media_export in config after Broker started disabled still fails until restart."""
    cfg_path, cfg = _write_test_config(tmp_path, allow_export=False)
    monkeypatch.setenv("KINOLENS_BRIDGE_CONFIG", str(cfg_path))
    monkeypatch.setenv("KINOLENS_BRIDGE_PIPE_SUFFIX", _unique_suffix("l3export"))

    brk = broker.Broker(cfg, link=FakeLink(), idle_seconds=30)
    try:
        jid = str(uuid.uuid4())
        root = brk.manager.base / jid
        (root / "index").mkdir(parents=True, exist_ok=True)
        (root / ".kinolens").write_text(jid, encoding="utf-8")
        src = root / "source.mp4"
        src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 64)
        info = {"duration": 5.0, "width": 640, "height": 360, "has_audio": True}
        jobs._write_manifest_atomic(
            root, src, info,
            [{"start": 0.0, "end": 5.0, "text": "l3"}],
            {"kind": "asr", "source_kind": "local_asr"}, title="L3",
        )
        t_obj = jobs.Task(
            jid, "", "dy:333333", state="READY", title="L3",
            source=src, info=info, progress=1, media_mode="full", quality="360p",
            media_expires_at=time.time() + 1800, media_state="available",
        )
        with brk.manager.lock:
            brk.manager.tasks[jid] = t_obj
            brk.manager._persist(t_obj, t_obj.media_expires_at, {})

        # Hot-enable allow_media_export on disk while Broker was started with allow_export=False
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw["allow_media_export"] = True
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")

        out_dir = tmp_path / "l3_out"
        out_dir.mkdir()
        c = broker.BrokerClient(cfg, auto_start=False)
        try:
            assert c.watch("https://www.douyin.com/video/333333", quality="360p")["job_id"] == jid
            with pytest.raises(Failure) as exc:
                c.export_media(jid, str(out_dir), True)
            assert exc.value.code == "EXPORT_DISABLED"
        finally:
            c.shutdown()
    finally:
        brk.shutdown()

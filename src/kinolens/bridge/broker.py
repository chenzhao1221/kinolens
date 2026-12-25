"""Lightweight shared local Broker over Windows Named Pipes for multi-client MCP access.

Responsibility boundary:
- Coordinates client sessions, job sharing/subscriptions, frame read-leases, and idle lifecycle.
- Delegates all browser media acquisition to Link and all indexing/caching/media work to Manager.
- Never opens TCP/HTTP ports and never terminates existing user processes.
"""
import contextlib
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from kinolens import frames
from kinolens.mcp_server import _FF, _jpeg
from . import ipc, media, policy
from .jobs import FINAL, FRAME, Manager, owned, remove_files
from .policy import Config, Failure, browser, local_directory, number, require

BROKER_PROTOCOL_VERSION = 1
DEFAULT_IDLE_SECONDS = 300.0
BAD = "INVALID_ARGUMENT"

# Windows process creation flags for surviving parent exit and stdio closure without ever flashing a console.
# NOTE: DETACHED_PROCESS cannot be combined with CREATE_NO_WINDOW on Windows; CREATE_NO_WINDOW +
# CREATE_NEW_PROCESS_GROUP + STARTF_USESHOWWINDOW/SW_HIDE keeps the Broker completely invisible and detached.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def idle_timeout_seconds():
    raw = os.getenv("KINOLENS_BROKER_IDLE_SECONDS", "").strip()
    if not raw:
        return DEFAULT_IDLE_SECONDS
    try:
        val = float(raw)
        if val > 0:
            return max(0.2, val)
    except ValueError:
        pass
    return DEFAULT_IDLE_SECONDS


def config_fingerprint(cfg: Config) -> dict:
    """Canonical config compatibility signature shared between Broker and MCP clients."""
    return {
        "browser": browser(),
        "extension": cfg.extension,
        "workspace": str(Path(cfg.workspace).resolve()),
        "downloads": str(Path(cfg.downloads).resolve()),
        "allow_media_export": bool(cfg.allow_media_export),
        "ttl": int(cfg.ttl),
        "media_ttl": int(cfg.media_ttl),
        "limit": int(cfg.limit),
        "capacity": int(cfg.capacity),
        "chunk": int(cfg.chunk),
    }


def _startup_mutex_name(pipe_name: str) -> str:
    digest = hashlib.sha256(pipe_name.lower().encode("utf-8")).hexdigest()[:24]
    return f"Local\\com.kinolens.broker.start.{digest}"


@contextlib.contextmanager
def _startup_mutex(pipe_name: str, timeout_ms: int = 15000):
    import win32event
    handle = win32event.CreateMutex(ipc._security_attributes(), False, _startup_mutex_name(pipe_name))
    acquired = False
    try:
        wait_res = win32event.WaitForSingleObject(handle, max(100, int(timeout_ms)))
        # WAIT_OBJECT_0 (0) or WAIT_ABANDONED (0x80) both grant ownership.
        acquired = wait_res in (0, 0x80)
        yield acquired
    finally:
        if acquired:
            with contextlib.suppress(Exception):
                win32event.ReleaseMutex(handle)
        with contextlib.suppress(Exception):
            handle.Close()


def _hidden_startupinfo():
    if os.name != "nt":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return si


def spawn_broker_process(env=None):
    """Spawn a hidden background Broker process that survives parent exit and stdio closure."""
    cmd = [sys.executable, "-m", "kinolens.bridge.broker"]
    proc_env = dict(os.environ if env is None else env)
    base_flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    si = _hidden_startupinfo()
    try:
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=base_flags | _CREATE_BREAKAWAY_FROM_JOB,
            startupinfo=si,
            env=proc_env,
        )
    except OSError:
        # Caller may be inside a Windows Job Object that forbids breakaway; fall back safely.
        try:
            return subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=base_flags,
                startupinfo=si,
                env=proc_env,
            )
        except OSError:
            raise Failure("BROKER_START_FAILED") from None


def _extract_frame_file(manager: Manager, j, t: float, width: int, path: Path) -> dict:
    """Extract and persist a single JPEG frame into the job's cache directory."""
    with _FF:
        require(j.media_available(), "VIDEO_NOT_FETCHED" if j.media_state == "not_fetched" else "MEDIA_EXPIRED")
        media.safe(j.source, True)
        require(not os.path.lexists(path))
        actual = []
        try:
            if not frames.extract_one(str(j.source), t, str(path), width=width, actual=actual):
                require(frames.extract_one(str(j.source), max(0, t - 0.25), str(path), width=width, actual=actual))
            require(actual and number(actual[0]))
            media.safe(path, True)
            metadata = dict(requested_sec=t, actual_sec=actual[0], resolution=width)
            manager.store_frame(j, path, metadata)
            return metadata
        except Exception:
            remove_files(path.parent, {path.name})
            raise


def prepare_frames_metadata(
    manager: Manager,
    job_id: str,
    timestamps,
    interval,
    count: int,
    width: int,
    *,
    lease_ttl: float | None = None,
):
    """Ensure requested frames exist in workspace cache and return metadata + controlled cache keys.

    When lease_ttl is provided, acquires a fresh read lease AFTER extraction completes and BEFORE
    releasing manager.read()'s readers guard, returning (items, lease_id).
    """
    with manager.read(job_id) as (j, _):
        duration = j.info["duration"]
        require((timestamps is None) != (interval is None), BAD)
        if interval is not None:
            require(isinstance(interval, dict) and set(interval.keys()) == {"start_sec", "end_sec"}, BAD)
            a, b = interval["start_sec"], interval["end_sec"]
            require(number(a) and number(b) and 0 <= a < b <= duration, BAD)
            timestamps = [a + (b - a) * (i + 0.5) / count for i in range(count)]
        require(
            isinstance(timestamps, list)
            and 0 < len(timestamps) <= count <= 12
            and all(number(t) and 0 <= t < duration for t in timestamps),
            BAD,
        )
        items = []
        root = manager.base / j.id
        with j.frame_lock:
            owned(root)
            for t in timestamps:
                name = f"frame-{width}-{struct.pack('>d', t or 0).hex()}.jpg"
                require(bool(FRAME.fullmatch(name)), BAD)
                path = root / name
                metadata = j.frames.get(name)
                if metadata and os.path.lexists(path):
                    media.safe(path, True)
                else:
                    metadata = _extract_frame_file(manager, j, t, width, path)
                items.append({
                    "requested_sec": t,
                    "actual_sec": metadata["actual_sec"],
                    "resolution": width,
                    "cache_key": name,
                })
        if lease_ttl is not None:
            lease_id = manager.acquire_read_lease(job_id, ttl=lease_ttl)
            return items, lease_id
        return items


def _do_export_media(manager: Manager, job_id: str, directory: str, confirm: bool) -> dict:
    require(confirm is True, BAD)
    current = Config.load()
    require(
        bool(manager.cfg.allow_media_export)
        and current.allow_media_export
        and current.workspace == manager.cfg.workspace
        and current.extension == manager.cfg.extension,
        "EXPORT_DISABLED",
    )
    with manager.read(job_id) as (j, _):
        require(j.media_available(), "VIDEO_NOT_FETCHED" if j.media_state == "not_fetched" else "MEDIA_EXPIRED")
        owned(manager.base / j.id)
        media.safe(j.source, True)
        try:
            folder = local_directory(directory)
            media.safe(folder)
            folder = folder.resolve()
            require(
                not folder.is_relative_to(current.workspace.resolve())
                and not folder.is_relative_to(current.downloads.resolve() / "agent-video-bridge"),
                "EXPORT_FAILED",
            )
            dest = folder / f"kinolens-{j.id}{j.source.suffix}"
            with j.source.open("rb") as src, dest.open("xb") as out:
                try:
                    shutil.copyfileobj(src, out)
                    out.flush()
                except OSError:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise
        except (Failure, OSError, ValueError):
            raise Failure("EXPORT_FAILED") from None
        return dict(job_id=j.id, path=str(dest))


@dataclass
class Session:
    id: str
    client_pid: int | None = None
    authorized_jobs: set = field(default_factory=set)
    subscriptions: set = field(default_factory=set)
    leases: set = field(default_factory=set)


class Broker:
    """Shared per-user, per-browser local Broker managing Link, Manager, and client sessions."""

    def __init__(
        self,
        cfg: Config,
        link=None,
        manager=None,
        idle_seconds=None,
        client_pipe_name=None,
        handshake_timeout_ms: int = 5000,
        io_timeout_ms: int = 10000,
    ):
        self.cfg = cfg
        self.fingerprint = config_fingerprint(cfg)
        self.idle_seconds = idle_timeout_seconds() if idle_seconds is None else max(0.2, float(idle_seconds))
        self.client_pipe_name = client_pipe_name or ipc.client_address()
        self.handshake_timeout_ms = max(100, int(handshake_timeout_ms))
        self.io_timeout_ms = max(100, int(io_timeout_ms))
        self.lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.job_subscribers: dict[str, set[str]] = {}
        self.stop = threading.Event()
        self._accept_handle = None
        self._client_handles: set = set()
        self._client_threads: list[threading.Thread] = []
        self._idle_since: float | None = None

        self.link = link if link is not None else ipc.Link(cfg.extension, status_provider=self._status_extra)
        if getattr(self.link, "status_provider", None) is None:
            self.link.status_provider = self._status_extra
        try:
            self.manager = manager if manager is not None else Manager(cfg, self.link)
            # Claim the client pipe atomically with FILE_FLAG_FIRST_PIPE_INSTANCE.
            self._first_pipe = ipc.create_client_pipe(self.client_pipe_name, first=True)
        except Exception:
            with contextlib.suppress(Exception):
                if manager is None and hasattr(self, "manager"):
                    self.manager.shutdown()
                elif link is None:
                    self.link.close()
            raise

        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def _status_extra(self) -> dict:
        with self.lock:
            client_count = len(self.sessions)
        mgr = getattr(self, "manager", None)
        stats = mgr.queue_stats() if mgr is not None else {"queued": 0, "running": 0}
        return {
            "mode": "broker",
            "broker_protocol": BROKER_PROTOCOL_VERSION,
            "clients": client_count,
            "queued": stats["queued"],
            "running": stats["running"],
        }

    def _accept_loop(self):
        import win32file
        import win32pipe

        handle = self._first_pipe
        self._first_pipe = None
        while not self.stop.is_set():
            if handle is None:
                try:
                    handle = ipc.create_client_pipe(self.client_pipe_name, first=False)
                except Exception:
                    if self.stop.is_set():
                        return
                    time.sleep(0.05)
                    continue
            self._accept_handle = handle
            try:
                try:
                    op = ipc.operation()
                    if win32pipe.ConnectNamedPipe(handle, op) == 997:  # ERROR_IO_PENDING
                        win32file.GetOverlappedResult(handle, op, True)
                except Exception as exc:
                    if getattr(exc, "winerror", None) != 535:  # ERROR_PIPE_CONNECTED
                        raise
                if self.stop.is_set():
                    with contextlib.suppress(Exception):
                        win32pipe.DisconnectNamedPipe(handle)
                    with contextlib.suppress(Exception):
                        handle.Close()
                    return
                client_h = handle
                handle = None
                self._accept_handle = None
                t = threading.Thread(target=self._handle_client, args=(client_h,), daemon=True)
                t.start()
                self._client_threads = [th for th in self._client_threads if th.is_alive()]
                self._client_threads.append(t)
            except Exception:
                with contextlib.suppress(Exception):
                    handle.Close()
                handle = None
                self._accept_handle = None

    def _handle_client(self, handle):
        import win32pipe

        session = None
        with self.lock:
            self._client_handles.add(handle)
        try:
            hello = ipc.read_pipe(handle, timeout_ms=self.handshake_timeout_ms)
            if not isinstance(hello, dict) or hello.get("type") != "HELLO":
                ipc.write_pipe(handle, {"v": 1, "type": "HELLO_ERR", "error": BAD}, timeout_ms=self.io_timeout_ms)
                return
            if hello.get("protocol") != BROKER_PROTOCOL_VERSION:
                ipc.write_pipe(handle, {"v": 1, "type": "HELLO_ERR", "error": "BROKER_PROTOCOL_MISMATCH"}, timeout_ms=self.io_timeout_ms)
                with contextlib.suppress(Exception):
                    import win32file
                    win32file.FlushFileBuffers(handle)
                return
            if hello.get("config_fingerprint") != self.fingerprint:
                ipc.write_pipe(handle, {"v": 1, "type": "HELLO_ERR", "error": "BROKER_CONFIG_MISMATCH"}, timeout_ms=self.io_timeout_ms)
                with contextlib.suppress(Exception):
                    import win32file
                    win32file.FlushFileBuffers(handle)
                return
            session = Session(id=str(uuid.uuid4()), client_pid=hello.get("client_pid"))
            with self.lock:
                if self.stop.is_set():
                    ipc.write_pipe(handle, {"v": 1, "type": "HELLO_ERR", "error": "BRIDGE_OFFLINE"}, timeout_ms=self.io_timeout_ms)
                    return
                self.sessions[session.id] = session
                self._idle_since = None
            ipc.write_pipe(
                handle,
                {
                    "v": 1,
                    "type": "HELLO_OK",
                    "protocol": BROKER_PROTOCOL_VERSION,
                    "broker_pid": os.getpid(),
                    "session_id": session.id,
                    "browser": browser(),
                },
                timeout_ms=self.io_timeout_ms,
            )
            while not self.stop.is_set():
                req = ipc.read_pipe(handle, body_timeout_ms=self.io_timeout_ms)
                if not isinstance(req, dict) or req.get("type") != "CALL":
                    continue
                req_id = req.get("id")
                op = req.get("op")
                args = req.get("args") if isinstance(req.get("args"), dict) else {}
                try:
                    data = self._dispatch(session, op, args)
                    ipc.write_pipe(
                        handle,
                        {"v": 1, "type": "RESULT", "id": req_id, "ok": True, "data": data},
                        timeout_ms=self.io_timeout_ms,
                    )
                except Failure as exc:
                    ipc.write_pipe(
                        handle,
                        {"v": 1, "type": "RESULT", "id": req_id, "ok": False, "error": exc.code},
                        timeout_ms=self.io_timeout_ms,
                    )
                except Exception:
                    ipc.write_pipe(
                        handle,
                        {"v": 1, "type": "RESULT", "id": req_id, "ok": False, "error": BAD},
                        timeout_ms=self.io_timeout_ms,
                    )
        except Exception:
            pass
        finally:
            with self.lock:
                self._client_handles.discard(handle)
            if session is not None:
                self._cleanup_session(session)
            with contextlib.suppress(Exception):
                win32pipe.DisconnectNamedPipe(handle)
            with contextlib.suppress(Exception):
                handle.Close()

    def _require_job_access(self, session: Session, job_id: str):
        with self.lock:
            require(isinstance(job_id, str) and job_id in session.authorized_jobs, "JOB_EXPIRED")

    def _dispatch(self, session: Session, op: str, args: dict):
        from .tools import transcript

        if op == "ping":
            return {"ok": True, "broker_pid": os.getpid(), "protocol": BROKER_PROTOCOL_VERSION}

        if op == "watch_video":
            url = args.get("url")
            refresh_media = args.get("refresh_media", False)
            media_mode = args.get("media_mode")
            quality = args.get("quality")
            require(isinstance(refresh_media, bool), BAD)
            # Atomic watch + subscribe under consistent lock order (Broker.lock -> Manager.lock).
            with self.lock:
                brief = self.manager.watch(url, refresh_media, media_mode=media_mode, quality=quality)
                jid = brief["job_id"]
                session.authorized_jobs.add(jid)
                if brief.get("state") not in FINAL:
                    session.subscriptions.add(jid)
                    self.job_subscribers.setdefault(jid, set()).add(session.id)
                return brief

        if op == "get_job_status":
            jid = args.get("job_id")
            self._require_job_access(session, jid)
            out = self.manager.status(jid)
            if out.get("state") in FINAL:
                with self.lock:
                    session.subscriptions.discard(jid)
                    subs = self.job_subscribers.get(jid)
                    if subs is not None:
                        subs.discard(session.id)
                        if not subs:
                            self.job_subscribers.pop(jid, None)
            return out

        if op == "cancel_job":
            jid = args.get("job_id")
            # Atomic unsubscribe + conditional cancel under Broker.lock -> Manager.lock.
            with self.lock:
                self._require_job_access(session, jid)
                session.subscriptions.discard(jid)
                subs = self.job_subscribers.get(jid)
                if subs is not None:
                    subs.discard(session.id)
                    if not subs:
                        self.job_subscribers.pop(jid, None)
                remaining = len(self.job_subscribers.get(jid, ()))
                if remaining > 0:
                    # Other clients still depend on this shared job; only detach this caller.
                    st = self.manager.status(jid)
                    return {"job_id": jid, "state": st["state"]}
                return self.manager.cancel(jid)

        if op == "get_transcript":
            jid = args.get("job_id")
            self._require_job_access(session, jid)
            start_sec = args.get("start_sec", 0)
            end_sec = args.get("end_sec")
            max_chars = args.get("max_chars", 6000)
            cursor = args.get("cursor")
            with self.manager.read(jid) as (j, m):
                return transcript(m, j.info["duration"], start_sec, end_sec, max_chars, cursor)

        if op == "get_frames":
            jid = args.get("job_id")
            self._require_job_access(session, jid)
            timestamps = args.get("timestamps")
            interval = args.get("interval")
            max_frames = args.get("max_frames", 6)
            resolution = args.get("resolution", 960)
            require(isinstance(max_frames, int) and 1 <= max_frames <= 12, BAD)
            require(isinstance(resolution, int) and 160 <= resolution <= 1920, BAD)
            items, lease_id = prepare_frames_metadata(
                self.manager, jid, timestamps, interval, max_frames, resolution, lease_ttl=30.0
            )
            with self.lock:
                session.leases.add((jid, lease_id))
            return {"job_id": jid, "lease_id": lease_id, "frames": items}

        if op == "release_lease":
            jid = args.get("job_id")
            lease_id = args.get("lease_id")
            self._require_job_access(session, jid)
            require(isinstance(lease_id, str) and lease_id, BAD)
            with self.lock:
                owned_lease = (jid, lease_id) in session.leases
                if owned_lease:
                    session.leases.discard((jid, lease_id))
                    self.manager.release_read_lease(jid, lease_id)
            require(owned_lease, "JOB_EXPIRED")
            return {"ok": True}

        if op == "export_media":
            jid = args.get("job_id")
            self._require_job_access(session, jid)
            directory = args.get("directory")
            confirm = args.get("confirm")
            require(isinstance(directory, str) and isinstance(confirm, bool), BAD)
            return _do_export_media(self.manager, jid, directory, confirm)

        raise Failure(BAD)

    def _cleanup_session(self, session: Session):
        # Atomic unsubscribe + conditional cancel under Broker.lock -> Manager.lock.
        with self.lock:
            self.sessions.pop(session.id, None)
            leases = list(session.leases)
            session.leases.clear()
            for jid, lease_id in leases:
                with contextlib.suppress(Exception):
                    self.manager.release_read_lease(jid, lease_id)
            for jid in list(session.subscriptions):
                subs = self.job_subscribers.get(jid)
                if subs is not None:
                    subs.discard(session.id)
                    if not subs:
                        self.job_subscribers.pop(jid, None)
                        with contextlib.suppress(Exception):
                            st = self.manager.status(jid)
                            if st.get("state") not in FINAL:
                                self.manager.cancel(jid)
            session.subscriptions.clear()

    def run_forever(self):
        """Block until idle timeout expires or stop is set, then shut down cleanly."""
        poll = min(1.0, max(0.05, self.idle_seconds / 10.0))
        try:
            while not self.stop.is_set():
                time.sleep(poll)
                stats = self.manager.queue_stats()
                with self.lock:
                    busy = bool(self.sessions) or stats["queued"] > 0 or stats["running"] > 0
                    if busy:
                        self._idle_since = None
                    else:
                        if self._idle_since is None:
                            self._idle_since = time.monotonic()
                        elif time.monotonic() - self._idle_since >= self.idle_seconds:
                            # Re-verify idle under lock before committing to shutdown.
                            stats2 = self.manager.queue_stats()
                            if not self.sessions and stats2["queued"] == 0 and stats2["running"] == 0:
                                self.stop.set()
                                break
        finally:
            self.shutdown()

    def shutdown(self):
        self.stop.set()
        # Wake the blocking ConnectNamedPipe in _accept_loop.
        with contextlib.suppress(Exception):
            h = ipc.connect_pipe(self.client_pipe_name, timeout_ms=100)
            h.Close()
        if self._accept_handle is not None:
            with contextlib.suppress(Exception):
                self._accept_handle.Close()
        with self.lock:
            active_handles = list(self._client_handles)
        for ch in active_handles:
            with contextlib.suppress(Exception):
                ipc.cancel_pipe_io(ch)
        self._accept_thread.join(2)
        self.manager.shutdown()


class BrokerClient:
    """Per-MCP-process client that connects to (or auto-starts) the local shared Broker."""

    def __init__(
        self,
        cfg: Config,
        *,
        auto_start: bool = True,
        connect_timeout: float = 12.0,
        io_timeout_ms: int = 30000,
    ):
        self.cfg = cfg
        self.auto_start = auto_start
        self.connect_timeout = connect_timeout
        self.io_timeout_ms = max(100, int(io_timeout_ms))
        self.fingerprint = config_fingerprint(cfg)
        self.base = cfg.workspace / ("jobs-chrome" if browser() == "Chrome" else "jobs")
        self._lock = threading.RLock()
        self._handle = None
        self._req_seq = 0
        self.broker_pid = None
        self.session_id = None
        self._ensure_connected()

    def _try_handshake(self, timeout_ms: int = 300):
        h = ipc.connect_pipe(ipc.client_address(), timeout_ms=timeout_ms)
        io_ms = min(self.io_timeout_ms, max(2000, int(timeout_ms)))
        try:
            ipc.write_pipe(
                h,
                {
                    "v": 1,
                    "type": "HELLO",
                    "protocol": BROKER_PROTOCOL_VERSION,
                    "client_pid": os.getpid(),
                    "config_fingerprint": self.fingerprint,
                },
                timeout_ms=io_ms,
            )
            reply = ipc.read_pipe(h, timeout_ms=io_ms)
            if not isinstance(reply, dict):
                raise Failure("BRIDGE_PIPE_ERROR")
            if reply.get("type") == "HELLO_ERR":
                raise Failure(reply.get("error", "BRIDGE_PIPE_ERROR"))
            require(reply.get("type") == "HELLO_OK", "BRIDGE_PIPE_ERROR")
            self._handle = h
            self.broker_pid = reply.get("broker_pid")
            self.session_id = reply.get("session_id")
            return True
        except Exception:
            with contextlib.suppress(Exception):
                h.Close()
            raise

    def _check_legacy_conflict(self):
        """Raise BRIDGE_LEGACY_CONFLICT only when a legacy exclusive MCP is confirmed on the main pipe."""
        if not ipc._pipe_exists(ipc.address()):
            return
        if ipc._pipe_exists(ipc.client_address()):
            return
        st = ipc.probe_status(self.cfg.extension, timeout_ms=500)
        if st.get("mode") == "legacy":
            raise Failure("BRIDGE_LEGACY_CONFLICT")
        if st.get("state") == "permission":
            raise Failure("BRIDGE_PERMISSION")

    def _ensure_connected(self):
        with self._lock:
            if self._handle is not None:
                return
            # Fast path: Broker already running.
            try:
                self._try_handshake(timeout_ms=250)
                return
            except Failure as exc:
                if exc.code in ("BROKER_PROTOCOL_MISMATCH", "BROKER_CONFIG_MISMATCH"):
                    raise
            except Exception:
                pass

            if not self.auto_start:
                self._check_legacy_conflict()
                raise Failure("BRIDGE_OFFLINE")

            # Coordinated cold start under per-pipe named mutex.
            with _startup_mutex(ipc.address()) as acquired:
                try:
                    self._try_handshake(timeout_ms=250)
                    return
                except Failure as exc:
                    if exc.code in ("BROKER_PROTOCOL_MISMATCH", "BROKER_CONFIG_MISMATCH"):
                        raise
                except Exception:
                    pass

                self._check_legacy_conflict()
                if not acquired:
                    raise Failure("BROKER_START_FAILED")
                spawn_broker_process()
                deadline = time.monotonic() + self.connect_timeout
                last_err = None
                while time.monotonic() < deadline:
                    try:
                        self._try_handshake(timeout_ms=250)
                        return
                    except Failure as exc:
                        if exc.code in ("BROKER_PROTOCOL_MISMATCH", "BROKER_CONFIG_MISMATCH", "BRIDGE_LEGACY_CONFLICT"):
                            raise
                        last_err = exc
                    except Exception as exc:
                        last_err = exc
                    time.sleep(0.08)
                if isinstance(last_err, Failure):
                    raise last_err
                raise Failure("BROKER_START_FAILED")

    def _drop_connection(self):
        if self._handle is not None:
            with contextlib.suppress(Exception):
                self._handle.Close()
            self._handle = None
            self.session_id = None

    def call(self, op: str, args: dict | None = None, *, retry_on_disconnect: bool = False):
        with self._lock:
            for attempt in (1, 2):
                self._ensure_connected()
                self._req_seq += 1
                req_id = self._req_seq
                read_ms = max(self.io_timeout_ms, 120000) if op in ("get_frames", "export_media") else self.io_timeout_ms
                try:
                    ipc.write_pipe(
                        self._handle,
                        {"v": 1, "type": "CALL", "id": req_id, "op": op, "args": args or {}},
                        timeout_ms=self.io_timeout_ms,
                    )
                    reply = ipc.read_pipe(self._handle, timeout_ms=read_ms)
                except Exception:
                    self._drop_connection()
                    if attempt == 1 and retry_on_disconnect and self.auto_start:
                        continue
                    raise Failure("BRIDGE_OFFLINE") from None
                if not isinstance(reply, dict) or reply.get("type") != "RESULT" or reply.get("id") != req_id:
                    self._drop_connection()
                    raise Failure("BRIDGE_PIPE_ERROR")
                if not reply.get("ok"):
                    raise Failure(reply.get("error", BAD))
                return reply.get("data")

    def watch(self, url, refresh_media=False, media_mode=None, quality=None):
        return self.call(
            "watch_video",
            {"url": url, "refresh_media": refresh_media, "media_mode": media_mode, "quality": quality},
            retry_on_disconnect=True,
        )

    def status(self, job_id):
        return self.call("get_job_status", {"job_id": job_id})

    def cancel(self, job_id):
        return self.call("cancel_job", {"job_id": job_id})

    def get_transcript(self, job_id, start_sec=0, end_sec=None, max_chars=6000, cursor=None):
        return self.call(
            "get_transcript",
            {"job_id": job_id, "start_sec": start_sec, "end_sec": end_sec, "max_chars": max_chars, "cursor": cursor},
        )

    def get_frames(self, job_id, timestamps=None, interval=None, max_frames=6, resolution=960):
        import json
        iv = None
        if interval is not None:
            iv = {"start_sec": interval.start_sec, "end_sec": interval.end_sec} if hasattr(interval, "start_sec") else interval
        res = self.call(
            "get_frames",
            {
                "job_id": job_id,
                "timestamps": timestamps,
                "interval": iv,
                "max_frames": max_frames,
                "resolution": resolution,
            },
        )
        lease_id = res["lease_id"]
        items = res["frames"]
        root = self.base / job_id
        try:
            owned(root)
            out = []
            for item in items:
                key = item.get("cache_key", "")
                require(isinstance(key, str) and bool(FRAME.fullmatch(key)), "HANDOFF_REJECTED")
                path = root / key
                require(path.parent == root, "HANDOFF_REJECTED")
                media.safe(path, True)
                image = _jpeg(str(path), int(item.get("resolution", resolution)), 80)
                out.extend([
                    json.dumps(dict(requested_sec=item["requested_sec"], actual_sec=item["actual_sec"])),
                    image,
                ])
            return out
        finally:
            with contextlib.suppress(Exception):
                self.call("release_lease", {"job_id": job_id, "lease_id": lease_id})

    def export_media(self, job_id, directory, confirm):
        return self.call("export_media", {"job_id": job_id, "directory": directory, "confirm": confirm})

    def shutdown(self):
        """Disconnect only this client session; never shut down the shared Broker."""
        with self._lock:
            self._drop_connection()


def main() -> int:
    try:
        cfg = Config.load()
        broker = Broker(cfg)
    except Failure as exc:
        if exc.code == "BRIDGE_BUSY":
            # Lost cold-start race to another Broker instance; exit quietly.
            return 0
        print(exc.code, exc.public()["message"], file=sys.stderr)
        return 1
    broker.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())

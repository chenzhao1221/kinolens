"""One local Windows pipe, DACL restricted to the interactive user's SID."""
import contextlib
import ctypes
import json
import os
import queue
import struct
import threading
import time

from .policy import Failure, require, browser

MAX_MESSAGE = 900_000
STATUS_SUFFIX = ".status"
CLIENT_SUFFIX = ".client"


def encode(message):
    data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    require(0 < len(data) <= MAX_MESSAGE)
    return struct.pack("=I", len(data)) + data


def receive(read):
    def exact(n):
        data = bytearray()
        while len(data) < n:
            b = read(n - len(data))
            if not b:
                raise EOFError
            data.extend(b)
        return data

    length, = struct.unpack("=I", exact(4))
    require(0 < length <= MAX_MESSAGE)
    obj = json.loads(exact(length).decode("utf-8"))
    require(isinstance(obj, dict) and obj.get("v") == 1)
    return obj


def identity():
    import win32api
    import win32security as sec
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), sec.TOKEN_QUERY)
    return sec.GetTokenInformation(token, sec.TokenUser)[0]


def _pipe_suffix():
    raw = os.getenv("KINOLENS_BRIDGE_PIPE_SUFFIX", "").strip()
    if not raw:
        return ""
    import re
    require(bool(re.fullmatch(r"[A-Za-z0-9._-]{1,48}", raw)), "BRIDGE_PIPE_ERROR")
    return ".instance." + raw


def address():
    import win32security as sec
    return (
        r"\\.\pipe\com.kinolens.bridge."
        + sec.ConvertSidToStringSid(identity())
        + (".chrome" if browser() == "Chrome" else "")
        + _pipe_suffix()
    )


def status_address():
    return address() + STATUS_SUFFIX


def client_address():
    return address() + CLIENT_SUFFIX


def _winerror(exc):
    win = getattr(exc, "winerror", None)
    if win is None and getattr(exc, "args", None) and isinstance(exc.args[0], int):
        win = exc.args[0]
    return win


def _security_attributes():
    import pywintypes
    import win32security as sec
    sid = identity()
    acl = sec.ACL()
    acl.AddAccessAllowedAce(sec.ACL_REVISION, 0x001F01FF, sid)
    attr = pywintypes.SECURITY_ATTRIBUTES()
    attr.SECURITY_DESCRIPTOR.SetSecurityDescriptorOwner(sid, False)
    attr.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(True, acl, False)
    return attr


def _create_pipe(name, max_instances=1, first=True):
    import win32pipe as pipe
    # FILE_FLAG_FIRST_PIPE_INSTANCE (0x80000) when first=True, FILE_FLAG_OVERLAPPED (0x40000000),
    # and PIPE_REJECT_REMOTE_CLIENTS (8).
    flags = pipe.PIPE_ACCESS_DUPLEX | 0x40000000 | (0x80000 if first else 0)
    return pipe.CreateNamedPipe(
        name, flags,
        pipe.PIPE_TYPE_BYTE | 8, max_instances, 65536, 65536, 0, _security_attributes())


def create_client_pipe(name=None, first=False, max_instances=64):
    name = name or client_address()
    try:
        return _create_pipe(name, max_instances=max_instances, first=first)
    except Exception as exc:
        win = _winerror(exc)
        exists = _pipe_exists(name) if win == 5 else False
        raise Failure(_classify_create_error(exc, exists)) from None


def _pipe_exists(name):
    """Best-effort read-only existence probe: True when the name is present but unavailable."""
    try:
        import win32pipe
        win32pipe.WaitNamedPipe(name, 1)
        return True
    except Exception as exc:
        return _winerror(exc) == 121  # ERROR_SEM_TIMEOUT: exists, every instance is busy


def _classify_create_error(exc, exists=False):
    """Map a CreateNamedPipe failure to the public bridge status code.

    Returns BRIDGE_BUSY only for a genuinely existing busy/occupied pipe;
    access denied on a fresh name is BRIDGE_PERMISSION and everything else is
    BRIDGE_PIPE_ERROR instead of being swallowed as BRIDGE_BUSY.
    """
    win = _winerror(exc)
    if win in (231, 121, 183):  # all instances busy / sem timeout / already exists
        return "BRIDGE_BUSY"
    if win == 5:  # access denied: occupied pipe vs real permission error
        return "BRIDGE_BUSY" if exists else "BRIDGE_PERMISSION"
    return "BRIDGE_PIPE_ERROR"


def listen(name=None):
    name = name or address()
    try:
        return _create_pipe(name)
    except Exception as exc:
        win = _winerror(exc)
        exists = _pipe_exists(name) if win == 5 else False
        raise Failure(_classify_create_error(exc, exists)) from None


def connect_pipe(name, timeout_ms=300):
    import win32file as f
    import win32security as sec
    import win32pipe
    # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
    win32pipe.WaitNamedPipe(name, max(1, int(timeout_ms)))
    h = f.CreateFile(name, f.GENERIC_READ | f.GENERIC_WRITE | 0x20000, 0, None,
                     f.OPEN_EXISTING, 0x110000 | f.FILE_FLAG_OVERLAPPED, None)
    try:
        descriptor = sec.GetSecurityInfo(h, sec.SE_KERNEL_OBJECT, sec.OWNER_SECURITY_INFORMATION)
        require(descriptor.GetSecurityDescriptorOwner() == identity(), "BRIDGE_OFFLINE")
    except Exception:
        try:
            h.Close()
        except Exception:
            pass
        raise
    return h


def connect():
    return connect_pipe(address(), 300)


def operation():
    import pywintypes
    import win32event
    op = pywintypes.OVERLAPPED()
    op.hEvent = win32event.CreateEvent(None, True, False, None)
    return op


def cancel_pipe_io(h):
    """Best-effort cancel of pending overlapped I/O on a Windows pipe handle."""
    import win32file as f
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.CancelIoEx.restype = ctypes.c_int
        if kernel32.CancelIoEx(int(h), None):
            return
    except Exception:
        pass
    with contextlib.suppress(Exception):
        f.CancelIo(h)


def _wait_overlapped(h, op, hr, deadline, label):
    import win32event
    import win32file as f
    try:
        if deadline is not None and hr == 997:  # ERROR_IO_PENDING
            rem = deadline - time.monotonic()
            if rem <= 0:
                cancel_pipe_io(h)
                with contextlib.suppress(Exception):
                    f.GetOverlappedResult(h, op, True)
                raise TimeoutError(f"pipe {label} timed out")
            wait_res = win32event.WaitForSingleObject(op.hEvent, max(1, int(rem * 1000)))
            if wait_res == win32event.WAIT_TIMEOUT:
                cancel_pipe_io(h)
                with contextlib.suppress(Exception):
                    f.GetOverlappedResult(h, op, True)
                raise TimeoutError(f"pipe {label} timed out")
        return f.GetOverlappedResult(h, op, True)
    finally:
        with contextlib.suppress(Exception):
            op.hEvent.Close()


def read_pipe(h, timeout_ms=None, body_timeout_ms=None):
    import win32file as f
    deadline = (
        time.monotonic() + max(0.001, float(timeout_ms) / 1000.0)
        if timeout_ms is not None
        else None
    )
    started = False

    def read(n):
        nonlocal deadline, started
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("pipe read timed out")
        op = operation()
        try:
            hr, buf = f.ReadFile(h, min(n, 65536), op)
        except Exception:
            with contextlib.suppress(Exception):
                op.hEvent.Close()
            raise
        length = _wait_overlapped(h, op, hr, deadline, "read")
        if not started and length > 0:
            started = True
            if deadline is None and body_timeout_ms is not None:
                deadline = time.monotonic() + max(0.001, float(body_timeout_ms) / 1000.0)
        return buf[:length]

    return receive(read)


def write_pipe(h, msg, timeout_ms=None):
    import win32file as f
    b = encode(msg)
    deadline = (
        time.monotonic() + max(0.001, float(timeout_ms) / 1000.0)
        if timeout_ms is not None
        else None
    )
    op = operation()
    try:
        hr, _ = f.WriteFile(h, b, op)
    except Exception:
        with contextlib.suppress(Exception):
            op.hEvent.Close()
        raise
    written = _wait_overlapped(h, op, hr, deadline, "write")
    require(written == len(b))


class Link:
    """The only reader demultiplexes attempts. A slow consumer cannot grow the queue."""
    def __init__(self, extension, status_provider=None):
        self.extension = extension
        self.status_provider = status_provider
        self.native_connected = threading.Event()
        self.online = threading.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.active = None
        self.accepted = None
        self.created = time.time()
        self.h = listen()
        self._status_h = None
        try:
            self._status_h = _create_pipe(status_address())
        except Exception:
            # Status is an optional read-only side channel; the main bridge still works.
            self._status_h = None
        self._status_thread = None
        if self._status_h is not None:
            self._status_thread = threading.Thread(target=self._serve_status, daemon=True)
            self._status_thread.start()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        import win32pipe
        while not self.stop.is_set():
            try:
                try:
                    import win32file
                    op = operation()
                    if win32pipe.ConnectNamedPipe(self.h, op) == 997:  # ERROR_IO_PENDING
                        win32file.GetOverlappedResult(self.h, op, True)
                except Exception as e:
                    if getattr(e, "winerror", None) != 535:  # client already connected
                        raise
                self.native_connected.set()
                hello = read_pipe(self.h)
                require(hello == {"v": 1, "type": "HELLO", "extension": self.extension})
                write_pipe(self.h, {"v": 1, "type": "PING"})
                require(read_pipe(self.h) == {"v": 1, "type": "PONG"})
                self.online.set()
                while not self.stop.is_set():
                    m = read_pipe(self.h)
                    if m.get("type") == "PING":
                        self.send({"v": 1, "type": "PONG"})
                        continue
                    if (m.get("type") in ("FILE_READY", "END") and self.accepted and
                            (m.get("job_id"), m.get("attempt")) == self.accepted):
                        self.send(dict(v=1, type="ACCEPTED", job_id=m["job_id"], attempt=m["attempt"]))
                        continue
                    current = self.active
                    if current and (m.get("job_id"), m.get("attempt")) == current[:2]:
                        current[2].put_nowait(m)
            except Exception:
                pass
            finally:
                self.online.clear()
                self.native_connected.clear()
                current = self.active
                try:
                    win32pipe.DisconnectNamedPipe(self.h)
                except Exception:
                    pass
                if current:
                    current[3].set()

    def _serve_status(self):
        """Answer lightweight status queries on the side channel (read-only, current-user DACL)."""
        import win32file
        import win32pipe
        while not self.stop.is_set():
            try:
                try:
                    op = operation()
                    if win32pipe.ConnectNamedPipe(self._status_h, op) == 997:  # ERROR_IO_PENDING
                        win32file.GetOverlappedResult(self._status_h, op, True)
                except Exception as e:
                    if getattr(e, "winerror", None) != 535:  # client already connected
                        raise
                msg = read_pipe(self._status_h)
                if isinstance(msg, dict) and msg.get("type") == "STATUS":
                    payload = {
                        "v": 1,
                        "type": "STATUS",
                        "pid": os.getpid(),
                        "online": bool(self.online.is_set()),
                        "native_host_connected": bool(self.native_connected.is_set()),
                        "extension_online": bool(self.online.is_set()),
                        "extension": self.extension,
                        "browser": browser(),
                        "started": self.created,
                    }
                    if callable(self.status_provider):
                        try:
                            extra = self.status_provider()
                            if isinstance(extra, dict):
                                payload.update(extra)
                        except Exception:
                            pass
                    write_pipe(self._status_h, payload)
                    # Keep the pipe connected until the probe has read the reply and closed.
                    try:
                        while True:
                            read_pipe(self._status_h)
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                try:
                    win32pipe.DisconnectNamedPipe(self._status_h)
                except Exception:
                    pass

    def send(self, msg):
        with self.lock:
            require(self.online.is_set(), "BRIDGE_OFFLINE")
            try:
                if msg["type"] == "ACCEPTED":
                    self.accepted = (msg["job_id"], msg["attempt"])
                write_pipe(self.h, msg)
            except Exception:
                raise Failure("INTERRUPTED_BROWSER_CLOSED") from None

    def begin(self, job_id, attempt):
        self.active = (job_id, attempt, queue.Queue(8), threading.Event())

    def next(self, timeout=.2):
        require(not self.active[3].is_set(), "INTERRUPTED_BROWSER_CLOSED")
        try:
            return self.active[2].get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.stop.set()
        self.online.clear()
        import win32pipe
        if self._status_h is not None:
            try:
                win32pipe.DisconnectNamedPipe(self._status_h)
            except Exception:
                pass
            try:
                self._status_h.Close()
            except Exception:
                pass
        try:
            win32pipe.DisconnectNamedPipe(self.h)
        except Exception:
            try:
                connect().Close()
            except Exception:
                pass
        self.thread.join(1)
        if self._status_thread is not None:
            self._status_thread.join(1)
        self.h.Close()


def probe_status(extension=None, timeout_ms=1000):
    """Probe an existing MCP bridge instance's read-only status channel.

    Returns a dict whose ``state`` is one of ``online``, ``offline``,
    ``unconfirmed`` (no status channel/reply), ``permission`` or ``error``.
    Never touches the main bridge pipe or terminates another process.
    """
    addr = status_address()
    try:
        import win32pipe
        win32pipe.WaitNamedPipe(addr, max(1, int(timeout_ms)))
    except Exception as exc:
        win = _winerror(exc)
        if win in (2, 3, 121, 231):
            return {"state": "unconfirmed", "reason": "status channel unavailable"}
        if win == 5:
            return {"state": "permission", "reason": "status channel access denied"}
        return {"state": "error", "reason": f"{type(exc).__name__}: {exc}"}
    handle = None
    try:
        import win32file as f
        import win32security as sec
        handle = f.CreateFile(addr, f.GENERIC_READ | f.GENERIC_WRITE | 0x20000, 0, None,
                              f.OPEN_EXISTING, 0x110000 | f.FILE_FLAG_OVERLAPPED, None)
        descriptor = sec.GetSecurityInfo(handle, sec.SE_KERNEL_OBJECT, sec.OWNER_SECURITY_INFORMATION)
        if descriptor.GetSecurityDescriptorOwner() != identity():
            return {"state": "permission", "reason": "status pipe owner mismatch"}
        io_ms = max(50, int(timeout_ms))
        try:
            write_pipe(handle, {"v": 1, "type": "STATUS"}, timeout_ms=io_ms)
            reply = read_pipe(handle, timeout_ms=io_ms)
        except TimeoutError:
            return {"state": "unconfirmed", "reason": "status query timed out"}
        except Exception as err:  # noqa: BLE001
            return {"state": "error", "reason": f"{type(err).__name__}: {err}"}
        if not isinstance(reply, dict) or reply.get("v") != 1 or reply.get("type") != "STATUS":
            return {"state": "unconfirmed", "reason": "invalid status reply"}
        if extension is not None and reply.get("extension") != extension:
            return {"state": "unconfirmed", "reason": "bridge extension mismatch"}
        online = reply.get("online") is True
        out = {
            "state": "online" if online else "offline",
            "online": online,
            "pid": reply.get("pid"),
            "extension": reply.get("extension"),
            "browser": reply.get("browser"),
            "mode": reply.get("mode", "legacy"),
            "native_host_connected": bool(reply.get("native_host_connected", online)),
            "extension_online": bool(reply.get("extension_online", online)),
        }
        if reply.get("mode") == "broker":
            out["broker_protocol"] = reply.get("broker_protocol")
            out["clients"] = reply.get("clients", 0)
            out["queued"] = reply.get("queued", 0)
            out["running"] = reply.get("running", 0)
        return out
    except Exception as exc:
        win = _winerror(exc)
        if win == 5:
            return {"state": "permission", "reason": f"{type(exc).__name__}: {exc}"}
        return {"state": "error", "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        if handle is not None:
            try:
                handle.Close()
            except Exception:
                pass

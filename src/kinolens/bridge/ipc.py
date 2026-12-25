"""One local Windows pipe, DACL restricted to the interactive user's SID."""
import json
import os
import queue
import struct
import threading
import time

from .policy import Failure, require, browser

MAX_MESSAGE = 900_000
STATUS_SUFFIX = ".status"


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


def address():
    import win32security as sec
    return r"\\.\pipe\com.kinolens.bridge." + sec.ConvertSidToStringSid(identity()) + (".chrome" if browser() == "Chrome" else "")


def status_address():
    return address() + STATUS_SUFFIX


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


def _create_pipe(name, max_instances=1):
    import win32pipe as pipe
    # FILE_FLAG_FIRST_PIPE_INSTANCE (open mode) and PIPE_REJECT_REMOTE_CLIENTS (pipe mode).
    return pipe.CreateNamedPipe(
        name, pipe.PIPE_ACCESS_DUPLEX | 0x80000 | 0x40000000,
        pipe.PIPE_TYPE_BYTE | 8, max_instances, 65536, 65536, 0, _security_attributes())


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


def connect():
    import win32file as f
    import win32security as sec
    # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
    import win32pipe
    win32pipe.WaitNamedPipe(address(), 300)
    h = f.CreateFile(address(), f.GENERIC_READ | f.GENERIC_WRITE | 0x20000, 0, None,
                     f.OPEN_EXISTING, 0x110000 | f.FILE_FLAG_OVERLAPPED, None)
    descriptor = sec.GetSecurityInfo(h, sec.SE_KERNEL_OBJECT, sec.OWNER_SECURITY_INFORMATION)
    require(descriptor.GetSecurityDescriptorOwner() == identity(), "BRIDGE_OFFLINE")
    return h


def operation():
    import pywintypes
    import win32event
    op = pywintypes.OVERLAPPED()
    op.hEvent = win32event.CreateEvent(None, True, False, None)
    return op


def read_pipe(h):
    import win32file as f
    def read(n):
        op = operation()
        _, buf = f.ReadFile(h, min(n, 65536), op)
        length = f.GetOverlappedResult(h, op, True)
        return buf[:length]
    return receive(read)


def write_pipe(h, msg):
    import win32file as f
    b = encode(msg)
    op = operation()
    f.WriteFile(h, b, op)
    require(f.GetOverlappedResult(h, op, True) == len(b))


class Link:
    """The only reader demultiplexes attempts. A slow consumer cannot grow the queue."""
    def __init__(self, extension):
        self.extension = extension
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
                    write_pipe(self._status_h, {
                        "v": 1,
                        "type": "STATUS",
                        "pid": os.getpid(),
                        "online": bool(self.online.is_set()),
                        "extension": self.extension,
                        "browser": browser(),
                        "started": self.created,
                    })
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
        write_pipe(handle, {"v": 1, "type": "STATUS"})
        box = {}

        def _reader():
            try:
                box["reply"] = read_pipe(handle)
            except Exception as err:  # noqa: BLE001
                box["err"] = err

        worker = threading.Thread(target=_reader, daemon=True)
        worker.start()
        worker.join(max(0.05, int(timeout_ms) / 1000.0))
        if worker.is_alive():
            return {"state": "unconfirmed", "reason": "status query timed out"}
        if "err" in box:
            return {"state": "error", "reason": f"{type(box['err']).__name__}: {box['err']}"}
        reply = box.get("reply")
        if not isinstance(reply, dict) or reply.get("v") != 1 or reply.get("type") != "STATUS":
            return {"state": "unconfirmed", "reason": "invalid status reply"}
        if extension is not None and reply.get("extension") != extension:
            return {"state": "unconfirmed", "reason": "bridge extension mismatch"}
        online = reply.get("online") is True
        return {
            "state": "online" if online else "offline",
            "online": online,
            "pid": reply.get("pid"),
            "extension": reply.get("extension"),
            "browser": reply.get("browser"),
        }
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

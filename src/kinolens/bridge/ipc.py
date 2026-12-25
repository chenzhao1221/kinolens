"""One local Windows pipe, DACL restricted to the interactive user's SID."""
import json
import queue
import struct
import threading

from .policy import Failure, require, browser

MAX_MESSAGE = 900_000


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


def listen():
    import pywintypes
    import win32pipe as pipe
    import win32security as sec
    sid = identity()
    acl = sec.ACL()
    acl.AddAccessAllowedAce(sec.ACL_REVISION, 0x001F01FF, sid)
    attr = pywintypes.SECURITY_ATTRIBUTES()
    attr.SECURITY_DESCRIPTOR.SetSecurityDescriptorOwner(sid, False)
    attr.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(True, acl, False)
    try:
        # FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_REJECT_REMOTE_CLIENTS
        return pipe.CreateNamedPipe(address(), pipe.PIPE_ACCESS_DUPLEX | 0x80000 | 0x40000000,
                                    pipe.PIPE_TYPE_BYTE | 8, 1, 65536, 65536, 0, attr)
    except Exception:
        raise Failure("BRIDGE_BUSY") from None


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
        self.h = listen()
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
        try:
            win32pipe.DisconnectNamedPipe(self.h)
        except Exception:
            try:
                connect().Close()
            except Exception:
                pass
        self.thread.join(1)
        self.h.Close()

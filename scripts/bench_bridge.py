"""Windows S3/S4 local transport check. No registry, Edge, network or user profile changes."""
import base64
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from kinolens.bridge import ipc, media

EXT = "a" * 32
CODE = """
import sys,msvcrt,os
from kinolens.bridge import ipc, native_host
ipc.address = lambda: sys.argv[1]
for s in (sys.stdin, sys.stdout): msvcrt.setmode(s.fileno(),os.O_BINARY)
native_host.relay("a"*32,sys.stdin.buffer,sys.stdout.buffer)
"""


def run(size, host_first):
    import win32api
    import win32process
    address = ipc.address() + ".bench-" + str(os.getpid())
    original = ipc.address
    ipc.address = lambda: address
    link = None
    try:
        if not host_first:
            link = ipc.Link(EXT)
        child = subprocess.Popen([sys.executable, "-c", CODE, address], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        def post(t, **fields):
            child.stdin.write(ipc.encode(dict(v=1, type=t, **fields)))
            child.stdin.flush()

        def read():
            return ipc.receive(child.stdout.read)
        if host_first:
            time.sleep(.6)
            link = ipc.Link(EXT)
        assert read()["type"] == "PING"
        post("PONG")
        assert link.online.wait(3)
        job = dict(v=1, job_id="test", attempt=1)
        link.begin("test", 1)
        link.send(dict(**job, type="START"))
        assert read()["type"] == "START"
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            payload = bytes(range(256)) * (size // 256)
            data = base64.b64encode(payload).decode()
            n = 100 * 1024**2 // size
            obj = media.Chunks(folder, "ts", n * size, size)
            def transfer(i):
                post("CHUNK", job_id="test", attempt=1, seq=i, data=data, byte_count=size, last=i == n-1)
                obj.append(link.next(5))
                link.send(dict(**job, type="ACK", seq=i))
                assert read()["seq"] == i
            start = time.perf_counter()
            usage = []
            for i in range(n):
                transfer(i)
                if i in (n//4, n//2, n-1):
                    usage.append([round(win32process.GetProcessMemoryInfo(h)["WorkingSetSize"]/2**20, 2)
                                  for h in (win32api.GetCurrentProcess(), int(child._handle))])
            f = obj.finish(dict(seq=n, parts=1, bytes=n*size))
            elapsed = time.perf_counter() - start
            expected = hashlib.sha256()
            actual = hashlib.sha256()
            with f.open("rb") as stream:
                for _ in range(n):
                    expected.update(payload)
                    actual.update(stream.read(size))
            assert expected.digest() == actual.digest()
            f.unlink()
            obj = media.Chunks(folder, "ts", n * size, size)
            transfer(0)
            before = time.perf_counter()
            link.send(dict(**job, type="CANCEL"))
            assert read()["type"] == "CANCEL"
            post("CANCELED", job_id="test", attempt=1)
            assert link.next(5)["type"] == "CANCELED"
            obj.close()
            assert not list(folder.iterdir())
            print(size, host_first, "MiB/s", round(100/elapsed, 2), "WS MiB", usage,
                  "cancel ms", round(1000*(time.perf_counter()-before), 2), flush=True)
    finally:
        child.stdin.close()
        child.wait(timeout=5)
        if link:
            link.close()
        ipc.address = original


if __name__ == "__main__":
    run(262144, True)
    run(524288, False)

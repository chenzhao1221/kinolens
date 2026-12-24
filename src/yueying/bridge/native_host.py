"""Framed relay only. The host never interprets file names or opens media."""
import os
import sys
import threading

from .ipc import connect, encode, read_pipe, receive, write_pipe
from .policy import Config, require


def relay(extension, stdin, stdout):
    stopped = threading.Event()
    connected = threading.Event()
    handle = None

    def from_edge():
        try:
            while True:
                msg = receive(stdin.read)
                require(msg.get("type") in {"PROGRESS", "DIAG", "FILE_READY", "CHUNK", "END",
                                            "CANCELED", "ERROR", "PONG", "PING"})
                connected.wait()
                write_pipe(handle, msg)
        except Exception:
            stopped.set()
            if handle is not None:
                # Edge went away. End both directions even on a blocked synchronous ReadFile.
                os._exit(0)

    threading.Thread(target=from_edge, daemon=True).start()
    delay = .1
    while not stopped.is_set():
        try:
            handle = connect()
            break
        except Exception:
            stopped.wait(delay)
            delay = min(delay * 2, 5)
    if handle is None:
        return
    try:
        write_pipe(handle, {"v": 1, "type": "HELLO", "extension": extension})
        connected.set()
        while True:
            data = encode(read_pipe(handle))
            stdout.write(data)
            stdout.flush()
    finally:
        handle.Close()


def main():
    try:
        import msvcrt
        cfg = Config.load()
        require(sys.argv[1] == f"chrome-extension://{cfg.extension}/")
        for stream in (sys.stdin, sys.stdout):
            msvcrt.setmode(stream.fileno(), os.O_BINARY)
        relay(cfg.extension, sys.stdin.buffer, sys.stdout.buffer)
    except Exception:
        print("Yueying bridge disconnected", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Serial acquisition with per-attempt mailboxes and a disk-backed ready cache."""
import contextlib
import hashlib
import json
import os
import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from kinolens import report
from . import media, policy
from .policy import Failure, require, page, number


def _write_diag(job_id, key, diag):
    try:
        p = policy.config_path().parent / 'logs' / 'bridge-diag.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'job_id': job_id, 'key': key, 'diag': diag}
        with p.open('a', encoding='utf8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass

FINAL = {"READY", "FAILED", "CANCELED"}
LOST = "INTERRUPTED_BROWSER_CLOSED"
INDEX = "INDEX_FAILED"
SOURCES = {"source.mp4", "raw.mp4", "raw.webm"}
SCRATCH = {"ready.tmp", "index/manifest.json.tmp",
           "index/audio.wav", "index/audio.wav.json", "index/audio.wav.txt", "index/audio.wav.srt"}
FRAME = re.compile(r"frame-[0-9]{3,4}-[0-9a-f]{16}\.jpg")


@dataclass
class Task:
    id: str
    url: str
    key: str | None
    state: str = "QUEUED"
    attempt: int = 1
    title: str = ""
    cid: str = ""
    used: float = field(default_factory=time.time)
    cancel: threading.Event = field(default_factory=threading.Event)
    error: dict | None = None
    progress: float = 0
    readers: int = 0
    size: int = 0
    info: dict = field(default_factory=dict)
    source: Path | None = None
    media_expires_at: float | None = None
    frames: dict = field(default_factory=dict)
    frame_lock: threading.Lock = field(default_factory=threading.Lock)
    page_id: str = ""

    def media_available(self):
        return (self.state == "READY" and self.media_expires_at is not None
                and time.time() < self.media_expires_at and self.source.is_file())

    def check(self):
        require(not self.cancel.is_set(), "CANCELED")

    def message(self, kind, **kw):
        return dict(v=1, job_id=self.id, attempt=self.attempt, type=kind, **kw)

    def brief(self):
        return dict(job_id=self.id, state=self.state)


def manifest(root, source):
    path = root / "index" / "manifest.json"
    media.safe(path, True)
    require(source.parent == root and source.name in SOURCES, INDEX)
    if os.path.lexists(source):
        media.safe(source, True)
    m = report.load_manifest(str(path.parent))
    require(Path(m["source"]) == source and number(m["duration"]) and m["duration"] > 0
            and isinstance(m["segments"], list) and isinstance(m["text_source"]["kind"], str), INDEX)
    for seg in m["segments"]:
        require(number(seg["start"]) and number(seg["end"]) and seg["end"] >= seg["start"]
                and isinstance(seg["text"], str), INDEX)
    return m


def owned(root):
    media.safe(root)
    marker = root / ".kinolens"
    media.safe(marker, True)
    require(marker.read_text() == root.name and str(uuid.UUID(root.name, version=4)) == root.name)
    return marker


def remove_files(root, names):
    for name in names:
        p = root / name
        if os.path.lexists(p):
            media.safe(p, True)
            p.unlink()


def clean(root):
    """Only delete known output slots of a UUID directory created by this application."""
    marker = owned(root)
    names = media.NAMES | {n + ".part" for n in media.NAMES}
    names |= {"stream.ts", "stream.mp4", "source.part.mp4", "source.mp4", "ready.json",
              "index/manifest.json", "index/.job", "index/.job.tmp"}
    names.update(p.name for p in root.iterdir() if FRAME.fullmatch(p.name))
    remove_files(root, names | SCRATCH)
    with contextlib.suppress(OSError):
        (root / "index").rmdir()
    if list(root.iterdir()) == [marker]:
        marker.unlink()
        root.rmdir()


class Manager:
    def __init__(self, cfg, link, cid_resolver=None):
        self.cfg, self.link, self.cid_resolver = cfg, link, cid_resolver
        self.base = cfg.workspace / ("jobs-chrome" if policy.browser() == "Chrome" else "jobs")
        self.base.mkdir(parents=True, exist_ok=True)
        media.safe(self.base)
        self.lock = threading.RLock()
        self.tasks = {}
        self.queue = queue.Queue()
        self._restore()
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    def _restore(self):
        for root in self.base.iterdir():
            try:
                owned(root)
                ready = root / "ready.json"
                if not ready.exists():
                    clean(root)
                    continue
                media.safe(ready, True)
                d = json.loads(ready.read_text(encoding="utf8"))
                require(d["name"] in SOURCES)
                j = Task(root.name, "", d["key"], state="READY", title=d["title"], cid=d["cid"],
                         used=ready.stat().st_mtime, source=root / d["name"], info=d["info"], progress=1)
                manifest(root, j.source)
                # Legacy ready.json mtime tracks reads. Only the index dates completion.
                expiry = d.get("media_expires_at")
                if expiry is None:
                    expiry = (root / "index/manifest.json").stat().st_mtime + self.cfg.media_ttl
                require(number(expiry))
                j.media_expires_at = expiry if j.source.exists() else None
                j.page_id = d.get("page_id", "")
                j.frames = d.get("frames", {})
                require(isinstance(j.frames, dict))
                # A crash may leave a JPEG before its ready.json replacement.
                orphaned = {p.name for p in root.iterdir() if FRAME.fullmatch(p.name) and p.name not in j.frames}
                remove_files(root, SCRATCH | orphaned)
                j.size = self._size(j)
                self.tasks[j.id] = j
            except Exception:
                continue
        self.sweep()

    def _size(self, j):
        return sum(media.safe(p, True) for p in (self.base / j.id).rglob("*") if p.is_file())

    def sweep(self, reserve=0):
        with self.lock:
            require(0 <= reserve <= self.cfg.capacity, "QUOTA_EXCEEDED")
            now = time.time()
            # Free expired inputs before evicting any analysis for capacity.
            for j in self.tasks.values():
                if j.state != "READY" or j.readers or j.media_expires_at is None:
                    continue
                if now < j.media_expires_at and os.path.lexists(j.source):
                    continue
                root = self.base / j.id
                owned(root)
                require(j.source.parent == root and j.source.name in SOURCES)
                try:
                    remove_files(root, {j.source.name})
                except PermissionError:
                    continue  # Windows sharing violation. Retry on the next sweep.
                j.media_expires_at = None
                j.size = self._size(j)
            total = sum(j.size for j in self.tasks.values())
            for j in sorted(self.tasks.values(), key=lambda x: x.used):
                if j.state not in FINAL or j.readers:
                    continue
                if now - j.used < self.cfg.ttl and total + reserve <= self.cfg.capacity:
                    continue
                if j.state == "READY":
                    clean(self.base / j.id)
                total -= j.size
                del self.tasks[j.id]
            require(total + reserve <= self.cfg.capacity, "QUOTA_EXCEEDED")

    def _check_bili_cid(self, key, cached_cid):
        if not (key and key.startswith("bili:") and cached_cid):
            return True
        parts = key.split(":")
        if len(parts) != 3:
            return True
        bv, p_num = parts[1], int(parts[2])
        if self.cid_resolver is not None:
            latest = self.cid_resolver(bv, p_num)
            return latest is None or str(latest) == str(cached_cid)
        return True

    def watch(self, url, refresh_media=False):
        canonical, key = page(url)
        # Short links and demo pages only get a media key after acquisition.
        page_id = "" if key else hashlib.sha256(canonical.encode()).hexdigest()
        with self.lock:
            self.sweep()
            matches = []
            for j in list(self.tasks.values()):
                if key:
                    matches_page = j.key == key
                else:
                    matches_page = j.page_id == page_id or (
                        not j.page_id and j.key == "mux:player" and canonical == "https://hlsjs.video-dev.org/demo/")
                if not matches_page:
                    continue
                if j.state in {"FAILED", "CANCELED"} or j.cancel.is_set():
                    continue
                if j.state == "READY" and not self._check_bili_cid(key, j.cid):
                    if not j.readers:
                        with contextlib.suppress(Exception):
                            clean(self.base / j.id)
                        del self.tasks[j.id]
                    continue
                if refresh_media and j.state == "READY" and not j.media_available():
                    continue
                matches.append(j)
            if matches:
                # Prefer a usable original, then an existing analysis over an in-flight refresh.
                j = max(matches, key=lambda t: (t.media_available(), t.state == "READY", t.used))
                self._touch(j)
                return j.brief()
            require(self.link.online.is_set(), "BRIDGE_OFFLINE")
            j = Task(str(uuid.uuid4()), canonical, key, page_id=page_id)
            self.tasks[j.id] = j
            result = j.brief()
            self.queue.put(j)
            return result

    def _touch(self, j):
        j.used = time.time()
        if j.state == "READY":
            p = self.base / j.id / "ready.json"
            media.safe(p, True)
            os.utime(p, (j.used, j.used))

    def _persist(self, j, expiry, frames, image=None):
        """Publish the deadline and frame index together, under the manager lock."""
        root = self.base / j.id
        owned(root)
        ready, tmp = root / "ready.json", root / "ready.tmp"
        data = dict(key=j.key, title=j.title, cid=j.cid, info=j.info, name=j.source.name,
                    media_expires_at=expiry, frames=frames, page_id=j.page_id)
        payload = json.dumps(data, ensure_ascii=False).encode("utf8")
        if image is None:
            size = self._size(j) + len(payload)
        else:
            # Recount if rebuilding a previously indexed but missing JPEG.
            size = self._size(j) if image.name in j.frames else j.size + media.safe(image, True)
            size += len(payload) - media.safe(ready, True)
        self.sweep(max(0, size - j.size))
        try:
            with tmp.open("xb") as f:
                f.write(payload)
            os.utime(tmp, (j.used, j.used))
            tmp.replace(ready)
        finally:
            remove_files(root, {"ready.tmp"})
        j.media_expires_at, j.frames, j.size = expiry, frames, size

    def store_frame(self, j, path, metadata):
        with self.lock:
            require(path.parent == self.base / j.id and FRAME.fullmatch(path.name))
            j.used = time.time()
            self._persist(j, j.used + self.cfg.media_ttl, j.frames | {path.name: metadata}, path)

    def lookup(self, jid):
        self.sweep()
        require(jid in self.tasks, "JOB_EXPIRED")
        j = self.tasks[jid]
        self._touch(j)
        return j

    @contextlib.contextmanager
    def read(self, jid):
        with self.lock:
            j = self.lookup(jid)
            require(j.state == "READY", "NOT_READY")
            j.readers += 1
        try:
            yield j, manifest(self.base / jid, j.source)
        finally:
            with self.lock:
                j.readers -= 1

    def status(self, jid):
        with self.lock:
            j = self.lookup(jid)
            available = j.media_available()
            out = dict(**j.brief(), progress=j.progress, error=j.error, media_available=available,
                       media_expires_at=j.media_expires_at if available else None)
            if j.state == "READY":
                m = manifest(self.base / jid, j.source)
                out.update(j.info, title=j.title, text_source=m["text_source"]["kind"],
                           excerpt="".join(s["text"] for s in m["segments"][:10])[:180],
                           capabilities={"transcript": bool(m["segments"]), "frames": True})
            return out

    def cancel(self, jid):
        with self.lock:
            j = self.lookup(jid)
            if j.state not in FINAL:
                j.cancel.set()
                if j.state == "QUEUED":
                    j.state, j.error = "CANCELED", Failure("CANCELED").public()
            return j.brief()

    def shutdown(self):
        with self.lock:
            for j in self.tasks.values():
                if j.state not in FINAL:
                    j.cancel.set()
        self.queue.put(None)
        self.worker.join(12)
        self.link.close()

    def _worker(self):
        while True:
            try:
                j = self.queue.get(timeout=60)
            except queue.Empty:
                with contextlib.suppress(Exception):
                    self.sweep()
                continue
            if j is None:
                return
            with self.lock:
                if j.cancel.is_set():
                    continue
                j.state = "OPENING_TAB"
            root = self.base / j.id
            try:
                for attempt in (1, 2):
                    j.attempt = attempt
                    j.check()
                    media.safe(self.base)
                    root.mkdir()
                    (root / ".kinolens").write_text(j.id)
                    try:
                        paths, duration, remux = self.acquire(j, root)
                        break
                    except Failure as e:
                        if attempt == 2 or e.code != "NETWORK_TEMPORARY":
                            raise
                        clean(root)
                        j.state, j.progress = "OPENING_TAB", 0
                j.check()
                j.state = "VERIFYING"
                j.source, j.info = media.verify(paths, self.cfg, duration, j.check, remux)
                j.check()
                j.state = "INDEXING"
                self.index(j, root)
                owned(root)
                remove_files(root, SCRATCH)
                with self.lock:
                    j.check()
                    media.safe(j.source, True)
                    j.used = time.time()
                    self._persist(j, j.used + self.cfg.media_ttl, {})
                    j.state, j.progress = "READY", 1
                    j.url = ""
            except Exception as exc:
                with contextlib.suppress(Exception):
                    clean(root)
                with self.lock:
                    reason = exc if isinstance(exc, Failure) else Failure(INDEX if j.state == "INDEXING"
                                                                          else "FAILED_INTEGRITY_CHECK")
                    if j.cancel.is_set():
                        reason = Failure("CANCELED")
                    j.state = "CANCELED" if reason.code == "CANCELED" else "FAILED"
                    j.error, j.url, j.used = reason.public(), "", time.time()

    def acquire(self, j, root):
        link, cfg = self.link, self.cfg
        link.begin(j.id, j.attempt)
        chunks = None
        complete = False
        deadline = time.monotonic() + 1800
        try:
            limit = min(cfg.limit, cfg.capacity)
            link.send(j.message("START", url=j.url, limit=limit, chunk=cfg.chunk))
            while True:
                j.check()
                require(time.monotonic() < deadline, "TIMEOUT")
                msg = link.next()
                if not msg:
                    continue
                j.check()
                t = msg["type"]
                if t == "ERROR":
                    complete = True
                    raise Failure(msg["code"])
                if t == "CANCELED":
                    complete = True
                    raise Failure("CANCELED")
                if t == "DIAG":
                    _write_diag(j.id, j.key, msg.get("diag"))
                    continue
                if t == "PROGRESS":
                    if msg.get("state") in ("SNIFFING", "DOWNLOADING"):
                        j.state = msg["state"]
                    if number(msg.get("progress")):
                        j.progress = min(1, msg["progress"])
                    continue
                if t == "CHUNK":
                    if chunks is None:
                        self.sweep(min(3 * limit, cfg.capacity))
                        chunks = media.Chunks(root, msg["kind"], min(limit, cfg.capacity // 3), cfg.chunk)
                    chunks.append(msg)
                    link.send(j.message("ACK", seq=msg["seq"]))
                    continue
                require(t in ("FILE_READY", "END"), "HANDOFF_REJECTED")
                key = msg.get("key", "")
                if j.url in ("https://test-streams.mux.dev/", "https://hlsjs.video-dev.org/demo/"):
                    require(key == "mux:player" and t == "END", "AMBIGUOUS_MEDIA")
                else:
                    require(key == j.key if j.key else re.fullmatch(r"dy:[0-9]{1,24}", key), "AMBIGUOUS_MEDIA")
                j.key = key
                title = msg.get("title", "")
                j.title = key if re.search(r"(?i)https?:|[/\\]|authorization|cookie|[\x00-\x1f]", title) else title[:180]
                if t == "END":
                    require(chunks and not key.startswith("bili:"), "AMBIGUOUS_MEDIA")
                    paths = [chunks.finish(msg)]
                else:
                    require(not chunks, "HANDOFF_REJECTED")
                    items = msg["files"]
                    names = [i["name"] for i in items]
                    if key.startswith("bili:"):
                        j.cid = msg.get("cid", "")
                        require(re.fullmatch("[0-9]{1,20}", j.cid) and names == ["video.m4s", "audio.m4s"]
                                and all(i.get("cid") == j.cid for i in items), "AMBIGUOUS_MEDIA")
                    else:
                        require(names in (["raw.mp4"], ["raw.webm"]), "HANDOFF_REJECTED")
                    require(len(set(i["id"] for i in items)) == len(items), "HANDOFF_REJECTED")
                    size = sum(i["bytes"] for i in items)
                    require(0 < size <= limit, "QUOTA_EXCEEDED")
                    self.sweep(size * (3 if len(items) == 2 else 1))
                    paths = []
                    for item in items:
                        paths.append(media.take(cfg, root, item, limit, j.check))
                        limit -= item["bytes"]
                j.check()
                link.send(j.message("ACCEPTED"))
                complete = True
                return paths, msg.get("duration"), t == "END"
        finally:
            if chunks:
                chunks.close()
            if not complete:
                with contextlib.suppress(Exception):
                    link.send(j.message("CANCEL"))
                    until = time.monotonic() + 4
                    while time.monotonic() < until:
                        if (link.next() or {}).get("type") in {"CANCELED", "ERROR"}:
                            break
            link.active = None

    def index(self, j, root):
        from kinolens.mcp_server import Job, build_command
        entry = root / "index"
        model = os.getenv("KINOLENS_MODEL") or "auto"
        device = os.getenv("KINOLENS_DEVICE") or "auto"
        src = str(j.source)
        cmd = build_command(src, entry, model=model)
        if "--local-only" not in cmd:
            cmd.append("--local-only")
        child = Job(j.id, src, entry, cmd, model=model, device=device, options={"browser": True})
        try:
            j.progress = 0
            while not child.wait(.15):
                j.check()
                j.progress = child.pct
            j.check()
            require(child.state == "done", INDEX)
            m = manifest(root, j.source)
            require(m["has_audio"] == j.info["has_audio"] and (not m["has_audio"] or
                    m["text_source"]["kind"] in ("subtitle", "asr")), INDEX)
        finally:
            if child.alive:
                child.kill("canceled")
            child.thread.join()

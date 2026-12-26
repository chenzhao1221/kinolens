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


_SAFE_DIAG_HOST = re.compile(r"^[a-zA-Z0-9.-]{1,128}$")
_SAFE_DIAG_CODE = re.compile(r"^[A-Z0-9_]{1,48}$")
_SAFE_DIAG_MIME = re.compile(r"^[a-zA-Z0-9/+._-]{0,64}$")
_SAFE_DIAG_TOKEN = re.compile(r"^[a-zA-Z0-9_-]{0,32}$")


def _sanitize_diag(diag):
    """Strict allowlist sanitizer for diagnostics written to bridge-diag.jsonl (no URLs, paths, titles, or raw errors)."""
    if not isinstance(diag, dict):
        return {}
    out = {}
    for k in ("stage", "errCode", "lastErr"):
        v = diag.get(k)
        if isinstance(v, str) and _SAFE_DIAG_CODE.fullmatch(v):
            out[k] = v
    ts = diag.get("tabStatus")
    if isinstance(ts, str) and ts in ("loading", "complete", "unloaded", ""):
        out["tabStatus"] = ts
    oc = diag.get("obsCount")
    if isinstance(oc, int) and not isinstance(oc, bool) and oc >= 0:
        out["obsCount"] = oc
    ah = diag.get("allHosts")
    if isinstance(ah, list):
        out["allHosts"] = [h for h in ah[:20] if isinstance(h, str) and _SAFE_DIAG_HOST.fullmatch(h)]
    os_list = diag.get("obsSummary")
    if isinstance(os_list, list):
        cleaned = []
        for item in os_list[:15]:
            if not isinstance(item, dict):
                continue
            host = item.get("host") if isinstance(item.get("host"), str) and _SAFE_DIAG_HOST.fullmatch(item["host"]) else ""
            mime = item.get("type") if isinstance(item.get("type"), str) and _SAFE_DIAG_MIME.fullmatch(item["type"]) else ""
            req_type = item.get("reqType") if isinstance(item.get("reqType"), str) and _SAFE_DIAG_TOKEN.fullmatch(item["reqType"]) else ""
            status = item.get("status") if isinstance(item.get("status"), int) and not isinstance(item.get("status"), bool) and 0 <= item["status"] < 1000 else 0
            cleaned.append({"host": host, "type": mime, "status": status, "reqType": req_type})
        out["obsSummary"] = cleaned
    dom = diag.get("dom")
    if isinstance(dom, dict):
        cdom = {}
        if isinstance(dom.get("host"), str) and _SAFE_DIAG_HOST.fullmatch(dom["host"]):
            cdom["host"] = dom["host"]
        for k in ("visState", "readyState"):
            v = dom.get(k)
            if isinstance(v, str) and _SAFE_DIAG_TOKEN.fullmatch(v):
                cdom[k] = v
        vc = dom.get("videoCount")
        if isinstance(vc, int) and not isinstance(vc, bool) and vc >= 0:
            cdom["videoCount"] = vc
        vids = dom.get("videos")
        if isinstance(vids, list):
            cvids = []
            for v in vids[:6]:
                if not isinstance(v, dict):
                    continue
                dur = v.get("dur")
                cvids.append({
                    "rs": int(v["rs"]) if isinstance(v.get("rs"), int) and not isinstance(v.get("rs"), bool) else 0,
                    "ns": int(v["ns"]) if isinstance(v.get("ns"), int) and not isinstance(v.get("ns"), bool) else 0,
                    "paused": bool(v.get("paused")),
                    "muted": bool(v.get("muted")),
                    "w": int(v["w"]) if isinstance(v.get("w"), (int, float)) and not isinstance(v.get("w"), bool) else 0,
                    "h": int(v["h"]) if isinstance(v.get("h"), (int, float)) and not isinstance(v.get("h"), bool) else 0,
                    "vw": int(v["vw"]) if isinstance(v.get("vw"), int) and not isinstance(v.get("vw"), bool) else 0,
                    "vh": int(v["vh"]) if isinstance(v.get("vh"), int) and not isinstance(v.get("vh"), bool) else 0,
                    "vis": v["vis"] if isinstance(v.get("vis"), str) and _SAFE_DIAG_TOKEN.fullmatch(v["vis"]) else "",
                    "dur": round(float(dur), 2) if number(dur) else None,
                    "srcKind": v["srcKind"] if isinstance(v.get("srcKind"), str) and _SAFE_DIAG_TOKEN.fullmatch(v["srcKind"]) else "",
                    "srcHost": v["srcHost"] if isinstance(v.get("srcHost"), str) and _SAFE_DIAG_HOST.fullmatch(v["srcHost"]) else "",
                    "enc": bool(v.get("enc")),
                })
            cdom["videos"] = cvids
        bili = dom.get("bili")
        if isinstance(bili, dict):
            cdom["bili"] = {
                "hasInit": bool(bili.get("hasInit")),
                "hasPlay": bool(bili.get("hasPlay")),
                "p": int(bili["p"]) if isinstance(bili.get("p"), int) and not isinstance(bili.get("p"), bool) else 0,
                "vCount": int(bili["vCount"]) if isinstance(bili.get("vCount"), int) and not isinstance(bili.get("vCount"), bool) else 0,
                "aCount": int(bili["aCount"]) if isinstance(bili.get("aCount"), int) and not isinstance(bili.get("aCount"), bool) else 0,
                "hasCid": bool(bili.get("hasCid")),
                "cidMatch": bool(bili.get("cidMatch")),
            }
        out["dom"] = cdom
    return out


def _write_diag(job_id, key, diag):
    try:
        p = policy.config_path().parent / 'logs' / 'bridge-diag.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'job_id': job_id, 'key': key, 'diag': _sanitize_diag(diag)}
        with p.open('a', encoding='utf8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass


FINAL = {"READY", "FAILED", "CANCELED"}
LOST = "INTERRUPTED_BROWSER_CLOSED"
INDEX = "INDEX_FAILED"
SOURCES = {"source.mp4", "raw.mp4", "raw.webm"}
SCRATCH = {"ready.tmp", "index/manifest.json.tmp", "audio.m4s",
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
    media_state: str = "pending"
    media_mode: str = "full"
    quality: str = "standard"
    reuse_transcript_from: str | None = None
    reuse_lease_id: str | None = None
    reuse_transcript_snapshot: dict | None = None
    frames: dict = field(default_factory=dict)
    frame_lock: threading.Lock = field(default_factory=threading.Lock)
    leases: dict = field(default_factory=dict)
    page_id: str = ""

    def has_active_leases(self, now=None):
        now = time.time() if now is None else now
        expired = [k for k, exp in self.leases.items() if exp <= now]
        for k in expired:
            del self.leases[k]
        return bool(self.leases)

    def media_available(self):
        return (self.state == "READY" and self.source is not None and self.media_expires_at is not None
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
    if source is not None:
        require(source.parent == root and source.name in SOURCES, INDEX)
        if os.path.lexists(source):
            media.safe(source, True)
    m = report.load_manifest(str(path.parent))
    if source is not None:
        require(Path(m["source"]) == source, INDEX)
    else:
        require(m.get("source") in (None, ""), INDEX)
    require(number(m["duration"]) and m["duration"] > 0
            and isinstance(m["segments"], list) and isinstance(m["text_source"]["kind"], str), INDEX)
    for seg in m["segments"]:
        require(number(seg["start"]) and number(seg["end"]) and seg["end"] >= seg["start"]
                and isinstance(seg["text"], str), INDEX)
    return m


def _validate_subtitle(sub, key, cid, expected_duration):
    """Validate platform subtitle payload and ownership; return normalized (segments, text_source) or None."""
    if not isinstance(sub, dict):
        return None
    raw_segs = sub.get("segments")
    if not isinstance(raw_segs, list) or not raw_segs:
        return None
    source_kind = sub.get("source_kind")
    if source_kind not in ("platform_manual", "platform_auto"):
        return None
    if key and key.startswith("bili:"):
        parts = key.split(":")
        if len(parts) != 3:
            return None
        bv, part_num = parts[1], int(parts[2])
        if str(sub.get("bvid") or "") != bv:
            return None
        if cid and str(sub.get("cid") or "") != str(cid):
            return None
        sub_part = sub.get("part")
        if sub_part is not None and int(sub_part) != part_num:
            return None
    max_end = (expected_duration + max(5.0, expected_duration * 0.1)) if (
        number(expected_duration) and expected_duration > 0) else None
    segs = []
    prev_start = -1.0
    for s in raw_segs:
        if not isinstance(s, dict):
            return None
        start, end, text = s.get("start"), s.get("end"), s.get("text")
        if not (number(start) and number(end) and end >= start and isinstance(text, str)):
            return None
        if max_end is not None and (start >= expected_duration or end > max_end):
            return None
        if prev_start >= 0 and start + 2.0 < prev_start:
            return None
        clean_text = " ".join(text.split())
        if not clean_text:
            continue
        clamped_start = max(float(start), prev_start) if prev_start >= 0 else float(start)
        if max_end is not None and clamped_start >= expected_duration:
            return None
        clamped_end = max(float(end), clamped_start)
        if max_end is not None and clamped_end > expected_duration:
            clamped_end = float(expected_duration)
        segs.append({"start": round(clamped_start, 3), "end": round(clamped_end, 3), "text": clean_text})
        prev_start = clamped_start
    if not segs:
        return None
    text_source = {
        "kind": "subtitle",
        "source_kind": source_kind,
        "provider": str(sub.get("provider") or "bilibili"),
        "language": str(sub.get("language") or "unknown"),
        "language_doc": str(sub.get("language_doc") or ""),
        "count": len(segs),
    }
    return segs, text_source


def _write_manifest_atomic(root, source, info, segments, text_source, title=""):
    idx_dir = root / "index"
    idx_dir.mkdir(exist_ok=True)
    media.safe(idx_dir)
    data = {
        "schema": report.MANIFEST_SCHEMA,
        "source": str(source) if source is not None else "",
        "title": title,
        "duration": float(info["duration"]),
        "width": int(info.get("width", 0)),
        "height": int(info.get("height", 0)),
        "has_audio": bool(info.get("has_audio", True)),
        "text_source": text_source,
        "segments": segments,
        "frames": [],
        "grids": [],
    }
    tmp = idx_dir / "manifest.json.tmp"
    dest = idx_dir / "manifest.json"
    payload = json.dumps(data, ensure_ascii=False).encode("utf8")
    try:
        with tmp.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(dest)
    finally:
        if os.path.lexists(tmp):
            tmp.unlink(missing_ok=True)


def _text_source_kind(m):
    ts = m.get("text_source") or {}
    sk = ts.get("source_kind")
    if sk in ("platform_manual", "platform_auto", "local_asr"):
        return sk
    kind = ts.get("kind") or "none"
    if kind == "asr":
        return "local_asr"
    return kind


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


def _task_satisfies(j, req_mode, req_quality, *, explicit_video=False, explicit_quality=False):
    """Return True if Task j (READY or in-flight) satisfies requested media_mode and quality.

    - Downward compatibility: higher-resolution video satisfies lower-resolution requests;
      full video satisfies text_only / audio_only requests.
    - Upward incompatibility: text_only/audio_only (not_fetched) or lower-res video does NOT
      satisfy full/video_only or higher-resolution requests.
    - Expired media never satisfies an explicit video/quality/refresh request; plain default
      watch(url) may still return an expired full-video analysis (whose status clearly marks
      media_available=False, media_state="expired") so transcript/cached frames remain readable.
    """
    if req_mode in ("text_only", "audio_only"):
        if j.state == "READY":
            return True
        return j.media_mode != "video_only" or j.reuse_transcript_from is not None

    # req_mode in ("full", "video_only")
    need_h = policy.quality_min_height(req_quality)
    if j.state == "READY":
        # A text_only / audio_only job never fetched video and cannot satisfy a full-video request.
        if j.media_state == "not_fetched" or j.source is None:
            return False
        if not j.media_available():
            if explicit_video:
                return False
            # Plain default watch(url) keeps backward-compatible access to expired analysis
            # (transcript + cached frames) while status/get_frames enforce MEDIA_EXPIRED.
            return policy.quality_min_height(j.quality) >= need_h
        w = int(j.info.get("width") or 0)
        h = int(j.info.get("height") or 0)
        short_edge = min(w, h)
        if short_edge > 0:
            if short_edge >= need_h:
                return True
            if not explicit_quality and req_quality in ("standard", "auto") and j.quality in ("standard", "auto"):
                return True
            return False
        return policy.quality_min_height(j.quality) >= need_h

    # In-flight task: must be acquiring video at >= requested quality tier.
    if j.media_mode not in ("full", "video_only"):
        return False
    return policy.quality_min_height(j.quality) >= need_h


class Manager:
    def __init__(self, cfg, link, cid_resolver=None):
        self.cfg, self.link, self.cid_resolver = cfg, link, cid_resolver
        self.base = cfg.workspace / ("jobs-chrome" if policy.browser() == "Chrome" else "jobs")
        self.base.mkdir(parents=True, exist_ok=True)
        media.safe(self.base)
        self.lock = threading.RLock()
        self.tasks = {}
        self.pending_order = []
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
                name = d.get("name")
                if name is None:
                    source = None
                else:
                    require(name in SOURCES)
                    source = root / name
                j = Task(root.name, "", d["key"], state="READY", title=d["title"], cid=d["cid"],
                         used=ready.stat().st_mtime, source=source, info=d["info"], progress=1)
                manifest(root, j.source)
                if source is None:
                    j.media_expires_at = None
                    j.media_state = d.get("media_state", "not_fetched")
                else:
                    # Legacy ready.json mtime tracks reads. Only the index dates completion.
                    expiry = d.get("media_expires_at")
                    if expiry is None:
                        expiry = (root / "index/manifest.json").stat().st_mtime + self.cfg.media_ttl
                    require(number(expiry))
                    j.media_expires_at = expiry if j.source.exists() else None
                    j.media_state = d.get("media_state") or (
                        "available" if (j.media_expires_at is not None and time.time() < j.media_expires_at) else "expired"
                    )
                j.page_id = d.get("page_id", "")
                j.media_mode = d.get("media_mode") or ("text_only" if source is None else "full")
                j.quality = (d.get("quality") or "standard").lower()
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
                if j.state != "READY" or j.readers or j.has_active_leases(now) or j.source is None or j.media_expires_at is None:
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
                j.media_state = "expired"
                j.size = self._size(j)
            total = sum(j.size for j in self.tasks.values())
            for j in sorted(self.tasks.values(), key=lambda x: x.used):
                if j.state not in FINAL or j.readers or j.has_active_leases(now):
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

    def _load_reusable_transcript(self, cand):
        """Return a verified non-empty transcript snapshot from READY task cand, or None."""
        try:
            m = manifest(self.base / cand.id, cand.source)
        except Exception:
            return None
        segs = m.get("segments")
        if not segs:
            return None
        return {
            "segments": [dict(s) for s in segs],
            "text_source": dict(m.get("text_source") or {}),
            "key": cand.key,
            "cid": cand.cid,
        }

    def watch(self, url, refresh_media=False, media_mode=None, quality=None):
        canonical, key = page(url)
        if media_mode is not None:
            require(media_mode in policy.MEDIA_MODES, "INVALID_ARGUMENT")
        if quality is not None:
            require(isinstance(quality, str) and quality.lower() in policy.QUALITIES, "INVALID_ARGUMENT")
        req_mode = media_mode or "full"
        req_quality = (quality or "standard").lower()
        # Short links and demo pages only get a media key after acquisition.
        page_id = "" if key else hashlib.sha256(canonical.encode()).hexdigest()
        with self.lock:
            self.sweep()
            matches = []
            reusable_candidates = []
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
                    if not j.readers and not j.has_active_leases():
                        with contextlib.suppress(Exception):
                            clean(self.base / j.id)
                        del self.tasks[j.id]
                    continue
                satisfies = _task_satisfies(j, req_mode, req_quality, explicit_video=bool(refresh_media or media_mode in ('full', 'video_only') or quality is not None), explicit_quality=(quality is not None))
                if refresh_media and j.state == "READY" and not j.media_available():
                    reusable_candidates.append(j)
                    continue
                if not satisfies:
                    if j.state == "READY":
                        reusable_candidates.append(j)
                    # Never interrupt an incompatible in-flight task (e.g. text_only or 360p);
                    # let it finish and queue the upgrade cleanly behind it.
                    continue
                matches.append(j)
            if matches:
                # Prefer a usable original, then higher resolution, then READY over in-flight.
                j = max(
                    matches,
                    key=lambda t: (
                        t.media_available(),
                        t.state == "READY",
                        min(int(t.info.get("width") or 0), int(t.info.get("height") or 0)),
                        t.used,
                    ),
                )
                self._touch(j)
                return j.brief()
            require(self.link.online.is_set(), "BRIDGE_OFFLINE")
            # Reuse verified non-empty transcript via an in-memory snapshot so sweep() can still
            # evict the old media file under quota pressure without losing the transcript.
            effective_mode = req_mode
            reuse_id = None
            reuse_snapshot = None
            if reusable_candidates and req_mode in ("full", "video_only"):
                for cand in sorted(reusable_candidates, key=lambda x: x.used, reverse=True):
                    snap = self._load_reusable_transcript(cand)
                    if snap is not None:
                        reuse_id = cand.id
                        reuse_snapshot = snap
                        if key and key.startswith("bili:") and media_mode in (None, "full"):
                            effective_mode = "video_only"
                        break
            j = Task(
                str(uuid.uuid4()), canonical, key, page_id=page_id,
                media_mode=effective_mode, quality=req_quality,
                reuse_transcript_from=reuse_id,
                reuse_transcript_snapshot=reuse_snapshot,
                media_state="refreshing" if reuse_id else "pending",
            )
            self.tasks[j.id] = j
            self.pending_order.append(j.id)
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
        data = dict(
            key=j.key, title=j.title, cid=j.cid, info=j.info,
            name=j.source.name if j.source is not None else None,
            media_expires_at=expiry, media_state=j.media_state,
            media_mode=j.media_mode, quality=j.quality,
            frames=frames, page_id=j.page_id,
        )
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

    def acquire_read_lease(self, jid, ttl=30.0):
        with self.lock:
            j = self.lookup(jid)
            require(j.state == "READY", "NOT_READY")
            lease_id = str(uuid.uuid4())
            j.leases[lease_id] = time.time() + max(1.0, float(ttl))
            return lease_id

    def release_read_lease(self, jid, lease_id):
        with self.lock:
            j = self.tasks.get(jid)
            if j is not None:
                j.leases.pop(lease_id, None)

    def queue_stats(self):
        with self.lock:
            queued = sum(1 for t in self.tasks.values() if t.state == "QUEUED" and not t.cancel.is_set())
            running = sum(1 for t in self.tasks.values() if t.state not in FINAL and t.state != "QUEUED")
            return {"queued": queued, "running": running}

    def status(self, jid):
        with self.lock:
            j = self.lookup(jid)
            queued_ids = [tid for tid in self.pending_order
                          if tid in self.tasks and self.tasks[tid].state == "QUEUED" and not self.tasks[tid].cancel.is_set()]
            self.pending_order = queued_ids
            if j.state == "QUEUED" and j.id in queued_ids:
                queue_position = queued_ids.index(j.id) + 1
            elif j.state not in FINAL:
                queue_position = 0
            else:
                queue_position = None
            available = j.media_available()
            if j.state == "READY":
                media_state = "available" if available else (
                    "not_fetched" if j.media_state == "not_fetched" else "expired"
                )
            elif j.state == "FAILED":
                media_state = "failed"
            elif j.state == "CANCELED":
                media_state = "canceled"
            else:
                media_state = "refreshing" if j.reuse_transcript_from else "pending"
            out = dict(
                **j.brief(),
                stage=j.state,
                progress=j.progress,
                error=j.error,
                media_available=available,
                video_available=available,
                media_state=media_state,
                media_expires_at=j.media_expires_at if available else None,
                has_cached_frames=bool(j.frames),
                transcript_available=False,
                requires_media_reauthorization=(media_state == "expired"),
                queue_position=queue_position,
                queued_count=len(queued_ids),
            )
            if j.state == "READY":
                m = manifest(self.base / jid, j.source)
                has_transcript = bool(m["segments"])
                out.update(
                    j.info,
                    title=j.title,
                    text_source=m["text_source"]["kind"],
                    text_source_kind=_text_source_kind(m),
                    transcript_available=has_transcript,
                    excerpt="".join(s["text"] for s in m["segments"][:10])[:180],
                    capabilities={"transcript": has_transcript, "frames": available or bool(j.frames)},
                )
            return out

    def _release_reuse_lease(self, j):
        if j.reuse_transcript_from and j.reuse_lease_id:
            src = self.tasks.get(j.reuse_transcript_from)
            if src is not None:
                src.leases.pop(j.reuse_lease_id, None)
            j.reuse_lease_id = None

    def cancel(self, jid):
        with self.lock:
            j = self.lookup(jid)
            if j.state not in FINAL:
                j.cancel.set()
                if j.state == "QUEUED":
                    j.state, j.error = "CANCELED", Failure("CANCELED").public()
                    if j.id in self.pending_order:
                        self.pending_order.remove(j.id)
                    self._release_reuse_lease(j)
            return j.brief()

    def shutdown(self):
        with self.lock:
            for j in self.tasks.values():
                if j.state not in FINAL:
                    j.cancel.set()
        self.queue.put(None)
        self.worker.join(12)
        self.link.close()

    def _try_reuse_transcript(self, j, root):
        """Reuse an already-verified transcript from a prior job for the same work/CID, skipping ASR."""
        snap = j.reuse_transcript_snapshot
        if snap is not None:
            if j.key and snap.get("key") and snap["key"] != j.key:
                return False
            if j.key and j.key.startswith("bili:") and snap.get("cid") and j.cid and str(snap["cid"]) != str(j.cid):
                return False
            if not snap.get("segments"):
                return False
            _write_manifest_atomic(
                root, j.source, j.info,
                snap["segments"], snap["text_source"], title=j.title,
            )
            return True
        with self.lock:
            candidates = []
            if j.reuse_transcript_from:
                p = self.tasks.get(j.reuse_transcript_from)
                if p is not None:
                    candidates.append(p)
            for t in sorted(self.tasks.values(), key=lambda x: x.used, reverse=True):
                if t.id == j.id or t.state != "READY" or t in candidates:
                    continue
                if j.key:
                    if t.key != j.key:
                        continue
                elif j.page_id and t.page_id != j.page_id:
                    continue
                else:
                    continue
                candidates.append(t)
            prev = None
            for cand in candidates:
                if cand.state != "READY":
                    continue
                if j.key and cand.key != j.key:
                    continue
                if j.key and j.key.startswith("bili:") and cand.cid and j.cid and str(cand.cid) != str(j.cid):
                    continue
                prev = cand
                break
            if prev is None:
                return False
            prev_root = self.base / prev.id
            prev_source = prev.source
        try:
            prev_m = manifest(prev_root, prev_source)
        except Exception:
            return False
        if not prev_m.get("segments"):
            return False
        _write_manifest_atomic(
            root, j.source, j.info,
            prev_m["segments"], prev_m["text_source"], title=j.title,
        )
        return True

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
                if j.id in self.pending_order:
                    self.pending_order.remove(j.id)
                if j.cancel.is_set():
                    self._release_reuse_lease(j)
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
                        acquired = self.acquire(j, root)
                        break
                    except Failure as e:
                        if attempt == 2 or e.code != "NETWORK_TEMPORARY":
                            raise
                        clean(root)
                        j.state, j.progress = "OPENING_TAB", 0
                j.check()
                kind = acquired["kind"]
                sub_payload = acquired.get("subtitle")
                if kind == "subtitle":
                    # Subtitle-direct path: no media download, no FFmpeg verify, no ASR!
                    j.state = "INDEXING"
                    dur = acquired.get("duration")
                    if not (number(dur) and dur > 0):
                        dur = max((s["end"] for s in sub_payload["segments"]), default=1.0)
                    validated = _validate_subtitle(sub_payload, j.key, j.cid, dur)
                    require(validated is not None, INDEX)
                    segs, text_source = validated
                    j.source = None
                    j.info = dict(duration=float(dur), width=0, height=0, has_audio=True, has_video=False)
                    _write_manifest_atomic(root, None, j.info, segs, text_source, title=j.title)
                    j.media_state = "not_fetched"
                elif kind == "audio_only":
                    j.state = "VERIFYING"
                    audio_path, j.info = media.verify_audio(acquired["paths"][0], acquired.get("duration"), j.check)
                    j.source = audio_path
                    j.check()
                    j.state = "INDEXING"
                    self.index(j, root, source_override=audio_path)
                    # Rewrite manifest with source="" and remove temp audio.m4s
                    m = report.load_manifest(str(root / "index"))
                    ts = dict(m.get("text_source") or {})
                    if ts.get("kind") == "asr":
                        ts["source_kind"] = "local_asr"
                    _write_manifest_atomic(root, None, j.info, m["segments"], ts, title=j.title)
                    j.source = None
                    j.media_state = "not_fetched"
                else:
                    j.state = "VERIFYING"
                    if kind == "video_only":
                        j.source, j.info = media.verify_video_only(
                            acquired["paths"][0], self.cfg, acquired.get("duration"), j.check
                        )
                    else:
                        j.source, j.info = media.verify(
                            acquired["paths"], self.cfg, acquired.get("duration"), j.check, acquired["remux"]
                        )
                    j.check()
                    j.state = "INDEXING"
                    reused = self._try_reuse_transcript(j, root)
                    if not reused:
                        if j.reuse_transcript_from is not None:
                            raise Failure(INDEX)
                        validated = _validate_subtitle(sub_payload, j.key, j.cid, j.info["duration"]) if sub_payload else None
                        if validated is not None:
                            segs, text_source = validated
                            _write_manifest_atomic(root, j.source, j.info, segs, text_source, title=j.title)
                        else:
                            self.index(j, root)
                    j.media_state = "available"
                owned(root)
                remove_files(root, SCRATCH)
                with self.lock:
                    j.check()
                    if j.source is not None:
                        media.safe(j.source, True)
                    j.used = time.time()
                    expiry = (j.used + self.cfg.media_ttl) if j.source is not None else None
                    self._persist(j, expiry, {})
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
            finally:
                with self.lock:
                    self._release_reuse_lease(j)

    def acquire(self, j, root):
        link, cfg = self.link, self.cfg
        link.begin(j.id, j.attempt)
        chunks = None
        complete = False
        deadline = time.monotonic() + 1800
        try:
            limit = min(cfg.limit, cfg.capacity)
            start_kw = dict(url=j.url, limit=limit, chunk=cfg.chunk)
            if j.media_mode != "full":
                start_kw["media_mode"] = j.media_mode
            if j.quality != "standard":
                start_kw["quality"] = j.quality
            link.send(j.message("START", **start_kw))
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
                require(t in ("FILE_READY", "END", "SUBTITLE_READY"), "HANDOFF_REJECTED")
                key = msg.get("key", "")
                if j.url in ("https://test-streams.mux.dev/", "https://hlsjs.video-dev.org/demo/"):
                    require(key == "mux:player" and t == "END", "AMBIGUOUS_MEDIA")
                elif j.key:
                    require(key == j.key, "AMBIGUOUS_MEDIA")
                elif j.url.startswith("https://b23.tv/"):
                    require(re.fullmatch(r"bili:BV[A-Za-z0-9]{10}:[1-9][0-9]{0,4}", key), "AMBIGUOUS_MEDIA")
                else:
                    require(re.fullmatch(r"dy:[0-9]{1,24}", key), "AMBIGUOUS_MEDIA")
                j.key = key
                title = msg.get("title", "")
                j.title = key if re.search(r"(?i)https?:|[/\\]|authorization|cookie|[\x00-\x1f]", title) else title[:180]
                if t == "SUBTITLE_READY":
                    require(not chunks and key.startswith("bili:"), "AMBIGUOUS_MEDIA")
                    j.cid = str(msg.get("cid", ""))
                    require(re.fullmatch("[0-9]{1,20}", j.cid), "AMBIGUOUS_MEDIA")
                    sub = msg.get("subtitle")
                    require(_validate_subtitle(sub, j.key, j.cid, msg.get("duration")) is not None, "AMBIGUOUS_MEDIA")
                    j.check()
                    link.send(j.message("ACCEPTED"))
                    complete = True
                    return dict(kind="subtitle", paths=[], duration=msg.get("duration"), remux=False, subtitle=sub)
                if t == "END":
                    require(chunks and not key.startswith("bili:"), "AMBIGUOUS_MEDIA")
                    paths = [chunks.finish(msg)]
                    kind = "full"
                else:
                    require(not chunks, "HANDOFF_REJECTED")
                    items = msg["files"]
                    names = [i["name"] for i in items]
                    if key.startswith("bili:"):
                        j.cid = str(msg.get("cid", ""))
                        require(re.fullmatch("[0-9]{1,20}", j.cid)
                                and names in (["video.m4s", "audio.m4s"], ["audio.m4s"], ["video.m4s"])
                                and all(str(i.get("cid")) == j.cid for i in items), "AMBIGUOUS_MEDIA")
                        kind = "audio_only" if names == ["audio.m4s"] else ("video_only" if names == ["video.m4s"] else "full")
                    else:
                        require(names in (["raw.mp4"], ["raw.webm"]), "HANDOFF_REJECTED")
                        kind = "full"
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
                return dict(kind=kind, paths=paths, duration=msg.get("duration"), remux=(t == "END"), subtitle=msg.get("subtitle"))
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

    def index(self, j, root, source_override=None):
        from kinolens.mcp_server import Job, build_command
        entry = root / "index"
        model = os.getenv("KINOLENS_MODEL") or "auto"
        device = os.getenv("KINOLENS_DEVICE") or "auto"
        src_path = source_override or j.source
        src = str(src_path)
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
            if source_override is None:
                m = manifest(root, j.source)
                require(m["has_audio"] == j.info["has_audio"] and (not m["has_audio"] or
                        m["text_source"]["kind"] in ("subtitle", "asr")), INDEX)
            else:
                m = report.load_manifest(str(entry))
                require(number(m["duration"]) and m["duration"] > 0 and isinstance(m["segments"], list), INDEX)
        finally:
            if child.alive:
                child.kill("canceled")
            child.thread.join()


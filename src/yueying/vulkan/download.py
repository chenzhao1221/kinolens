"""GGML model catalogue, local lookup and optional downloads for whisper.cpp.

Models already present in any of ``paths.models_dirs()`` are reused; a missing
model is downloaded into ``paths.primary_models_dir()`` with resume support.
"""
from __future__ import annotations

import os
import platform
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from . import paths

REPO = os.environ.get("YUEYING_VULKAN_REPO", "chenzhao1221/yueying-vulkan")
UA = f"yueying-vulkan/1.0 (+https://github.com/{REPO})"
BIN_ASSET = "whisper-vulkan-win-x64.zip"

HF_OFFICIAL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{name}"
HF_MIRROR = "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/{name}"

MODEL_FILES: dict[str, str] = {
    "tiny": "ggml-tiny.bin",
    "base": "ggml-base.bin",
    "small": "ggml-small.bin",
    "medium": "ggml-medium.bin",
    "large-v3": "ggml-large-v3.bin",
    "large-v3-turbo": "ggml-large-v3-turbo.bin",
    "turbo": "ggml-large-v3-turbo.bin",
    "large": "ggml-large-v3.bin",
}

# auto preference order: turbo is both fast and accurate on Vulkan
AUTO_PREFERENCE = ("large-v3-turbo", "medium", "small", "base", "tiny")

MODEL_SIZES_MB = {
    "ggml-tiny.bin": 75,
    "ggml-base.bin": 142,
    "ggml-small.bin": 466,
    "ggml-medium.bin": 1500,
    "ggml-large-v3.bin": 2900,
    "ggml-large-v3-turbo.bin": 1600,
}


def canonical_name(model_name: str) -> str:
    """Map a yueying model name / alias / file name to a catalogue key."""
    key = (model_name or "auto").strip().lower().replace("_", "-")
    if not key or key == "auto":
        return "auto"
    if key.endswith(".bin"):
        key = key[:-4]
    if key.startswith("ggml-"):
        key = key[len("ggml-"):]
    if key in MODEL_FILES and key != "turbo":
        return key
    if key == "turbo":
        return "large-v3-turbo"
    if key == "large":
        return "large-v3"
    for k in ("large-v3-turbo", "large-v3", "medium", "small", "base", "tiny"):
        if k in key:
            return k
    raise ValueError(
        f"不支持的 Vulkan Whisper 模型：{model_name!r}（可用：tiny, base, small, medium, large-v3, large-v3-turbo, auto）"
    )


def model_filename(name: str) -> str:
    key = canonical_name(name)
    if key == "auto":
        raise ValueError("auto has no single file name")
    return MODEL_FILES[key]


def find_model(name: str) -> Path | None:
    """First usable local ggml file for a concrete model name, or None."""
    fname = model_filename(name)
    for d in paths.models_dirs():
        p = d / fname
        try:
            if p.is_file() and p.stat().st_size > 1024:
                return p
        except OSError:
            continue
    return None


def find_any_auto() -> Path | None:
    for cand in AUTO_PREFERENCE:
        p = find_model(cand)
        if p is not None:
            return p
    return None


def model_path(name: str) -> Path:
    """Where a model would be downloaded to (primary dir)."""
    return paths.primary_models_dir() / model_filename(name)


# --------------------------------------------------------------------------- download helpers
def _progress(done: int, total: int, label: str) -> None:
    sys.stdout.flush()
    if total > 0:
        pct = done * 100 // total
        sys.stderr.write(f"\r  {label} {pct:3d}%  {done / 1048576:6.1f} / {total / 1048576:.1f} MB")
    else:
        sys.stderr.write(f"\r  {label} {done / 1048576:6.1f} MB")
    sys.stderr.flush()


def fetch(url: str, dest: Path, label: str = "下载", retries: int = 1) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(dest) + ".part")
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        pos = tmp.stat().st_size if tmp.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        if pos:
            req.add_header("Range", f"bytes={pos}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                resuming = getattr(r, "status", 200) == 206
                total = int(r.headers.get("Content-Length") or 0) + (pos if resuming else 0)
                mode = "ab" if resuming else "wb"
                done = pos if resuming else 0
                last_pct = -1
                with tmp.open(mode) as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        pct = done * 100 // total if total else -2
                        if pct != last_pct:
                            last_pct = pct
                            _progress(done, total, label)
            sys.stderr.write("\n")
            tmp.replace(dest)
            return dest
        except Exception as e:  # noqa: BLE001 - many network error types
            sys.stderr.write("\n")
            last_err = e
            if attempt >= retries:
                break
            time.sleep(2)
    raise RuntimeError(f"下载失败 {url}\n  {type(last_err).__name__}: {last_err}") from last_err


def _hf_urls(fname: str) -> list[str]:
    if os.environ.get("HF_ENDPOINT"):
        base = os.environ["HF_ENDPOINT"].rstrip("/")
        return [f"{base}/ggerganov/whisper.cpp/resolve/main/{fname}"]
    if os.environ.get("YUEYING_VULKAN_HF_MIRROR") == "1":
        return [HF_MIRROR.format(name=fname)]
    return [HF_OFFICIAL.format(name=fname), HF_MIRROR.format(name=fname)]


def ensure_model(name: str, log=print) -> Path:
    found = find_model(name)
    if found is not None:
        return found
    p = model_path(name)
    fname = p.name
    mb = MODEL_SIZES_MB.get(fname)
    log(f"  模型 {fname} 不存在，开始下载" + (f"（约 {mb} MB）" if mb else "") + "…")
    log("  提示：国内网络慢可设 YUEYING_VULKAN_HF_MIRROR=1 直接走镜像")
    errs: list[str] = []
    for url in _hf_urls(fname):
        try:
            fetch(url, p, label=f"下载 {fname}")
            log(f"  已保存到 {p}")
            return p
        except Exception as e:  # noqa: BLE001
            errs.append(str(e))
    raise RuntimeError(
        f"没有可用的 ggml 模型 {name}（查找目录：{', '.join(str(d) for d in paths.models_dirs())}），"
        f"下载也失败：\n  " + "\n  ".join(errs)
    )


def available_models() -> list[str]:
    out: list[str] = []
    for d in paths.models_dirs():
        try:
            for p in d.glob("ggml-*.bin"):
                if p.is_file() and p.stat().st_size > 1024 and p.name not in out:
                    out.append(p.name)
        except OSError:
            pass
    return sorted(out)


# --------------------------------------------------------------------------- binary install helpers
def _release_url(asset: str) -> str:
    return f"https://github.com/{REPO}/releases/latest/download/{asset}"


def _unzip_into(zip_path: Path, target: Path) -> list[str]:
    target.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            dest = (target / info.filename).resolve()
            if not dest.is_relative_to(target.resolve()):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, dest.open("wb") as out:
                out.write(src.read())
            names.append(info.filename)
    return names


def install_binaries(log=print, force: bool = False) -> list[str]:
    if paths.cli_ready() and not force:
        log(f"  whisper-cli 已存在，跳过：{paths.cli_path()}")
        return []
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise RuntimeError("预编译包仅适用于 Windows x64。请使用 CPU 或通过 YUEYING_VULKAN_BIN 指定本机 whisper-cli。")
    tmp_zip = paths.app_dir() / BIN_ASSET
    log("  下载 whisper-cli 二进制包（约 48 MB）…")
    fetch(_release_url(BIN_ASSET), tmp_zip, label="下载二进制")
    files = _unzip_into(tmp_zip, paths.bin_dirs()[0])
    tmp_zip.unlink(missing_ok=True)
    log(f"  已解压 {len(files)} 个文件到 {paths.bin_dirs()[0]}")
    return files


def install_fallback_icd(source, log=print) -> list[str]:
    """Copy a user-supplied pinned ICD (amdvlk64.dll + amd-vulkan64.json) next to the CLI.

    The driver stays local to this tool via VK_DRIVER_FILES; system drivers are untouched.
    """
    import shutil

    target = paths.bin_dirs()[0] / "icd"
    src = Path(source).expanduser()
    if not src.exists():
        raise RuntimeError(f"路径不存在：{src}")
    tmp_dir = None
    if src.is_file() and src.suffix.lower() == ".zip":
        tmp_dir = paths.app_dir() / "_icd_tmp"
        _unzip_into(src, tmp_dir)
        src = tmp_dir
    if src.is_dir():
        names = {p.name.lower() for p in src.rglob("*") if p.is_file()}
        if not (any(n.endswith(".dll") for n in names) and any(n.endswith(".json") for n in names)):
            raise RuntimeError(f"{src} 里没凑齐 amdvlk64.dll + amd-vulkan64.json，两者需在同一目录")
        target.mkdir(parents=True, exist_ok=True)
        n = 0
        for f in src.iterdir():
            if f.is_file():
                shutil.copy2(f, target / f.name)
                n += 1
        log(f"  已从 {src} 复制 {n} 个文件到 {target}")
    else:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target / src.name)
        log(f"  已复制 {src.name} 到 {target}；提醒：json 和 dll 需要在同一目录")
    if tmp_dir is not None:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    log("  仅对本工具生效（VK_DRIVER_FILES），不改系统设置")
    return sorted(p.name for p in target.iterdir())

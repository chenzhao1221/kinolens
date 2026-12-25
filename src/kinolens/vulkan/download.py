"""GGML model catalogue, local lookup and optional downloads for whisper.cpp.

Models already present in any of ``paths.models_dirs()`` are reused; a missing
model is downloaded into ``paths.primary_models_dir()`` with resume support and
integrity verification against the official HuggingFace ggerganov/whisper.cpp
metadata (SHA-256 + exact byte size).
"""
from __future__ import annotations

import hashlib
import os
import platform
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from . import paths

REPO = os.environ.get("KINOLENS_VULKAN_REPO", "chenzhao1221/kinolens")
UA = f"kinolens-vulkan/1.0 (+https://github.com/{REPO})"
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
    "large-v3-turbo-q5_0": "ggml-large-v3-turbo-q5_0.bin",
    "turbo": "ggml-large-v3-turbo.bin",
    "large": "ggml-large-v3.bin",
}

# Canonical catalogue keys (no aliases). Order is meaningful for error messages.
MODEL_KEYS = ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo", "large-v3-turbo-q5_0")

# Exact aliases only: never use substring matching, or "large-v3-turbo-q5_0"
# would be misidentified as the full "large-v3-turbo" model.
MODEL_ALIASES = {
    "turbo": "large-v3-turbo",
    "large": "large-v3",
    "large-v3-turbo-q5-0": "large-v3-turbo-q5_0",
}

# auto preference order: full turbo first (existing installs), then the smaller
# quantized turbo; other already-present models keep the original fallback order.
AUTO_PREFERENCE = (
    "large-v3-turbo",
    "large-v3-turbo-q5_0",
    "medium",
    "small",
    "base",
    "tiny",
)
# What auto downloads when no usable local model exists.
DEFAULT_AUTO_MODEL = "large-v3-turbo-q5_0"

MODEL_SIZES_MB = {
    "ggml-tiny.bin": 75,
    "ggml-base.bin": 142,
    "ggml-small.bin": 466,
    "ggml-medium.bin": 1500,
    "ggml-large-v3.bin": 2900,
    "ggml-large-v3-turbo.bin": 1600,
    "ggml-large-v3-turbo-q5_0.bin": 574,
}

# Official metadata from https://huggingface.co/api/models/ggerganov/whisper.cpp/tree/main
# (LFS sha256 + exact size). Used to verify downloaded model files.
MODEL_SIZE_BYTES = {
    "ggml-tiny.bin": 77691713,
    "ggml-base.bin": 147951465,
    "ggml-small.bin": 487601967,
    "ggml-medium.bin": 1533763059,
    "ggml-large-v3.bin": 3095033483,
    "ggml-large-v3-turbo.bin": 1624555275,
    "ggml-large-v3-turbo-q5_0.bin": 574041195,
}
MODEL_SHA256 = {
    "ggml-tiny.bin": "be07e048e1e599ad46341c8d2a135645097a538221678b7acdd1b1919c6e1b21",
    "ggml-base.bin": "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
    "ggml-small.bin": "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
    "ggml-medium.bin": "6c14d5adee5f86394037b4e4e8b59f1673b6cee10e3cf0b11bbdbee79c156208",
    "ggml-large-v3.bin": "64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2",
    "ggml-large-v3-turbo.bin": "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69",
    "ggml-large-v3-turbo-q5_0.bin": "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
}


def canonical_name(model_name: str) -> str:
    """Map a kinolens model name / alias / file name to an exact catalogue key."""
    raw = (model_name or "auto").strip().lower()
    if not raw or raw == "auto":
        return "auto"
    key = raw
    if key.endswith(".bin"):
        key = key[:-4]
    if key.startswith("ggml-"):
        key = key[len("ggml-"):]
    if key in MODEL_KEYS:
        return key
    if key in MODEL_ALIASES:
        return MODEL_ALIASES[key]
    raise ValueError(
        f"不支持的 Vulkan Whisper 模型：{model_name!r}（可用：tiny, base, small, medium, large-v3, "
        "large-v3-turbo, large-v3-turbo-q5_0, auto）"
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


def auto_model_preview() -> tuple[str, Path | None]:
    """The model ``auto`` would use now (without downloading) and its path if local."""
    for cand in AUTO_PREFERENCE:
        p = find_model(cand)
        if p is not None:
            return cand, p
    return DEFAULT_AUTO_MODEL, None


def find_any_auto() -> Path | None:
    return auto_model_preview()[1]


def describe_auto_model() -> str:
    name, path = auto_model_preview()
    if path is not None:
        return f"  auto model  : {name} ({path})"
    mb = MODEL_SIZES_MB.get(model_filename(name))
    return (f"  auto model  : {name} (not downloaded; default download"
            + (f" ~{mb} MB" if mb else "") + ")")


def model_path(name: str) -> Path:
    """Where a model would be downloaded to (primary dir)."""
    return paths.primary_models_dir() / model_filename(name)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_model_file(path: Path, name: str | None = None) -> None:
    """Verify a downloaded ggml file against official size and SHA-256 metadata."""
    p = Path(path)
    fname = p.name if name is None else model_filename(name)
    expected_size = MODEL_SIZE_BYTES.get(fname)
    expected_sha = MODEL_SHA256.get(fname)
    if expected_size is not None:
        try:
            actual_size = p.stat().st_size
        except OSError as e:
            raise RuntimeError(f"模型文件不存在或无法读取：{p}（{e}）") from e
        if actual_size != expected_size:
            raise RuntimeError(
                f"模型文件大小不符：{fname} 实际 {actual_size} 字节，官方应为 {expected_size} 字节"
            )
    if expected_sha is not None:
        actual_sha = sha256_file(p)
        if actual_sha.lower() != expected_sha.lower():
            raise RuntimeError(
                f"模型文件完整性校验失败：{fname} SHA-256 {actual_sha} 与官方 {expected_sha} 不一致"
            )


# --------------------------------------------------------------------------- download helpers
def _progress(done: int, total: int, label: str) -> None:
    sys.stdout.flush()
    if total > 0:
        pct = done * 100 // total
        sys.stderr.write(f"\r  {label} {pct:3d}%  {done / 1048576:6.1f} / {total / 1048576:.1f} MB")
    else:
        sys.stderr.write(f"\r  {label} {done / 1048576:6.1f} MB")
    sys.stderr.flush()


def fetch(url: str, dest: Path, label: str = "下载", retries: int = 1,
          expected_size: int | None = None, expected_sha256: str | None = None) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(dest) + ".part")
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            pos = tmp.stat().st_size if tmp.exists() else 0
            if expected_size is not None and pos == expected_size:
                # A previous run finished the .part file but stopped before rename.
                if expected_sha256 and sha256_file(tmp).lower() == expected_sha256.lower():
                    tmp.replace(dest)
                    return dest
                tmp.unlink(missing_ok=True)
                pos = 0
            if expected_size is not None and pos > expected_size:
                tmp.unlink(missing_ok=True)
                pos = 0
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            if pos:
                req.add_header("Range", f"bytes={pos}-")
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
            if expected_size is not None:
                actual_size = tmp.stat().st_size if tmp.exists() else 0
                if actual_size != expected_size:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"下载文件大小不符：{tmp.name} 实际 {actual_size} 字节，应为 {expected_size} 字节"
                    )
            if expected_sha256:
                actual = sha256_file(tmp)
                if actual.lower() != expected_sha256.lower():
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"下载文件 SHA-256 校验失败：实际 {actual}，应为 {expected_sha256}"
                    )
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
    if os.environ.get("KINOLENS_VULKAN_HF_MIRROR") == "1":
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
    log("  提示：国内网络慢可设 KINOLENS_VULKAN_HF_MIRROR=1 直接走镜像")
    expected_size = MODEL_SIZE_BYTES.get(fname)
    expected_sha = MODEL_SHA256.get(fname)
    errs: list[str] = []
    for url in _hf_urls(fname):
        try:
            fetch(url, p, label=f"下载 {fname}", expected_size=expected_size, expected_sha256=expected_sha)
            log(f"  已保存到 {p}")
            if expected_sha:
                log("  已完成官方大小与 SHA-256 完整性校验")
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
        raise RuntimeError("预编译包仅适用于 Windows x64。请使用 CPU 或通过 KINOLENS_VULKAN_BIN 指定本机 whisper-cli。")
    tmp_zip = paths.app_dir() / BIN_ASSET
    log("  下载 whisper-cli 二进制包（约 48 MB）…")
    fetch(_release_url(BIN_ASSET), tmp_zip, label="下载二进制")
    target = paths.bin_install_dir()
    files = _unzip_into(tmp_zip, target)
    tmp_zip.unlink(missing_ok=True)
    log(f"  已解压 {len(files)} 个文件到 {target}")
    return files


def install_fallback_icd(source, log=print) -> list[str]:
    """Copy a user-supplied pinned ICD (amdvlk64.dll + amd-vulkan64.json) next to the CLI.

    The driver stays local to this tool via VK_DRIVER_FILES; system drivers are untouched.
    """
    import shutil

    target = paths.bin_install_dir() / "icd"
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

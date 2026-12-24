"""Runtime and model path resolution for the Vulkan (whisper.cpp) backend.

Default layout (can be moved with env vars)::

    ~/.yueying-vulkan/
    ├── bin/
    │   ├── whisper-cli.exe
    │   ├── *.dll
    │   └── icd/                # optional pinned AMD Vulkan driver description
    └── models/
        └── ggml-*.bin

Overrides (highest priority first):
    YUEYING_VULKAN_HOME / YUYING_VK_HOME / WHISPER_VK_HOME   whole app directory
    YUEYING_VULKAN_BIN  / YUYING_VK_BIN                      bin directory only
    YUEYING_VULKAN_MODELS / YUYING_VK_MODELS / WHISPER_VK_MODELS   models directory only
    YUEYING_VULKAN_ICD                                       explicit ICD json

When no override is set, existing legacy layouts (~/.workbuddy/bin/whisper-vulkan
and ~/.workbuddy/bin/whisper-models) are reused automatically.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR_NAME = ".yueying-vulkan"
EXE_NAME = "whisper-cli.exe" if os.name == "nt" else "whisper-cli"


def _env(*names: str) -> Path | None:
    for name in names:
        v = (os.environ.get(name) or "").strip()
        if v:
            return Path(os.path.expanduser(v))
    return None


def _home_env() -> Path | None:
    return _env("YUEYING_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME")


def _bin_env() -> Path | None:
    return _env("YUEYING_VULKAN_BIN", "YUYING_VK_BIN")


def _models_env() -> Path | None:
    return _env("YUEYING_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS")


def app_dir() -> Path:
    return _home_env() or (Path.home() / APP_DIR_NAME)


def bin_dirs() -> list[Path]:
    """Candidate bin directories, highest priority first."""
    explicit = _bin_env() or _home_env()
    if explicit is not None:
        out = [explicit] if _bin_env() is not None else [explicit / "bin"]
        if _bin_env() is not None and _home_env() is not None:
            out.append(_home_env() / "bin")
        return _dedupe(out)
    return _dedupe([
        app_dir() / "bin",
        Path.home() / ".workbuddy" / "bin" / "whisper-vulkan",
    ])


def models_dirs() -> list[Path]:
    """Candidate model directories, highest priority first."""
    if _models_env() is not None or _home_env() is not None:
        out: list[Path] = []
        if _models_env() is not None:
            out.append(_models_env())
        out.append((_home_env() or app_dir()) / "models")
        return _dedupe(out)
    return _dedupe([
        app_dir() / "models",
        Path.home() / ".workbuddy" / "bin" / "whisper-models",
    ])


def primary_models_dir() -> Path:
    return _models_env() or (app_dir() / "models")


def cli_path() -> Path:
    for d in bin_dirs():
        p = d / EXE_NAME
        if p.is_file():
            return p
    return bin_dirs()[0] / EXE_NAME


def icd_path() -> Path | None:
    """Optional pinned ICD json; None means use the system driver."""
    env = _env("YUEYING_VULKAN_ICD")
    if env is not None:
        return env
    for d in bin_dirs():
        p = d / "icd" / "amd-vulkan64.json"
        if p.is_file():
            return p
    return None


def device_cache() -> Path:
    return app_dir() / "device.txt"


def cli_ready() -> bool:
    return cli_path().is_file()


def describe_layout() -> str:
    icd = icd_path()
    return (
        f"  whisper-cli : {cli_path()}{'' if cli_ready() else '  (missing)'}\n"
        f"  models      : {', '.join(str(d) for d in models_dirs())}\n"
        f"  icd         : {icd if icd else '(system driver)'}"
    )


def _dedupe(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        if p is None:
            continue
        key = os.path.normcase(os.path.abspath(str(p)))
        if key not in seen:
            seen.add(key)
            out.append(Path(os.path.expanduser(str(p))))
    return out

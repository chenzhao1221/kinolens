"""Runtime and model path resolution for the Vulkan (whisper.cpp) backend.

Default layout (can be moved with env vars or ``kinolens config``)::

    ~/.kinolens-vulkan/
    ├── bin/
    │   ├── whisper-cli.exe
    │   ├── *.dll
    │   └── icd/                # optional pinned AMD Vulkan driver description
    └── models/
        └── ggml-*.bin

Priority (highest first) for the bin and models directories:
    1. explicit environment variables (existing variables and legacy aliases)
    2. user configuration written by ``kinolens config set``
       (``vulkan_bin_dir`` / ``vulkan_models_dir`` in the bridge config.json)
    3. default directory ``~/.kinolens-vulkan/{bin,models}``

Environment variables kept for compatibility:
    KINOLENS_VULKAN_HOME / YUYING_VK_HOME / WHISPER_VK_HOME   whole app directory
    KINOLENS_VULKAN_BIN  / YUYING_VK_BIN                      bin directory only
    KINOLENS_VULKAN_MODELS / YUYING_VK_MODELS / WHISPER_VK_MODELS   models directory only
    KINOLENS_VULKAN_ICD                                       explicit ICD json

Existing whisper-cli / GGML model files are referenced in place. Nothing here
copies, moves, deletes or overwrites user-supplied resources.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_DIR_NAME = ".kinolens-vulkan"
EXE_NAME = "whisper-cli.exe" if os.name == "nt" else "whisper-cli"


def _env(*names: str) -> Path | None:
    for name in names:
        v = (os.environ.get(name) or "").strip()
        if v:
            return Path(os.path.expanduser(v))
    return None


def _home_env() -> Path | None:
    return _env("KINOLENS_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME")


def _bin_env() -> Path | None:
    return _env("KINOLENS_VULKAN_BIN", "YUYING_VK_BIN")


def _models_env() -> Path | None:
    return _env("KINOLENS_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS")


def _user_config() -> dict:
    """Read the active bridge config.json without failing on legacy/partial files."""
    try:
        from ..bridge import policy

        path = policy.config_path()
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _config_dir(key: str) -> Path | None:
    raw = _user_config().get(key)
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(os.path.expanduser(raw.strip()))
    # Config values written by `kinolens config` are absolute local directories.
    # Ignore malformed hand-edited values and fall back to the default.
    return p if p.is_absolute() else None


def configured_bin_dir() -> Path | None:
    return _config_dir("vulkan_bin_dir")


def configured_models_dir() -> Path | None:
    return _config_dir("vulkan_models_dir")


def app_dir() -> Path:
    return _home_env() or (Path.home() / APP_DIR_NAME)


def bin_dirs() -> list[Path]:
    """Candidate bin directories, highest priority first."""
    explicit = _bin_env()
    home = _home_env()
    if explicit is not None:
        out = [explicit]
        if home is not None:
            out.append(home / "bin")
        return _dedupe(out)
    if home is not None:
        return [home / "bin"]
    out: list[Path] = []
    configured = configured_bin_dir()
    if configured is not None:
        out.append(configured)
    out.append(app_dir() / "bin")
    return _dedupe(out)


def models_dirs() -> list[Path]:
    """Candidate model directories, highest priority first."""
    explicit = _models_env()
    home = _home_env()
    if explicit is not None or home is not None:
        out: list[Path] = []
        if explicit is not None:
            out.append(explicit)
        out.append((home or app_dir()) / "models")
        return _dedupe(out)
    out: list[Path] = []
    configured = configured_models_dir()
    if configured is not None:
        out.append(configured)
    out.append(app_dir() / "models")
    return _dedupe(out)


def primary_models_dir() -> Path:
    explicit = _models_env()
    if explicit is not None:
        return explicit
    home = _home_env()
    if home is not None:
        return home / "models"
    configured = configured_models_dir()
    if configured is not None:
        return configured
    return app_dir() / "models"


def bin_install_dir() -> Path:
    """Directory where a downloaded whisper-cli bundle is unpacked (respects config/env)."""
    return bin_dirs()[0]


def cli_path() -> Path:
    for d in bin_dirs():
        p = d / EXE_NAME
        if p.is_file():
            return p
    return bin_dirs()[0] / EXE_NAME


def icd_path() -> Path | None:
    """Optional pinned ICD json; None means use the system driver."""
    env = _env("KINOLENS_VULKAN_ICD")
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

"""whisper.cpp (Vulkan) transcription backend.

Contract matches ``kinolens.asr.transcribe(wav, model_name, device, language, duration, log)``:
returns ``(segments, info)`` where segments are ``[{start, end, text}]`` in seconds
and ``info`` carries language/model/device/compute_type/requested_model.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import download, paths

# Chinese whisper.cpp output tends to be traditional without punctuation; this also sets style.
PROMPT = {
    "zh": "以下是普通话的句子，用简体中文书写。",
    "ja": "以下は日本語の文章です。句読点があります。",
}

DEVICE_RE = re.compile(r"ggml_vulkan:\s*0\s*=\s*(.+?)\s*(?:\||$)", re.M)
_TS_RE = re.compile(r"^(?:(\d+):)?(\d+):(\d+)[,.](\d+)$")


class VulkanNotReady(RuntimeError):
    """The whisper-cli runtime or model is missing."""


def _parse_timestamp(value) -> float:
    """Parse 'HH:MM:SS,mmm' (or MM:SS.mmm) into seconds; '' -> 0.0."""
    s = str(value or "").strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        pass
    m = _TS_RE.match(s)
    if not m:
        raise ValueError(f"无法解析时间戳：{value!r}")
    h, mi, sec, frac = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(sec) + int(frac.ljust(3, "0")[:3]) / 1000.0


def _parse(js: dict) -> tuple[list[dict], str, float]:
    """Parse whisper-cli -oj JSON into (segments, language, language_probability).

    whisper.cpp v1.9.5 JSON writes offsets in MILLISECONDS (it multiplies its
    internal centisecond ticks by 10 before writing).  Timestamps and offsets
    therefore describe the same instant; use ``ms / 1000.0`` and never guess
    the unit from the media duration.
    """
    segs: list[dict] = []
    for item in js.get("transcription") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        off = item.get("offsets")
        if isinstance(off, dict) and ("from" in off or "to" in off):
            start = float(off.get("from", 0) or 0) / 1000.0
            end = float(off.get("to", 0) or 0) / 1000.0
        else:
            ts = item.get("timestamps") or {}
            start = _parse_timestamp(ts.get("from"))
            end = _parse_timestamp(ts.get("to"))
        segs.append({"start": start, "end": end, "text": text})
    result = js.get("result") or {}
    lang = result.get("language") or (js.get("params") or {}).get("language") or ""
    prob = result.get("language_probability")
    return segs, str(lang), float(1.0 if prob is None else prob)


def _threads() -> int:
    for name in ("KINOLENS_VULKAN_THREADS", "YUYING_VK_THREADS", "WHISPER_VK_THREADS"):
        raw = (os.environ.get(name) or "").strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
    return 8


def _device_name() -> str:
    try:
        name = paths.device_cache().read_text(encoding="utf-8").strip()
    except OSError:
        return "Vulkan GPU"
    return name or "Vulkan GPU"


def _remember_device(stderr: str) -> None:
    m = DEVICE_RE.search(stderr or "")
    if not m:
        return
    name = m.group(1).strip()
    try:
        p = paths.device_cache()
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.is_file() or p.read_text(encoding="utf-8").strip() != name:
            p.write_text(name, encoding="utf-8")
    except OSError:
        pass


def _resolve_model(model_name: str, log=print) -> tuple[str, Path]:
    """Resolve a kinolens model name to a local ggml file (downloads if needed)."""
    key = download.canonical_name(model_name)
    if key == "auto":
        name, path = download.auto_model_preview()
        if path is not None:
            return name, path
        default = download.DEFAULT_AUTO_MODEL
        mb = download.MODEL_SIZES_MB.get(download.model_filename(default))
        log(f"  还没有任何 ggml 模型，先下载 {default}"
            + (f"（约 {mb} MB）" if mb else "")
            + "；想用完整版可再下 large-v3-turbo，也可用 --model 指定已有模型")
        return default, download.ensure_model(default, log)
    p = download.find_model(key)
    if p is None:
        p = download.ensure_model(key, log)
    return key, p


def is_ready(model_name: str = "auto") -> bool:
    """True when whisper-cli and a usable local model exist (no downloading)."""
    if not paths.cli_ready():
        return False
    try:
        key = download.canonical_name(model_name)
    except ValueError:
        return False
    if key == "auto":
        return download.find_any_auto() is not None
    return download.find_model(key) is not None


def runtime_ready() -> bool:
    return paths.cli_ready()


def _run_cli(wav: str, model: Path, language: str, threads: int, log) -> dict:
    if not paths.cli_ready():
        raise VulkanNotReady(
            f"找不到 whisper-cli：{paths.cli_path()}。\n"
            "  请把 whisper-cli.exe 及配套 DLL 放进该目录，或设置 KINOLENS_VULKAN_BIN / "
            "KINOLENS_VULKAN_HOME，或用 kinolens config set --vulkan-bin-dir 指向已有安装；"
            "也可运行 python -m kinolens.vulkan.backend --install-bin"
        )
    with tempfile.TemporaryDirectory(prefix="kinolens-vk-") as td:
        prefix = Path(td) / "out"
        cmd = [
            str(paths.cli_path()),
            "-m", str(model),
            "-f", str(wav),
            "-oj",
            "-of", str(prefix),
            "-t", str(threads),
            "-l", language or "auto",
        ]
        hint = PROMPT.get((language or "").split("-")[0].lower())
        if hint:
            cmd += ["--prompt", hint]
        beam = (os.environ.get("KINOLENS_VULKAN_BEAM") or os.environ.get("YUYING_VK_BEAM") or "").strip()
        if beam.isdigit() and int(beam) > 0:
            cmd += ["-bs", beam]

        env = os.environ.copy()
        icd = paths.icd_path()
        if icd is not None:
            env["VK_DRIVER_FILES"] = str(icd)

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=7200, env=env,
            )
        except FileNotFoundError as e:
            raise VulkanNotReady(f"whisper-cli 无法启动：{e}") from e
        except subprocess.TimeoutExpired as e:
            raise RuntimeError("whisper-cli 运行超时（7200 秒）") from e

        _remember_device(proc.stderr)

        if proc.returncode != 0:
            tail = [ln for ln in (proc.stderr or proc.stdout or "").strip().splitlines() if ln.strip()][-6:]
            raise RuntimeError(
                f"whisper-cli 退出码 {proc.returncode}：{' / '.join(tail) or '(无错误输出)'}\n"
                f"  可检查：模型 {model} 是否完整；Vulkan 驱动是否可用"
                f"{'（当前使用固定 ICD：' + str(icd) + '）' if icd else '（当前使用系统驱动）'}；"
                "也可改用 --device cpu "
            )

        jf = Path(str(prefix) + ".json")
        if not jf.is_file():
            raise RuntimeError("whisper-cli 没有生成 JSON 结果（-oj 输出缺失）")
        try:
            return json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RuntimeError(f"whisper-cli 的 JSON 结果无法解析：{e}") from e


def transcribe(wav: str, model_name: str, device: str, language, duration: float, log=print):
    """Transcribe with whisper-cli on Vulkan.  Empty speech returns ([], info), not an error."""
    name, model = _resolve_model(model_name, log)
    log(f"  模型 {name}，设备 vulkan (f16)；推理走 {_device_name()}")
    js = _run_cli(wav, model, language or "", _threads(), log)
    segs, lang, prob = _parse(js)
    lang = lang or (language or "auto")
    log(f"  检测语言 {lang}（置信度 {prob:.0%}）")
    return segs, {
        "language": lang,
        "language_probability": prob,
        "model": name,
        "device": "vulkan",
        "compute_type": "f16",
        "requested_model": model_name,
        "engine": "whisper.cpp",
    }


def prepare_model(model_name: str = "auto", log=print) -> dict:
    """Ensure the ggml model exists locally and return what prepare_model() reports."""
    if not runtime_ready():
        raise VulkanNotReady("找不到 whisper-cli，请先安装 Vulkan 运行时，或选择 auto。")
    name, path = _resolve_model(model_name, log)
    return {"model": name, "device": "vulkan", "compute_type": "f16",
            "cache_dir": str(path), "requested_model": model_name}


if __name__ == "__main__":  # pragma: no cover - tiny CLI for manual runtime setup
    import sys
    if "--install-bin" in sys.argv:
        try:
            download.install_binaries()
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from None
    if "--install-model" in sys.argv:
        i = sys.argv.index("--install-model")
        download.ensure_model(sys.argv[i + 1] if len(sys.argv) > i + 1 else download.DEFAULT_AUTO_MODEL)
    print(paths.describe_layout())
    print(download.describe_auto_model())

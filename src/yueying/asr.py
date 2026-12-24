"""语音识别：优先 Vulkan (whisper.cpp)，保留 faster-whisper 的 CPU/CUDA 显式选择。

Device dispatch:
  * "vulkan": explicit Vulkan backend only; failures raise with an actionable reason.
  * "cuda" / "cpu": explicit original faster-whisper backend (optional extra ``asr``).
  * "auto": prefers Vulkan when whisper-cli is available (AMD/Windows environment);
    if Vulkan fails it tries the original backend if installed, and records the
    device that actually ran.
"""
import glob
import importlib.util
import os
import sys

from .models import MODEL_SIZES, model_repo, resolve_model  # noqa: F401  (re-exported; pure helpers live in models.py)


def _add_cuda_dlls() -> None:
    """pip 装的 nvidia-cublas-cu12 / nvidia-cudnn-cu12 把 DLL 放在 site-packages/nvidia/*/bin，
    Windows 下要手动加进搜索路径 ctranslate2 才找得到。"""
    if not sys.platform.startswith("win"):
        return
    for sp in sys.path:
        for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
            except Exception:
                pass
            if d not in os.environ.get("PATH", ""):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def _faster_whisper_available() -> bool:
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


def _vulkan_runtime_ready() -> bool:
    try:
        from .vulkan import backend as vk
        return vk.runtime_ready()
    except Exception:
        return False


def _pick_original_device(device: str):
    """Original faster-whisper device picker (no Vulkan)."""
    if device in ("cuda", "cpu"):
        return device, ("float16" if device == "cuda" else "int8")
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def pick_device(device: str):
    """返回 (device, compute_type)。auto 优先就绪的 Vulkan，否则原后端自动选择。"""
    dev = (device or "auto").strip().lower()
    if dev == "vulkan":
        return "vulkan", "f16"
    if dev in ("cuda", "cpu"):
        return dev, ("float16" if dev == "cuda" else "int8")
    if _vulkan_runtime_ready():
        return "vulkan", "f16"
    return _pick_original_device("auto")


def _require_faster_whisper() -> None:
    if not _faster_whisper_available():
        raise RuntimeError(
            "faster-whisper 未安装（可选依赖组 asr，精简安装默认不包含）。"
            "请安装：pip install -e \".[asr]\"（或 pip install \"yueying[asr]\"），"
            "或改用 --device vulkan / auto 走本地 whisper-cli + GGML。"
        )


def _load(model_name: str, device: str, compute_type: str, log):
    _require_faster_whisper()
    from faster_whisper import WhisperModel
    try:
        return WhisperModel(model_name, device=device, compute_type=compute_type)
    except Exception as e:
        msg = str(e).lower()
        # 国内访问 HuggingFace 常失败，自动换镜像再试一次
        if "HF_ENDPOINT" not in os.environ and ("huggingface" in msg or "connect" in msg or "timed out" in msg):
            log("  下载模型失败，改用镜像 hf-mirror.com 重试…")
            os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
            return WhisperModel(model_name, device=device, compute_type=compute_type)
        raise


# whisper 输出中文时经常不带标点，用 hotwords 在每个窗口都塞一句带标点的提示，引导它加标点
STYLE_HINT = {
    "zh": "以下是普通话的句子，带有标点符号。",
    "yue": "以下係廣東話嘅句子，有標點符號。",
    "ja": "以下は日本語の文章です。句読点があります。",
}


def _run(model, wav, language):
    from faster_whisper.audio import decode_audio
    audio = decode_audio(wav, sampling_rate=16000)
    if not language:
        language, _, _ = model.detect_language(audio, vad_filter=True)
    return model.transcribe(audio, language=language, beam_size=5, vad_filter=True,
                            condition_on_previous_text=False, hotwords=STYLE_HINT.get(language))


def _chain(first, rest):
    if first is not None:
        yield first
    yield from rest


def _transcribe_original(wav: str, model_name: str, device: str, language, duration: float, log=print,
                         allow_fallback: bool = False) -> tuple:
    """Original faster-whisper transcription path."""
    _require_faster_whisper()
    _add_cuda_dlls()
    requested = model_name
    dev, ct = _pick_original_device(device)
    model_name = resolve_model(requested, dev)
    log(f"  模型 {model_name}，设备 {dev} ({ct})；首次使用会下载模型，请耐心等待")
    model = gen = info = None
    if dev == "cuda":
        try:
            model = _load(model_name, dev, ct, log)
            gen, info = _run(model, wav, language)
            # 真正算出第一段才知道 GPU 能不能用
            gen = iter(gen)
            gen = _chain(next(gen, None), gen)
        except Exception as e:
            if not allow_fallback:
                raise RuntimeError(
                    f"设备 cuda 不可用（{type(e).__name__}: {str(e)[:200]}）。"
                    "请检查 CUDA 依赖（--extra cuda）或改用 --device cpu。"
                ) from e
            log(f"  GPU 不可用（{type(e).__name__}: {str(e)[:150]}），退回 CPU")
            dev, ct = "cpu", "int8"
            model = None
            if requested == "auto":
                model_name = resolve_model(requested, dev)
                log(f"  模型 {model_name}，设备 {dev} ({ct})；首次使用会下载模型，请耐心等待")
    if model is None:
        model = _load(model_name, dev, ct, log)
        gen, info = _run(model, wav, language)
    log(f"  检测语言 {info.language}（置信度 {info.language_probability:.0%}）")
    segs = []
    last_pct = -1
    for s in gen:
        text = s.text.strip()
        if text:
            segs.append({"start": float(s.start), "end": float(s.end), "text": text})
        if duration:
            pct = int(min(s.end, duration) / duration * 100)
            if pct // 10 != last_pct // 10:
                last_pct = pct
                log(f"  识别进度 {pct}%")
    return segs, {"language": info.language, "language_probability": float(info.language_probability),
                  "model": model_name, "device": dev, "compute_type": ct, "requested_model": requested,
                  "engine": "faster-whisper"}


def transcribe(wav: str, model_name: str, device: str, language, duration: float, log=print) -> tuple:
    """返回 (segments, info)。segments = [{start, end, text}]。

    Explicit device is honoured strictly (vulkan / cuda / cpu); "auto" prefers Vulkan
    when whisper-cli is present, falls back to the installed faster-whisper backend,
    and reports the device that actually ran in info["device"].
    """
    req = (device or "auto").strip().lower()
    if req == "vulkan":
        try:
            from .vulkan import backend as vk
            return vk.transcribe(wav, model_name, device, language, duration, log)
        except Exception as e:
            msg = str(e)
            raise RuntimeError(
                f"设备 vulkan 转写失败：{type(e).__name__}: {msg}\n"
                "  请检查 whisper-cli 与本地 GGML 模型是否就绪（python -c \"from yueying.vulkan import paths; print(paths.describe_layout())\"），"
                "或改用 --device cpu/auto（cpu 需要安装可选组 asr）。"
            ) from e

    if req == "auto" and _vulkan_runtime_ready():
        try:
            from .vulkan import backend as vk
            return vk.transcribe(wav, model_name, device, language, duration, log)
        except Exception as e:
            log(f"  Vulkan 转写失败（{type(e).__name__}: {str(e)[:200]}），尝试已安装的原后端")

    if req not in ("auto", "cpu", "cuda"):
        raise ValueError(f"未知设备：{device!r}（可用：auto, vulkan, cuda, cpu）")

    if not _faster_whisper_available():
        if req == "auto":
            raise RuntimeError(
                "没有可用的语音识别后端：Vulkan 不可用或未就绪，且 faster-whisper 未安装。"
                "请配置本地 whisper-cli + GGML 模型（--device vulkan/auto），或安装可选组 asr：pip install -e \".[asr]\"。"
            )
        raise RuntimeError(
            f"设备 {req} 需要 faster-whisper（可选依赖组 asr），当前精简安装未包含。"
            "请安装：pip install -e \".[asr]\"，或改用 --device vulkan / auto。"
        )
    return _transcribe_original(wav, model_name, req, language, duration, log, allow_fallback=(req == "auto"))


def _cache_dir(model_name: str) -> str:
    """Local snapshot folder of an already-downloaded model ("" if unknown)."""
    try:
        from faster_whisper.utils import download_model
        return download_model(model_name, local_files_only=True) or ""
    except Exception:
        return ""


def prepare_model(model_name: str = "auto", device: str = "auto", log=print) -> dict:
    """Download (if needed) and load the model once, e.g. for `yueying mcp --setup`.

    Returns {model, device, compute_type, cache_dir, requested_model}.
    """
    req = (device or "auto").strip().lower()
    if req == "vulkan" or (req == "auto" and _vulkan_runtime_ready()):
        from .vulkan import backend as vk
        try:
            info = vk.prepare_model(model_name, log)
            log(f"  模型 {info['model']}，设备 vulkan (f16)；推理走 {vk._device_name()}")
            return info
        except Exception as e:
            if req == "vulkan":
                raise RuntimeError(f"设备 vulkan 准备模型失败：{type(e).__name__}: {e}") from e
            log(f"  Vulkan 准备模型失败（{type(e).__name__}: {str(e)[:160]}），尝试原后端")
    _require_faster_whisper()
    _add_cuda_dlls()
    dev, ct = _pick_original_device(req)
    name = resolve_model(model_name, dev)
    log(f"  模型 {name}，设备 {dev} ({ct})；首次使用会下载模型，请耐心等待")
    try:
        model = _load(name, dev, ct, log)
    except Exception as e:
        if dev != "cuda" or req != "auto":
            raise RuntimeError(f"设备 {dev} 准备模型失败：{type(e).__name__}: {e}") from e
        log(f"  GPU 不可用（{type(e).__name__}: {str(e)[:150]}），退回 CPU")
        dev, ct = "cpu", "int8"
        name = resolve_model(model_name, dev)
        model = _load(name, dev, ct, log)
    del model
    return {"model": name, "device": dev, "compute_type": ct, "cache_dir": _cache_dir(name),
            "requested_model": model_name}

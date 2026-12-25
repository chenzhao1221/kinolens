"""Vulkan (whisper.cpp) backend: timeline parser, path/model lookup, device dispatch."""
import json
import subprocess
from pathlib import Path

import pytest

from kinolens import asr, query
from kinolens.vulkan import backend as vk
from kinolens.vulkan import download as vkdl
from kinolens.vulkan import paths as vkpaths

FIX = Path(__file__).parent / "fixtures" / "whisper_cli_sample.json"

STANDARD = {
    "transcription": [
        {
            "timestamps": {"from": "00:00:12,340", "to": "00:00:15,670"},
            "offsets": {"from": 12340, "to": 15670},
            "text": "时间轴测试",
        }
    ]
}


def test_parse_standard_offsets_are_milliseconds():
    segs, lang, prob = vk._parse(STANDARD)
    assert len(segs) == 1
    assert segs[0]["start"] == pytest.approx(12.34)
    assert segs[0]["end"] == pytest.approx(15.67)
    assert segs[0]["text"] == "时间轴测试"
    assert prob == 1.0


def test_query_12_16_hits_and_120_160_misses():
    segs, _, _ = vk._parse(STANDARD)
    m = {"segments": segs, "text_source": {"kind": "asr", "device": "vulkan", "model": "large-v3-turbo", "count": 1},
         "options": {"profile": "lean"}}
    hit, _ = query.transcript_text(m, 12.0, 16.0, "segments")
    assert "时间轴测试" in hit and "[00:12-00:16]" in hit
    par, _ = query.transcript_text(m, 12.0, 16.0, "paragraphs")
    assert "时间轴测试" in par
    miss, _ = query.transcript_text(m, 120.0, 160.0, "segments")
    assert miss == ""
    assert query.transcript_text(m, 120.0, 160.0, "paragraphs")[0] == ""


def test_parse_real_whisper_cli_fixture_timestamps_match_offsets():
    js = json.loads(FIX.read_text(encoding="utf-8"))
    items = js["transcription"]
    assert items
    for item in items:
        off, ts = item["offsets"], item["timestamps"]
        assert vk._parse_timestamp(ts["from"]) == pytest.approx(off["from"] / 1000.0, abs=1e-6)
        assert vk._parse_timestamp(ts["to"]) == pytest.approx(off["to"] / 1000.0, abs=1e-6)
    segs, lang, prob = vk._parse(js)
    assert len(segs) == len(items) and lang == "zh" and prob == 1.0
    assert segs[0]["start"] == pytest.approx(0.0)
    assert segs[1]["start"] == pytest.approx(4.36)
    assert segs[-1]["end"] == pytest.approx(21.18)
    # 100x or 10x mistakes would push the 24 s clip past 60 s / 211 s
    assert all(0.0 <= s["start"] <= s["end"] <= 25.0 for s in segs)


def test_parse_timestamp_fallback_and_empty_text():
    js = {"transcription": [
        {"timestamps": {"from": "00:01:02,500", "to": "00:01:03,000"}, "text": "x"},
        {"timestamps": {"from": "00:01:04,000", "to": "00:01:05,000"}, "text": "   "},
    ]}
    segs, _, _ = vk._parse(js)
    assert [(s["start"], s["end"], s["text"]) for s in segs] == [(62.5, 63.0, "x")]


def test_env_overrides_find_existing_runtime_and_models(tmp_path, monkeypatch):
    home = tmp_path / "vk"
    (home / "bin" / "icd").mkdir(parents=True)
    cli = home / "bin" / vkpaths.EXE_NAME
    cli.write_bytes(b"fake")
    icd = home / "bin" / "icd" / "amd-vulkan64.json"
    icd.write_text("{}", encoding="utf-8")
    models = tmp_path / "models"
    models.mkdir()
    turbo = models / "ggml-large-v3-turbo.bin"
    turbo.write_bytes(b"x" * 4096)

    monkeypatch.delenv("KINOLENS_VULKAN_BIN", raising=False)
    monkeypatch.delenv("KINOLENS_VULKAN_MODELS", raising=False)
    monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(home))
    monkeypatch.setenv("KINOLENS_VULKAN_MODELS", str(models))
    monkeypatch.delenv("KINOLENS_VULKAN_ICD", raising=False)
    assert vkpaths.cli_ready() and vkpaths.cli_path() == cli
    assert vkpaths.icd_path() == icd
    assert vkdl.find_model("large-v3-turbo") == turbo
    assert vkdl.find_model("turbo") == turbo
    assert vkdl.canonical_name("auto") == "auto"
    assert vk.is_ready("large-v3-turbo") is True
    assert vk.is_ready("auto") is True
    assert vk.is_ready("small") is False
    name, path = vk._resolve_model("large-v3-turbo", log=lambda *_: None)
    assert name == "large-v3-turbo" and path == turbo
    with pytest.raises(ValueError):
        vkdl.canonical_name("not-a-model")

    other_icd = tmp_path / "custom-icd.json"
    other_icd.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("KINOLENS_VULKAN_ICD", str(other_icd))
    assert vkpaths.icd_path() == other_icd


def test_env_override_isolated_from_legacy_runtime(tmp_path, monkeypatch):
    empty = tmp_path / "empty-vk"
    empty.mkdir()
    monkeypatch.delenv("KINOLENS_VULKAN_BIN", raising=False)
    monkeypatch.delenv("KINOLENS_VULKAN_MODELS", raising=False)
    monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(empty))
    assert vkpaths.cli_ready() is False
    assert vkpaths.cli_path().parent == empty / "bin"
    assert vkpaths.models_dirs() == [empty / "models"]


def test_explicit_vulkan_failure_raises_actionable_without_fallback(monkeypatch):
    calls = []

    def boom(*a, **k):
        calls.append("vulkan")
        raise RuntimeError("whisper-cli 退出码 3：driver crash")

    monkeypatch.setattr(asr, "_faster_whisper_available", lambda: True)
    monkeypatch.setattr(asr, "_transcribe_original", lambda *a, **k: calls.append("original"))
    monkeypatch.setattr("kinolens.vulkan.backend.transcribe", boom)
    with pytest.raises(RuntimeError, match="设备 vulkan 转写失败") as ei:
        asr.transcribe("x.wav", "small", "vulkan", "zh", 1.0, log=lambda *_: None)
    assert "whisper-cli 退出码 3" in str(ei.value)
    assert calls == ["vulkan"]


def test_auto_prefers_vulkan_and_falls_back_to_original(monkeypatch):
    monkeypatch.setattr(asr, "_vulkan_runtime_ready", lambda: True)

    def fake_vk(wav, model_name, device, language, duration, log=print):
        return [{"start": 1.0, "end": 2.0, "text": "vk"}], {
            "device": "vulkan", "model": "small", "language": "zh", "language_probability": 1.0,
            "compute_type": "f16", "requested_model": model_name, "engine": "whisper.cpp"}

    monkeypatch.setattr("kinolens.vulkan.backend.transcribe", fake_vk)
    segs, info = asr.transcribe("x.wav", "small", "auto", "zh", 2.0, log=lambda *_: None)
    assert segs[0]["text"] == "vk" and info["device"] == "vulkan"

    def boom(*a, **k):
        raise RuntimeError("vulkan crashed")

    monkeypatch.setattr("kinolens.vulkan.backend.transcribe", boom)
    monkeypatch.setattr(asr, "_faster_whisper_available", lambda: True)

    def fake_orig(wav, model_name, device, language, duration, log=print, allow_fallback=False):
        return [{"start": 0.0, "end": 1.0, "text": "cpu"}], {
            "device": "cpu", "model": "small", "language": "zh", "language_probability": 1.0,
            "compute_type": "int8", "requested_model": model_name, "engine": "faster-whisper"}

    monkeypatch.setattr(asr, "_transcribe_original", fake_orig)
    logs = []
    segs, info = asr.transcribe("x.wav", "small", "auto", "zh", 2.0, log=logs.append)
    assert segs[0]["text"] == "cpu" and info["device"] == "cpu"
    assert any("Vulkan 转写失败" in ln for ln in logs)


def test_missing_backend_gives_actionable_error(monkeypatch):
    monkeypatch.setattr(asr, "_faster_whisper_available", lambda: False)
    monkeypatch.setattr(asr, "_vulkan_runtime_ready", lambda: False)
    log = lambda *_: None
    with pytest.raises(RuntimeError, match="pip install faster-whisper"):
        asr.transcribe("x.wav", "small", "cpu", "zh", 1.0, log=log)
    with pytest.raises(RuntimeError, match="没有可用的语音识别后端"):
        asr.transcribe("x.wav", "small", "auto", "zh", 1.0, log=log)
    with pytest.raises(RuntimeError, match="whisper-cli"):
        asr.transcribe("x.wav", "small", "vulkan", "zh", 1.0, log=log)


def test_vulkan_model_cache_status_uses_local_ggml_not_hf(tmp_path, monkeypatch):
    from kinolens import mcp_server as S
    hub = tmp_path / "hub"
    hub.mkdir()
    monkeypatch.setenv("HF_HUB_CACHE", str(hub))
    home = tmp_path / "vk"
    (home / "bin").mkdir(parents=True)
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.delenv("KINOLENS_VULKAN_BIN", raising=False)
    monkeypatch.delenv("KINOLENS_VULKAN_MODELS", raising=False)
    monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(home))
    monkeypatch.setenv("KINOLENS_VULKAN_MODELS", str(models))
    # no whisper-cli yet: not cached, hint still names the model size
    assert S._model_cache_status("large-v3-turbo", "vulkan") == (False, "~1.6 GB")
    (home / "bin" / vkpaths.EXE_NAME).write_bytes(b"x")
    assert S._model_cache_status("large-v3-turbo", "vulkan") == (False, "~1.6 GB")
    (models / "ggml-large-v3-turbo.bin").write_bytes(b"x" * 4096)
    assert S._model_cache_status("large-v3-turbo", "vulkan") == (True, "~1.6 GB")
    cached, hint = S._model_cache_status("auto", "auto")
    assert cached is True and "Vulkan" in hint
    assert S._model_cache_status("small", "vulkan") == (False, "~480 MB")


def test_pick_device_vulkan(monkeypatch):
    monkeypatch.setattr(asr, "_vulkan_runtime_ready", lambda: True)
    assert asr.pick_device("vulkan") == ("vulkan", "f16")
    assert asr.pick_device("auto") == ("vulkan", "f16")
    assert asr.pick_device("cpu") == ("cpu", "int8")
    assert asr.pick_device("cuda") == ("cuda", "float16")
    monkeypatch.setattr(asr, "_vulkan_runtime_ready", lambda: False)
    monkeypatch.setattr(asr, "_pick_original_device", lambda dev: ("cpu", "int8"))
    assert asr.pick_device("auto") == ("cpu", "int8")


def test_vulkan_empty_transcription_returns_empty_segments(tmp_path, monkeypatch):
    monkeypatch.setattr(vk, "_resolve_model", lambda model_name, log=print: ("large-v3-turbo", tmp_path / "m.bin"))
    monkeypatch.setattr(vk, "_run_cli", lambda *a, **k: {"transcription": [], "result": {"language": "zh"}})
    segs, info = vk.transcribe("silent.wav", "large-v3-turbo", "vulkan", "zh", 1.0, log=lambda *_: None)
    assert segs == []
    assert info["device"] == "vulkan" and info["language"] == "zh" and info["model"] == "large-v3-turbo"
    assert info["engine"] == "whisper.cpp"


def test_run_cli_process_failure_is_not_swallowed(tmp_path, monkeypatch):
    home = tmp_path / "vk"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / vkpaths.EXE_NAME).write_bytes(b"x")
    monkeypatch.delenv("KINOLENS_VULKAN_BIN", raising=False)
    monkeypatch.delenv("KINOLENS_VULKAN_MODELS", raising=False)
    monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(home))
    monkeypatch.setattr(vk.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a[0], 2, "", "ggml_vulkan: device lost"))
    with pytest.raises(RuntimeError, match="退出码 2") as ei:
        vk._run_cli("x.wav", tmp_path / "m.bin", "zh", 4, lambda *_: None)
    assert "device lost" in str(ei.value)
    monkeypatch.setattr(vk.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", "ok"))
    with pytest.raises(RuntimeError, match="没有生成 JSON"):
        vk._run_cli("x.wav", tmp_path / "m.bin", "zh", 4, lambda *_: None)


@pytest.mark.asr
def test_real_vulkan_transcribe(TEST_MP4, tmp_path):
    """Opt-in real GPU run: actual backend must be vulkan and timestamps sane."""
    if not vk.is_ready("large-v3-turbo"):
        pytest.skip("Vulkan runtime / ggml-large-v3-turbo.bin not available")
    from kinolens import ffm
    wav = tmp_path / "a.wav"
    ffm.extract_audio(str(TEST_MP4), str(wav))
    logs = []
    segs, info = asr.transcribe(str(wav), "large-v3-turbo", "vulkan", "en", 24.0, log=logs.append)
    assert info["device"] == "vulkan" and info["engine"] == "whisper.cpp"
    assert any(ln.startswith("  模型 ") for ln in logs)
    assert any("检测语言" in ln for ln in logs)
    assert segs and all(0.0 <= s["start"] <= s["end"] <= 25.0 for s in segs)

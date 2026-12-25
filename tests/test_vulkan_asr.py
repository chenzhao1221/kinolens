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


# --------------------------------------------------------------------------- phase 07
def _isolated_vulkan_home(tmp_path, monkeypatch, name="vk-home"):
    for key in ("KINOLENS_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME",
                "KINOLENS_VULKAN_BIN", "YUYING_VK_BIN",
                "KINOLENS_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS",
                "KINOLENS_VULKAN_ICD"):
        monkeypatch.delenv(key, raising=False)
    home = tmp_path / name
    monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(home))
    return home


def test_canonical_name_exact_quantized_not_confused_with_full():
    assert vkdl.canonical_name("large-v3-turbo-q5_0") == "large-v3-turbo-q5_0"
    assert vkdl.canonical_name("large-v3-turbo-q5-0") == "large-v3-turbo-q5_0"
    assert vkdl.canonical_name("ggml-large-v3-turbo-q5_0.bin") == "large-v3-turbo-q5_0"
    assert vkdl.canonical_name("GGML-LARGE-V3-TURBO-Q5_0.BIN") == "large-v3-turbo-q5_0"
    assert vkdl.canonical_name("ggml-large-v3-turbo.bin") == "large-v3-turbo"
    assert vkdl.canonical_name("large-v3-turbo") == "large-v3-turbo"
    assert vkdl.canonical_name("turbo") == "large-v3-turbo"
    assert vkdl.canonical_name("large") == "large-v3"
    assert vkdl.model_filename("large-v3-turbo-q5_0") == "ggml-large-v3-turbo-q5_0.bin"
    assert vkdl.model_filename("ggml-large-v3-turbo-q5-0.bin") == "ggml-large-v3-turbo-q5_0.bin"
    # No substring fallback: an unknown quantized suffix must not resolve to full turbo.
    with pytest.raises(ValueError):
        vkdl.canonical_name("large-v3-turbo-q5")
    with pytest.raises(ValueError):
        vkdl.canonical_name("large-v3-turbo-extra")
    assert vkdl.MODEL_SIZE_BYTES["ggml-large-v3-turbo-q5_0.bin"] == 574041195
    assert len(vkdl.MODEL_SHA256["ggml-large-v3-turbo-q5_0.bin"]) == 64


def test_vulkan_auto_preference_prefers_full_then_quantized_then_legacy(tmp_path, monkeypatch):
    home = _isolated_vulkan_home(tmp_path, monkeypatch)
    (home / "bin").mkdir(parents=True)
    (home / "bin" / vkpaths.EXE_NAME).write_bytes(b"cli")
    md = home / "models"
    md.mkdir(parents=True)
    assert vkdl.auto_model_preview() == (vkdl.DEFAULT_AUTO_MODEL, None)
    (md / "ggml-small.bin").write_bytes(b"x" * 2048)
    assert vkdl.auto_model_preview()[0] == "small"
    q5 = md / "ggml-large-v3-turbo-q5_0.bin"
    q5.write_bytes(b"x" * 2048)
    assert vkdl.auto_model_preview() == ("large-v3-turbo-q5_0", q5)
    full = md / "ggml-large-v3-turbo.bin"
    full.write_bytes(b"x" * 2048)
    assert vkdl.auto_model_preview() == ("large-v3-turbo", full)
    assert vk.is_ready("auto") is True
    assert vk.is_ready("large-v3-turbo-q5_0") is True
    logs = []
    name, path = vk._resolve_model("auto", logs.append)
    assert name == "large-v3-turbo" and path == full
    name, path = vk._resolve_model("large-v3-turbo-q5_0", logs.append)
    assert name == "large-v3-turbo-q5_0" and path == q5


def test_vulkan_auto_downloads_quantized_when_no_model_and_explicit_is_respected(tmp_path, monkeypatch):
    home = _isolated_vulkan_home(tmp_path, monkeypatch)
    models = home / "models"
    models.mkdir(parents=True)
    calls = []

    def fake_ensure(name, log=print):
        calls.append(name)
        target = models / vkdl.model_filename(name)
        target.write_bytes(b"x" * 2048)
        return target

    monkeypatch.setattr(vkdl, "ensure_model", fake_ensure)
    logs = []
    name, path = vk._resolve_model("auto", logs.append)
    assert name == "large-v3-turbo-q5_0" and calls == ["large-v3-turbo-q5_0"]
    assert any("large-v3-turbo-q5_0" in line for line in logs)
    # Explicit non-auto model is respected even if other models exist.
    name, path = vk._resolve_model("small", logs.append)
    assert name == "small" and calls[-1] == "small"
    name, path = vk._resolve_model("large-v3-turbo", logs.append)
    assert name == "large-v3-turbo" and calls[-1] == "large-v3-turbo"


def test_download_fetch_verifies_official_size_and_sha(tmp_path):
    import hashlib
    src = tmp_path / "source-model.bin"
    src.write_bytes(b"hello official model")
    data = src.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    dest = tmp_path / "out" / "model.bin"
    vkdl.fetch(src.as_uri(), dest, retries=0, expected_size=len(data), expected_sha256=sha)
    assert dest.read_bytes() == data
    bad_sha = tmp_path / "out" / "bad-sha.bin"
    with pytest.raises(RuntimeError, match="SHA-256"):
        vkdl.fetch(src.as_uri(), bad_sha, retries=0, expected_size=len(data), expected_sha256="0" * 64)
    assert not bad_sha.exists() and not Path(str(bad_sha) + ".part").exists()
    bad_size = tmp_path / "out" / "bad-size.bin"
    with pytest.raises(RuntimeError, match="大小不符"):
        vkdl.fetch(src.as_uri(), bad_size, retries=0, expected_size=len(data) + 1, expected_sha256=sha)
    assert not bad_size.exists() and not Path(str(bad_size) + ".part").exists()
    # Local files in catalog can be verified explicitly too.
    with pytest.raises(RuntimeError, match="大小不符"):
        verify_path = tmp_path / "ggml-tiny.bin"
        verify_path.write_bytes(b"x")
        vkdl.verify_model_file(verify_path)


def test_paths_config_priority_chinese_and_spaces(tmp_path, monkeypatch):
    from kinolens.bridge import policy
    home_default = tmp_path / "默认 用户"
    monkeypatch.setenv("USERPROFILE", str(home_default))
    monkeypatch.setenv("HOME", str(home_default))
    for key in ("KINOLENS_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME",
                "KINOLENS_VULKAN_BIN", "YUYING_VK_BIN",
                "KINOLENS_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS",
                "KINOLENS_VULKAN_ICD"):
        monkeypatch.delenv(key, raising=False)
    cfg = tmp_path / "config.json"
    monkeypatch.setattr(policy, "CONFIG", cfg)
    # 1) Unconfigured: legacy default layout.
    assert vkpaths.bin_dirs() == [home_default / vkpaths.APP_DIR_NAME / "bin"]
    assert vkpaths.models_dirs() == [home_default / vkpaths.APP_DIR_NAME / "models"]
    # 2) User config with Chinese + spaces paths.
    custom_bin = tmp_path / "工具 目录" / "whisper cli"
    custom_models = tmp_path / "模型 目录 中文"
    custom_bin.mkdir(parents=True)
    custom_models.mkdir(parents=True)
    cli = custom_bin / vkpaths.EXE_NAME
    cli.write_bytes(b"fake-cli")
    model = custom_models / "ggml-large-v3-turbo-q5_0.bin"
    model.write_bytes(b"x" * 2048)
    cfg.write_text(json.dumps({
        "vulkan_bin_dir": str(custom_bin),
        "vulkan_models_dir": str(custom_models),
    }, ensure_ascii=False), encoding="utf-8")
    assert vkpaths.configured_bin_dir() == custom_bin
    assert vkpaths.configured_models_dir() == custom_models
    assert vkpaths.cli_ready() is True and vkpaths.cli_path() == cli
    assert vkpaths.bin_dirs()[0] == custom_bin
    assert vkpaths.primary_models_dir() == custom_models
    assert vkpaths.models_dirs()[0] == custom_models
    assert vkdl.find_model("large-v3-turbo-q5_0") == model
    assert vkdl.auto_model_preview() == ("large-v3-turbo-q5_0", model)
    # 3) Explicit env vars (including legacy aliases) win over user config.
    env_bin = tmp_path / "env bin 中文"
    env_models = tmp_path / "env models 中文"
    env_bin.mkdir()
    env_models.mkdir()
    env_cli = env_bin / vkpaths.EXE_NAME
    env_cli.write_bytes(b"env-cli")
    env_model = env_models / "ggml-small.bin"
    env_model.write_bytes(b"x" * 2048)
    monkeypatch.setenv("YUYING_VK_BIN", str(env_bin))
    monkeypatch.setenv("WHISPER_VK_MODELS", str(env_models))
    assert vkpaths.cli_path() == env_cli
    assert vkpaths.primary_models_dir() == env_models
    assert vkpaths.models_dirs()[0] == env_models
    assert vkdl.find_model("small") == env_model
    assert vkdl.model_path("small").parent == env_models
    # 4) Existing legacy HOME env remains isolated from the default layout.
    monkeypatch.delenv("YUYING_VK_BIN", raising=False)
    monkeypatch.delenv("WHISPER_VK_MODELS", raising=False)
    isolated = tmp_path / "isolated legacy home"
    monkeypatch.setenv("YUYING_VK_HOME", str(isolated))
    assert vkpaths.bin_dirs() == [isolated / "bin"]
    assert vkpaths.models_dirs() == [isolated / "models"]
    assert vkpaths.cli_ready() is False
    # 5) Existing files are referenced in place and never copied/moved/overwritten.
    assert str(model).startswith(str(custom_models)) and model.read_bytes() == b"x" * 2048


def test_vulkan_quantized_model_is_vulkan_only_for_faster_whisper(tmp_path, monkeypatch):
    from kinolens import models
    assert asr.resolve_model("auto", "cuda") == "large-v3-turbo"
    assert asr.resolve_model("auto", "cpu") == "small"
    with pytest.raises(ValueError, match="Vulkan"):
        models.model_repo("large-v3-turbo-q5_0")
    with pytest.raises(RuntimeError, match="仅用于 Vulkan"):
        asr._require_faster_whisper_model("large-v3-turbo-q5_0")
    assert "large-v3-turbo-q5_0" in models.VULKAN_MODEL_SIZES
    assert models.VULKAN_MODEL_SIZES["large-v3-turbo-q5_0"] == "574 MB"
    monkeypatch.setattr(vk, "_resolve_model", lambda model_name, log=print: ("large-v3-turbo-q5_0", tmp_path / "m.bin"))
    monkeypatch.setattr(vk, "_run_cli", lambda *a, **k: {"transcription": [], "result": {"language": "zh"}})
    segs, info = vk.transcribe("silent.wav", "auto", "vulkan", "zh", 1.0, log=lambda *_: None)
    assert info["model"] == "large-v3-turbo-q5_0" and info["requested_model"] == "auto"

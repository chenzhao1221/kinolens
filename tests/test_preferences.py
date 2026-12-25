"""Preference changes and upgrade simulations use only an isolated user profile."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kinolens.bridge import policy
from kinolens.bridge.policy import Config, GIB, Failure
from kinolens.bridge.preferences import configure


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(policy, "CONFIG", path)
    return path


def test_legacy_preferences_and_reinstall(config, tmp_path):
    cache = tmp_path / "旧缓存"
    cache.mkdir()
    (cache / "untouched").write_bytes(b"original")
    old = dict(workspace=str(cache), downloads=str(tmp_path), extension="a" * 32, ffprobe="probe.exe",
               ttl=604800, capacity=5 * GIB, limit=123456, chunk=524288)
    config.write_text(json.dumps(old), encoding="utf-8-sig")
    before = config.read_bytes()
    assert not configure("show")["setup_complete"] and config.read_bytes() == before
    assert Config.load().allow_media_export is False
    assert configure("offer")["ask_user"] and not configure("offer")["ask_user"]
    configure("setup", understanding="local", media_ttl=90, cloud_video_policy="never", allow_media_export=True)
    result = configure("install", downloads=tmp_path / "下载", extension="b" * 32, ffprobe="new.exe")
    cfg = Config.load()
    assert cfg.workspace == cache and cfg.downloads == tmp_path / "下载" and cfg.ffprobe == "new.exe"
    assert cfg.limit == old["limit"] and cfg.chunk == old["chunk"] and cfg.capacity == old["capacity"]
    assert cfg.media_ttl == 90 and cfg.ttl == 604800 and cfg.extension == "b" * 32
    assert cfg.understanding == "local" and cfg.cloud_video_policy == "never" and cfg.allow_media_export
    assert result["setup_complete"] and not configure("offer")["ask_user"]
    assert not configure("set", understanding="auto")["restart_browser_mcp"]
    assert configure("set", workspace=tmp_path / "new")["restart_browser_mcp"]
    assert not (tmp_path / "new").exists()
    assert (cache / "untouched").read_bytes() == b"original"
    result = configure("reset")
    assert result["restart_browser_mcp"] and result["setup_complete"]
    assert Config.load() == Config(tmp_path / "下载", tmp_path / "cache", "b" * 32, ffprobe="new.exe",
                                   limit=old["limit"], chunk=old["chunk"], setup_complete=True, setup_prompted=True)


@pytest.mark.parametrize("changes", [
    dict(allow_media_export="false"), dict(allow_media_export=1), dict(cloud_video_policy="yes"),
    dict(understanding="cloud"), dict(media_ttl=True), dict(ttl=0), dict(capacity=-1),
    dict(workspace="../other"), dict(workspace=r"\\server\share"), dict(downloads="bad"),
])
def test_invalid_update_is_atomic(config, changes):
    configure("setup")
    before = config.read_bytes()
    with pytest.raises(Failure):
        configure("set", **changes)
    assert config.read_bytes() == before


def test_invalid_install_preserves_original(config, tmp_path):
    config.write_text("{")
    with pytest.raises(ValueError):
        configure("install", downloads=tmp_path, extension="a" * 32, ffprobe="probe.exe")
    assert config.read_text() == "{"


@pytest.mark.parametrize("custom", [False, True], ids=["all-defaults", "one-sentence"])
def test_agent_setup_across_processes(tmp_path, custom):
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONUTF8="1")
    path = tmp_path / ".kinolens-bridge" / "config.json"

    def run(*args):
        out = subprocess.check_output([sys.executable, "-m", "kinolens", "config", *args], env=env)
        return json.loads(out)

    assert Path(run("show")["config"]) == path and not path.exists()
    prompt = run("offer")
    assert prompt["ask_user"] and not prompt["setup_complete"]
    assert not run("offer")["ask_user"]
    assert Path(prompt["workspace"]) == path.parent / "cache"
    assert prompt["understanding"] == "auto" and prompt["cloud_video_policy"] == "ask_first"
    assert prompt["allow_media_export"] is False and prompt["capacity"] == 20 * GIB
    assert prompt["ttl"] == 2592000 and prompt["media_ttl"] == 1800
    # Simulate the skill translating one user answer into one argument list.
    answer = ["--understanding", "native", "--workspace", str(tmp_path / "我的 工作区"),
              "--ttl", "864000", "--capacity-gib", "8", "--cloud-video-policy", "never"] if custom else []
    saved = run("setup", *answer)
    assert saved["setup_complete"] and saved["media_ttl"] == 1800 and not saved["allow_media_export"]
    assert saved["understanding"] == ("native" if custom else "auto")
    subprocess.run([sys.executable, "-m", "kinolens", "--install-skill"], env=env, check=True)
    assert (tmp_path / ".claude/skills/kinolens/SKILL.md").is_file()
    assert saved["cloud_video_policy"] == ("never" if custom else "ask_first")
    assert saved["ttl"] == (864000 if custom else 2592000) and saved["capacity"] == (8 if custom else 20) * GIB
    assert saved["workspace"] == (str(tmp_path / "我的 工作区") if custom else prompt["workspace"])
    installed = run("install", "--downloads", str(tmp_path), "--extension", "a" * 32, "--ffprobe", "probe.exe")
    assert installed["workspace"] == saved["workspace"] and not run("offer")["ask_user"]
    assert run("show")["understanding"] == saved["understanding"]
    assert run("set", "--cloud-video-policy", "ask_each")["restart_browser_mcp"] is False
    assert run("set", "--allow-media-export", "true")["restart_browser_mcp"]
    assert run("show")["allow_media_export"] is True
    assert not run("reset")["allow_media_export"]


# --------------------------------------------------------------------------- phase 07
CORE_QUESTIONS = ["understanding", "workspace", "media_ttl", "ttl", "capacity",
                  "allow_media_export", "cloud_video_policy"]


def _isolate_vulkan(monkeypatch, tmp_path, home=None):
    for key in ("KINOLENS_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME",
                "KINOLENS_VULKAN_BIN", "YUYING_VK_BIN",
                "KINOLENS_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS",
                "KINOLENS_VULKAN_ICD"):
        monkeypatch.delenv(key, raising=False)
    if home is not None:
        monkeypatch.setenv("KINOLENS_VULKAN_HOME", str(home))


def test_offer_returns_structured_questions_with_options_defaults_and_custom_inputs(config, tmp_path, monkeypatch):
    _isolate_vulkan(monkeypatch, tmp_path, tmp_path / "missing-vk")
    result = configure("offer")
    assert result["ask_user"] is True and result["questions"]
    assert result["offer_schema"] == 1
    defaults = result["defaults"]
    assert defaults["understanding"] == "auto"
    assert defaults["media_ttl"] == 1800 and defaults["ttl"] == 2592000
    assert defaults["capacity"] == 20 * GIB and defaults["capacity_gib"] == 20
    assert defaults["allow_media_export"] is False and defaults["cloud_video_policy"] == "ask_first"
    assert defaults["vulkan_models_dir"] == "" and defaults["vulkan_bin_dir"] == ""
    by_id = {q["id"]: q for q in result["questions"]}
    assert set(CORE_QUESTIONS).issubset(by_id)
    # Missing resources are the only reason to ask for the two optional directories.
    assert {"vulkan_models_dir", "vulkan_bin_dir"}.issubset(by_id)
    detection = result["resource_detection"]
    assert detection["auto_detected"] is False and detection["needs_bin_dir"] and detection["needs_models_dir"]
    for qid, q in by_id.items():
        assert q["prompt"] and q["description"], qid
        assert q["options"], qid
        assert any(o["default"] is True for o in q["options"]), qid
        for opt in q["options"]:
            assert set(opt) == {"value", "label", "description", "default", "selected"}
            assert opt["label"] and opt["description"], qid
        assert q["cli_flag"].startswith("--"), qid
        if q["type"] in ("path", "integer"):
            assert q["allow_custom"] and q["custom_input"] and q["custom_input"]["type"], qid
    assert by_id["understanding"]["type"] == "single_choice"
    assert [o["value"] for o in by_id["understanding"]["options"]] == ["auto", "local", "native"]
    assert by_id["allow_media_export"]["sensitive"] is True
    assert by_id["allow_media_export"]["default"] is False
    assert [o["value"] for o in by_id["allow_media_export"]["options"]] == [False, True]
    assert len(by_id["cloud_video_policy"]["options"]) == 4
    assert by_id["workspace"]["custom_input"]["supports_spaces"] and by_id["workspace"]["custom_input"]["supports_non_ascii"]
    assert by_id["capacity"]["unit"] == "GiB" and by_id["capacity"]["default"] == 20


def test_offer_skips_resource_questions_when_resources_auto_detected(config, tmp_path, monkeypatch):
    vk_home = tmp_path / "现有 Vulkan 资源"
    (vk_home / "bin").mkdir(parents=True)
    (vk_home / "bin" / "whisper-cli.exe").write_bytes(b"cli")
    models_dir = vk_home / "models"
    models_dir.mkdir()
    model = models_dir / "ggml-large-v3-turbo-q5_0.bin"
    model.write_bytes(b"x" * 4096)
    _isolate_vulkan(monkeypatch, tmp_path, vk_home)
    result = configure("offer")
    assert result["ask_user"] is True
    ids = [q["id"] for q in result["questions"]]
    assert ids == CORE_QUESTIONS
    detection = result["resource_detection"]
    assert detection["auto_detected"] is True
    assert Path(detection["whisper_cli"]) == vk_home / "bin" / "whisper-cli.exe"
    assert Path(detection["discovered_models_dir"]) == models_dir
    assert detection["auto_model"] == "ggml-large-v3-turbo-q5_0.bin"
    assert result["display"]["vulkan_resources"]["auto_detected"] is True
    assert result["display"]["vulkan_resources"]["models_dir"] == str(models_dir)


def test_configure_vulkan_dirs_chinese_spaces_and_reopen(config, tmp_path, monkeypatch):
    _isolate_vulkan(monkeypatch, tmp_path, tmp_path / "missing-vk")
    isolated_home = tmp_path / "隔离 用户"
    monkeypatch.setenv("USERPROFILE", str(isolated_home))
    monkeypatch.setenv("HOME", str(isolated_home))
    custom_models = tmp_path / "我的 模型 目录"
    custom_bin = tmp_path / "工具 目录 中文"
    custom_models.mkdir()
    custom_bin.mkdir()
    existing_model = custom_models / "ggml-large-v3-turbo.bin"
    existing_model.write_bytes(b"original-model-bytes" * 1000)
    existing_cli = custom_bin / "whisper-cli.exe"
    existing_cli.write_bytes(b"original-cli-bytes")
    result = configure("set", vulkan_models_dir=str(custom_models), vulkan_bin_dir=str(custom_bin))
    assert result["restart_browser_mcp"] is False
    assert set(["vulkan_models_dir", "vulkan_bin_dir"]).issubset(result["changed"])
    cfg = Config.parse(json.loads(config.read_text(encoding="utf-8")), require_bridge=False)
    assert Path(cfg.vulkan_models_dir) == custom_models
    assert Path(cfg.vulkan_bin_dir) == custom_bin
    assert configure("show")["vulkan_models_dir"] == str(custom_models)
    # Existing user resources stay untouched; config can change without reinstall.
    assert existing_model.read_bytes() == b"original-model-bytes" * 1000
    assert existing_cli.read_bytes() == b"original-cli-bytes"
    # Detection picks up configured dirs directly and skips the resource questions.
    _isolate_vulkan(monkeypatch, tmp_path, None)
    offer = configure("offer")
    assert offer["ask_user"] is True
    assert [q["id"] for q in offer["questions"]] == CORE_QUESTIONS
    detection = offer["resource_detection"]
    assert detection["auto_detected"] is True
    assert Path(detection["whisper_cli"]) == existing_cli
    assert Path(detection["discovered_models_dir"]) == custom_models
    # Offer once is not repeated; explicit reopen after cancel/interrupt works.
    assert configure("offer")["ask_user"] is False
    reopened = configure("offer", reopen=True)
    assert reopened["ask_user"] is True and reopened["questions"]
    assert reopened["setup_complete"] is False
    assert configure("offer")["ask_user"] is False
    confirm = configure("setup", understanding="local")
    assert confirm["setup_complete"] is True and confirm["ask_user"] is False
    assert configure("offer")["ask_user"] is False
    # Reset restores defaults including the optional Vulkan directories.
    reset = configure("reset")
    assert reset["vulkan_models_dir"] == "" and reset["vulkan_bin_dir"] == ""
    assert existing_model.read_bytes() == b"original-model-bytes" * 1000
    assert existing_cli.read_bytes() == b"original-cli-bytes"


@pytest.mark.parametrize("changes", [
    dict(vulkan_models_dir="relative/models"),
    dict(vulkan_bin_dir=r"\\server\share\bin"),
    dict(vulkan_models_dir="bad|name"),
    dict(vulkan_bin_dir=1),
    dict(vulkan_models_dir="../escape"),
])
def test_invalid_vulkan_dirs_are_atomic(config, changes):
    configure("setup")
    before = config.read_bytes()
    with pytest.raises(Failure):
        configure("set", **changes)
    assert config.read_bytes() == before


def test_offer_cli_reopen_across_process(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONUTF8="1")
    for key in ("KINOLENS_VULKAN_HOME", "YUYING_VK_HOME", "WHISPER_VK_HOME",
                "KINOLENS_VULKAN_BIN", "YUYING_VK_BIN",
                "KINOLENS_VULKAN_MODELS", "YUYING_VK_MODELS", "WHISPER_VK_MODELS",
                "KINOLENS_VULKAN_ICD"):
        env.pop(key, None)

    def run(*args):
        out = subprocess.check_output([sys.executable, "-m", "kinolens", "config", *args], env=env)
        return json.loads(out)

    first = run("offer")
    assert first["ask_user"] and first["questions"]
    assert "vulkan_models_dir" in {q["id"] for q in first["questions"]}
    assert not run("offer")["ask_user"]
    again = run("offer", "--reopen")
    assert again["ask_user"] and again["questions"]
    saved = run("setup", "--vulkan-models-dir", str(tmp_path / "模型 A"))
    assert saved["setup_complete"] and Path(saved["vulkan_models_dir"]) == tmp_path / "模型 A"

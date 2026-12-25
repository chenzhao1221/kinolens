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

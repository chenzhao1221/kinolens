"""T3/T4: lean vs full profiles, cache distinction, on-demand frames, managed-local entry."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kinolens import cli, download, ffm, managed, query, report, store
from kinolens import mcp_server as S

REPO = Path(__file__).resolve().parents[1]


def run_cli(args, env, timeout=600):
    return subprocess.run([sys.executable, "-m", "kinolens.cli", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=timeout)


def _last_json(p: subprocess.CompletedProcess):
    line = p.stdout.splitlines()[-1]
    assert line.startswith("{") or line.startswith("["), p.stdout[-500:]
    return json.loads(line)


# --------------------------------------------------------------------------- CLI profiles
def test_lean_is_default_and_writes_only_manifest(tmp_path, cli_env, TEST_MP4):
    out = tmp_path / "lean"
    p = run_cli([TEST_MP4.as_posix(), "--no-asr", "--out", str(out), "--json"], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    assert sorted(x.name for x in out.iterdir()) == ["manifest.json"]
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["options"]["profile"] == "lean"
    assert m["segments"] == [] and m["frames"] == [] and m["grids"] == []
    assert m["text_source"]["kind"] == "none" and m["text_source"]["desc"] == "无"
    assert m["has_audio"] is True
    for k in ("report", "transcript_srt", "transcript_txt"):
        assert k not in m
    assert m["title"] == "test" and m["duration"] == 24.0 and m["width"] == 1280
    assert "精简模式跳过场景扫描与抽帧（可按需取帧）" in p.stdout
    assert "场景切换" not in p.stdout and "抽帧 " not in p.stdout
    line = _last_json(p)
    assert line["title"] == "test" and line["text_source"] == {"kind": "none", "desc": "无"}
    assert "has_audio" not in line and "options" not in line and "report" not in line


def test_lean_does_not_call_scene_scan_extract_or_grids(tmp_path, TEST_MP4, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("lean mode must not run scene scan / batch extraction / grids")

    monkeypatch.setattr(cli.fr, "scene_times", boom)
    monkeypatch.setattr(cli.fr, "extract", boom)
    monkeypatch.setattr(cli.fr, "make_grids", boom)
    out = tmp_path / "lean"
    assert cli.main([str(TEST_MP4), "--no-asr", "--out", str(out)]) == 0
    assert sorted(x.name for x in out.iterdir()) == ["manifest.json"]
    assert "精简模式跳过场景扫描与抽帧（可按需取帧）" in capsys.readouterr().out


def test_full_profile_keeps_legacy_outputs(tmp_path, cli_env, TEST_MP4):
    out = tmp_path / "full"
    p = run_cli([TEST_MP4.as_posix(), "--no-asr", "--profile", "full", "--out", str(out), "--json"], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    names = {x.name for x in out.iterdir()}
    assert {"manifest.json", "report.md", "transcript.srt", "transcript.txt", "grid_01.jpg"} <= names
    assert (out / "frames").is_dir() and any((out / "frames").glob("*.jpg"))
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["options"]["profile"] == "full"
    assert m["report"].endswith("report.md") and m["transcript_srt"].endswith("transcript.srt")
    assert m["frames"] and m["grids"]
    assert "场景切换" in p.stdout
    line = _last_json(p)
    assert line["report"].endswith("report.md") and "has_audio" not in line and "options" not in line


def test_lean_explicit_extraction_skips_scene_and_grids(tmp_path, cli_env, TEST_MP4):
    out = tmp_path / "lean_frames"
    p = run_cli([TEST_MP4.as_posix(), "--no-asr", "--interval", "6", "--frames", "4",
                 "--out", str(out), "--json"], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "精简模式跳过场景扫描，抽 4 帧" in p.stdout and "场景切换" not in p.stdout
    assert not list(out.glob("grid_*.jpg"))
    assert not (out / "report.md").exists() and not (out / "transcript.txt").exists()
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["options"]["profile"] == "lean" and m["grids"] == []
    assert m["frames"] and all(Path(f["file"]).is_file() for f in m["frames"])


def test_full_no_frames_still_skips_frames(tmp_path, cli_env, TEST_MP4):
    out = tmp_path / "full_noframes"
    p = run_cli([TEST_MP4.as_posix(), "--no-asr", "--profile", "full", "--no-frames", "--out", str(out)], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["frames"] == [] and m["grids"] == [] and not (out / "frames").exists()
    assert (out / "report.md").is_file() and m["options"]["no_frames"] is True


# --------------------------------------------------------------------------- report/query
def test_report_lean_writes_only_manifest_atomically(tmp_path, monkeypatch):
    calls = []
    real_replace = report.os.replace

    def spy(src, dst):
        calls.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(report.os, "replace", spy)
    segs = [{"start": 1.0, "end": 2.0, "text": "你好"}]
    ts = {"kind": "asr", "model": "large-v3-turbo", "device": "vulkan", "engine": "whisper.cpp",
          "language": "zh", "language_probability": 1.0, "count": 1}
    m = report.write_all(str(tmp_path), {"title": "t", "source": "t.mp4", "duration": 3.0,
                                         "width": 640, "height": 360, "has_audio": True},
                         segs, [], [], ts, options={"model": "large-v3-turbo"}, profile="lean")
    assert sorted(x.name for x in tmp_path.iterdir()) == ["manifest.json"]
    assert calls and Path(calls[0][1]).name == "manifest.json"
    assert Path(calls[0][0]).parent == Path(calls[0][1]).parent
    assert m["segments"] == segs and m["text_source"]["kind"] == "asr" and m["has_audio"] is True
    assert m["frames"] == [] and m["grids"] == [] and m["options"]["profile"] == "lean"
    assert m["text_source"]["desc"].startswith("本地语音识别 whisper.cpp large-v3-turbo（vulkan）")
    loaded = report.load_manifest(str(tmp_path))
    assert loaded["segments"] == segs and loaded["frames"] == [] and loaded["grids"] == []
    assert loaded["text_source"]["kind"] == "asr"


def test_engine_name_and_engine_aware_descriptions():
    d = report.describe_text_source
    vk = {"kind": "asr", "model": "large-v3-turbo", "device": "vulkan", "language": "zh",
          "language_probability": 1.0, "count": 5}
    assert d(vk, "zh") == "本地语音识别 whisper.cpp large-v3-turbo（vulkan），检测语言 zh（100%），5 段"
    assert d(vk, "en") == "local speech recognition, whisper.cpp large-v3-turbo on vulkan, detected zh (100%), 5 segments"
    assert d({**vk, "engine": "faster-whisper"}, "en").startswith("local speech recognition, faster-whisper ")
    assert query.text_description({"segments": [{}] * 5, "text_source": vk, "options": {}}) == (
        "local speech recognition (whisper.cpp large-v3-turbo on vulkan), detected zh 100%, 5 segments")


def test_query_reads_lean_and_missing_export_manifests(tmp_path):
    ts = {"kind": "subtitle", "file": "a.srt", "count": 1, "desc": "字幕文件 a.srt（1 条）"}
    m = report.write_all(str(tmp_path), {"title": "leanclip", "source": "x.mp4", "duration": 10.0,
                                         "width": 640, "height": 360}, [{"start": 1.0, "end": 2.0, "text": "hi"}],
                         [], [], ts, options={}, profile="lean")
    loaded = report.load_manifest(str(tmp_path))
    out = query.overview(loaded, 5000, video_id="abcd1234", cached=True)
    lines = out.splitlines()
    assert "Files: manifest.json, no keyframes" in lines
    assert "report.md" not in out and "transcript.txt" not in out and "transcript.srt" not in out
    assert "Transcript (paragraphs, [mm:ss]):" in lines and "[00:01] hi" in lines
    assert query.transcript_text(loaded, 0, 5, "paragraphs")[0] == "[00:01] hi"
    assert query.search(loaded, "hi")[0]["snippet"] == "hi"
    # an index with all export fields missing still reads
    bare = {k: m[k] for k in ("title", "source", "duration", "width", "height", "text_source",
                              "segments", "frames", "grids", "options", "out_dir")}
    assert "Files: manifest.json, no keyframes" in query.overview(bare, 5000, video_id="x").splitlines()


def test_silent_audio_track_cli_succeeds_with_empty_text(tmp_path, TEST_MP4, monkeypatch, capsys):
    """An empty recognition result is a successful run with empty transcript, not an index error."""
    from kinolens import asr

    def fake_transcribe(wav, model_name, device, language, duration, log=print):
        log("  模型 small，设备 vulkan (f16)；推理走 Fake Vulkan")
        log("  检测语言 zh（置信度 100%）")
        return [], {"language": "zh", "language_probability": 1.0, "model": "small", "device": "vulkan",
                    "compute_type": "f16", "requested_model": model_name, "engine": "whisper.cpp"}

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    out = tmp_path / "silent"
    rc = cli.main([str(TEST_MP4), "--profile", "lean", "--force-asr", "--device", "vulkan",
                   "--model", "small", "--out", str(out), "--json"])
    assert rc == 0
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["segments"] == [] and m["text_source"]["kind"] == "asr" and m["text_source"]["count"] == 0
    assert m["text_source"]["engine"] == "whisper.cpp"
    assert "没有可用字幕，做本地语音识别" in capsys.readouterr().out


def test_refresh_never_deletes_user_source_inside_entry(tmp_path, monkeypatch, NOAUDIO_MP4):
    """Even inside an auto-named output entry, the user's local source is read-only."""
    root = tmp_path / "root"
    monkeypatch.setenv("KINOLENS_OUT_DIR", str(root))
    entry = store.entry_dir(str(NOAUDIO_MP4), root)
    entry.mkdir(parents=True)
    src = entry / "user_source.mp4"
    shutil.copy2(NOAUDIO_MP4, src)
    (entry / "manifest.json").write_text(json.dumps({
        "title": "clip", "source": str(src), "duration": 24.0, "width": 1280, "height": 720,
        "text_source": {"kind": "none"}, "grids": [], "frames": [], "segments": [], "chapters": [],
        "options": {"profile": "lean"}, "out_dir": str(entry)}), encoding="utf-8")
    assert S._is_entry_dir(entry)
    S._clear_entry(entry)
    assert src.is_file() and src.stat().st_size == NOAUDIO_MP4.stat().st_size
    assert not (entry / "manifest.json").exists()


def test_no_audio_lean_manifest_reports_reason(tmp_path, cli_env, NOAUDIO_MP4):
    out = tmp_path / "noaudio"
    p = run_cli([NOAUDIO_MP4.as_posix(), "--out", str(out), "--json"], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "没有音轨，跳过语音识别" in p.stdout and "可按需取帧" in p.stdout
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["has_audio"] is False and m["text_source"]["kind"] == "none"
    loaded = report.load_manifest(str(out))
    assert query.no_text_reason(loaded) == "the video has no audio track"
    out_txt = query.overview(loaded, 5000, video_id="abcd1234", cached=True)
    assert "No transcript: the video has no audio track. Frames can be extracted on demand with get_frame_at." in out_txt


# --------------------------------------------------------------------------- store cache rules
def test_covers_distinguishes_lean_and_full_results():
    lean = {"frames": [], "width": 1280, "text_source": {"kind": "asr"}, "options": {"profile": "lean"}}
    assert store.profile_of(lean) == "lean" and store.is_lean(lean)
    assert S._covers(lean, "lean") and S._covers(lean, "transcript")
    assert not S._covers(lean, "full") and not S._covers(lean, "frames")
    full = {"frames": [{"index": 1}], "width": 1280, "text_source": {"kind": "asr"}, "options": {"profile": "full"}}
    assert all(S._covers(full, m) for m in ("lean", "full", "transcript", "frames"))
    legacy = {"frames": [{"index": 1}], "width": 1280, "text_source": {"kind": "none"}}
    assert store.profile_of(legacy) == "full" and S._covers(legacy, "full")


# --------------------------------------------------------------------------- MCP lean/full
@pytest.mark.anyio
async def test_mcp_lean_default_on_demand_frame_and_upgrade_to_full(NOAUDIO_MP4, out_root):
    from mcp import Client
    async with Client(S.mcp, raise_exceptions=True) as c:
        r = await c.call_tool("watch_video", {"video": str(NOAUDIO_MP4), "wait_seconds": 120})
        txt = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt.startswith("DONE video_id="), txt
        assert "Files: manifest.json, no keyframes" in txt
        assert "No transcript: the video has no audio track. Frames can be extracted on demand with get_frame_at." in txt
        entries = [d for d in out_root.iterdir() if d.is_dir()]
        assert len(entries) == 1
        entry = entries[0]
        assert sorted(x.name for x in entry.iterdir()) == ["manifest.json"]
        m = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        assert m["options"]["profile"] == "lean" and m["frames"] == [] and m["segments"] == []

        r = await c.call_tool("get_transcript", {"video": str(NOAUDIO_MP4)})
        t = "\n".join(x.text for x in r.content if x.type == "text")
        assert t == "No transcript: the video has no audio track. Frames can be extracted on demand with get_frame_at."
        r = await c.call_tool("search_transcript", {"video": str(NOAUDIO_MP4), "query": "x"})
        assert "No transcript: the video has no audio track." in "\n".join(x.text for x in r.content if x.type == "text")
        r = await c.call_tool("get_frames", {"video": str(NOAUDIO_MP4)})
        assert "has no keyframes" in "\n".join(x.text for x in r.content if x.type == "text")
        assert "get_frame_at" in "\n".join(x.text for x in r.content if x.type == "text")

        # on-demand exact frame still works from the original local source
        r = await c.call_tool("get_frame_at", {"video": str(NOAUDIO_MP4), "time": "00:05"})
        cap = [x.text for x in r.content if x.type == "text"][0]
        imgs = [x for x in r.content if x.type == "image"]
        assert "extracted exactly" in cap and len(imgs) == 1
        assert (entry / "frames" / "extra" / "at_00m05s.jpg").is_file()

        # upgrade the same source from lean to full: must NOT be a cache hit
        r = await c.call_tool("watch_video", {"video": str(NOAUDIO_MP4), "mode": "full", "wait_seconds": 120})
        txt2 = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt2.startswith("DONE video_id=") and "(cached: no" in txt2.splitlines()[0], txt2
        m2 = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        assert m2["options"]["profile"] == "full" and m2["frames"] and m2["grids"]
        assert (entry / "report.md").is_file() and (entry / "grid_01.jpg").is_file()
        assert "contact sheet" in txt2 and "get_frames(video=" in txt2
        assert NOAUDIO_MP4.is_file()          # user source untouched

        # full result covers a later lean request
        r = await c.call_tool("watch_video", {"video": str(NOAUDIO_MP4), "mode": "lean"})
        txt3 = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt3.startswith("DONE video_id=") and "(cached: yes)" in txt3.splitlines()[0]


@pytest.mark.anyio
async def test_mcp_lean_entry_not_reused_for_frames_mode(NOAUDIO_MP4, out_root):
    from mcp import Client
    async with Client(S.mcp, raise_exceptions=True) as c:
        r = await c.call_tool("watch_video", {"video": str(NOAUDIO_MP4), "wait_seconds": 120})
        assert r.content and "DONE video_id=" in r.content[0].text
        r = await c.call_tool("watch_video", {"video": str(NOAUDIO_MP4), "mode": "frames", "wait_seconds": 120})
        txt = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt.startswith("DONE video_id=") and "(cached: no" in txt.splitlines()[0], txt
        assert "contact sheet" in txt and "keyframes in frames" in txt
        m = json.loads((next(d for d in out_root.iterdir() if d.is_dir()) / "manifest.json").read_text(encoding="utf-8"))
        assert m["options"]["profile"] == "full" and m["options"]["no_asr"] is True and m["frames"]


# --------------------------------------------------------------------------- subtitle priority
def test_subtitle_priority_does_not_start_model(tmp_path, cli_env, TEST_MP4):
    clip = tmp_path / "clip_with_subs.mp4"
    shutil.copy2(TEST_MP4, clip)
    (tmp_path / "clip_with_subs.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\n第一句字幕\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\n第二句字幕\n", encoding="utf-8")
    out = tmp_path / "out"
    p = run_cli([str(clip), "--profile", "lean", "--device", "vulkan", "--model", "large-v3-turbo",
                 "--out", str(out), "--json"], cli_env)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "用字幕 clip_with_subs.srt，2 条" in p.stdout
    assert "  模型 " not in p.stdout and "语音识别" not in p.stdout
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["text_source"]["kind"] == "subtitle" and m["text_source"]["count"] == 2
    assert [s["text"] for s in m["segments"]] == ["第一句字幕", "第二句字幕"]
    assert m["frames"] == [] and m["grids"] == []


# --------------------------------------------------------------------------- T3 managed-local entry
def test_managed_validation_rules(tmp_path):
    managed_dir = tmp_path / "managed"
    managed_dir.mkdir()
    inside = managed_dir / "clip.mp4"
    inside.write_bytes(b"x")
    outside = tmp_path / "other.mp4"
    outside.write_bytes(b"x")
    assert Path(managed.validate_managed_local(str(inside), managed_dir)) == inside.resolve()
    assert managed.validate_managed_local(str(inside)) == str(inside.resolve())
    with pytest.raises(ValueError, match="不在受管目录内"):
        managed.validate_managed_local(str(outside), managed_dir)
    with pytest.raises(ValueError, match="不接受链接"):
        managed.validate_managed_local("https://example.com/v", managed_dir)
    with pytest.raises(FileNotFoundError):
        managed.validate_managed_local(str(managed_dir / "missing.mp4"), managed_dir)


def test_cli_local_only_rejects_urls_and_ignores_cookies(tmp_path, monkeypatch, capsys, TEST_MP4):
    managed_dir = tmp_path / "managed"
    managed_dir.mkdir()
    video = managed_dir / "clip.mp4"
    shutil.copy2(TEST_MP4, video)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    called = []

    def boom(*a, **k):
        called.append(a)
        raise AssertionError("managed-local entry must never call the downloader")

    monkeypatch.setattr(cli, "download", boom)
    monkeypatch.setattr(cli, "list_entries", boom)
    monkeypatch.setenv("KINOLENS_MANAGED_DIR", str(managed_dir))
    monkeypatch.setenv("KINOLENS_COOKIES_FROM_BROWSER", "chrome")

    # URL is refused even with --all / cookies flag, without touching the downloader
    rc = cli.main(["--local-only", "--all", "--cookies-from-browser", "chrome", "https://example.com/v"])
    assert rc == 2 and called == []
    assert "仅接收受管本地文件，不接受链接" in capsys.readouterr().err

    # a file outside the managed root is refused too
    rc = cli.main(["--local-only", str(outside)])
    assert rc == 2 and called == []
    assert "不在受管目录内" in capsys.readouterr().err

    # local file inside the managed root is accepted; cookies are ignored (not passed anywhere)
    import types
    a = types.SimpleNamespace(model="large-v3-turbo", device="cpu", lang=None, interval=None, frames=None,
                              scene=0.3, no_dedupe=False, no_frames=True, no_asr=True, force_asr=False,
                              keep=False, ui_lang="zh", profile="lean", cookies_from_browser="chrome",
                              local_only=True)
    m = cli.process(str(video), str(tmp_path / "out"), str(tmp_path), a)
    assert called == [] and m["options"]["profile"] == "lean"


def test_download_backend_missing_only_affects_url_operations(tmp_path, monkeypatch, TEST_MP4, capsys):
    monkeypatch.setitem(sys.modules, "yt_dlp", None)
    with pytest.raises(RuntimeError, match="pip install yt-dlp"):
        download.download("https://example.com/v", str(tmp_path / "dl"))
    with pytest.raises(RuntimeError, match="pip install yt-dlp"):
        download.list_entries("https://example.com/v")
    # local processing still works without the download backend
    rc = cli.main([str(TEST_MP4), "--no-asr", "--out", str(tmp_path / "out")])
    assert rc == 0 and (tmp_path / "out" / "manifest.json").is_file()


def test_imports_do_not_require_optional_dependencies(cli_env):
    code = ("import sys; sys.modules['yt_dlp'] = None; sys.modules['faster_whisper'] = None; "
            "import kinolens.cli, kinolens.mcp_server, kinolens.asr, kinolens.download, kinolens.vulkan.backend; "
            "print('ok')")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=cli_env, timeout=120)
    assert p.returncode == 0, p.stderr[-1000:]
    assert p.stdout.strip() == "ok"


@pytest.mark.anyio
async def test_mcp_local_only_mode(tmp_path, monkeypatch, NOAUDIO_MP4, out_root):
    from mcp import Client
    managed_dir = tmp_path / "managed"
    managed_dir.mkdir()
    inside = managed_dir / "clip.mp4"
    shutil.copy2(NOAUDIO_MP4, inside)
    outside = tmp_path / "outside.mp4"
    shutil.copy2(NOAUDIO_MP4, outside)
    monkeypatch.setenv("KINOLENS_LOCAL_ONLY", "1")
    monkeypatch.setenv("KINOLENS_MANAGED_DIR", str(managed_dir))
    monkeypatch.setenv("KINOLENS_COOKIES_FROM_BROWSER", "chrome")

    cmd = S.build_command("C:/x.mp4", Path("C:/out/e"), mode="lean", cookies_from_browser="edge")
    assert "--local-only" in cmd and "--profile" in cmd and cmd[cmd.index("--profile") + 1] == "lean"
    assert "--cookies-from-browser" not in cmd

    async with Client(S.mcp, raise_exceptions=True) as c:
        r = await c.call_tool("watch_video", {"video": "https://example.com/video"})
        txt = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt.startswith("ERROR:") and "managed-local mode" in txt
        r = await c.call_tool("watch_video", {"video": str(outside)})
        txt = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt.startswith("ERROR:") and "不在受管目录内" in txt
        r = await c.call_tool("watch_video", {"video": str(inside), "wait_seconds": 120})
        txt = "\n".join(x.text for x in r.content if x.type == "text")
        assert txt.startswith("DONE video_id="), txt
        m = json.loads((next(d for d in out_root.iterdir() if d.is_dir()) / "manifest.json").read_text(encoding="utf-8"))
        assert m["options"]["profile"] == "lean"
        assert "cookies_from_browser" not in m["options"]


# --------------------------------------------------------------------------- T2 timeline cross-check
def test_real_clip_frame_cross_check_support(TEST_MP4, tmp_path):
    """The same timestamps as the standard JSON must be extractable from a real video."""
    from kinolens import frames as fr
    zh_clip = REPO / "test-media" / "test_zh_small.mp4"
    for video in (TEST_MP4, zh_clip):
        for t in (12.34, 15.67):
            out = tmp_path / f"at_{video.stem}_{t}.jpg"
            assert fr.extract_one(str(video), t, str(out), width=320)
            assert out.is_file() and out.stat().st_size > 0

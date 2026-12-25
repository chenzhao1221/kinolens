# Changelog

All notable changes to KinoLens（影镜） (package and CLI: kinolens). Versions follow [Semantic Versioning](https://semver.org/); the
format follows [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

Changes since 0.2.1 that are on the local `main` branch and not released yet: Phase 07
(onboarding and configuration), Phase 08 (performance and minimal media acquisition),
Phase 09 (DeepSeek Harness plugin) and Phase 10 (shared local Broker), including the
review hardening fixes for Phases 08 and 10.

### Added

- **Phase 07, Vulkan quantized model.** `large-v3-turbo-q5_0` (`ggml-large-v3-turbo-q5_0.bin`,
  about 574 MB) is available as a Vulkan-only model. With no local GGML model, Vulkan `auto`
  now downloads this quantized model instead of `small`; when models already exist it reuses
  the full `large-v3-turbo` first, then the quantized one, then other models in the previous
  compatibility order. Downloads resume with HTTP Range and are checked against the official
  Hugging Face size and SHA-256 before use. CPU and CUDA model selection is unchanged.
- **Phase 07, custom Vulkan resource folders.** `kinolens config set --vulkan-bin-dir "<folder>"
  --vulkan-models-dir "<folder>"` points KinoLens at an existing `whisper-cli.exe` and GGML
  models without copying large files. Paths may contain Chinese characters and spaces.
  Explicit environment variables (including the old aliases) win over the user configuration,
  which wins over the default `~/.kinolens-vulkan`.
- **Phase 07, structured first-run preferences.** `kinolens config offer` keeps its flat fields
  and adds `offer_schema`, `questions` (options, descriptions, defaults, custom input type,
  `cli_flag`), `defaults`, `display` and `resource_detection`. The Vulkan folder questions
  appear only when no existing resources were found. `kinolens config offer --reopen` re-enters
  setup after it was cancelled or interrupted.
- **Phase 08, platform subtitles first.** A Bilibili subtitle adapter
  (`extension/adapters/subtitles.mjs`) reads the manual or platform AI subtitles of the exact
  BV, CID and part, and checks their timing and content. When subtitles are found, local speech
  recognition is skipped; otherwise the job falls back to the previous audio/video path.
  `extension/manifest.json` adds only `https://api.bilibili.com/*` and
  `https://aisubtitle.hdslb.com/*` for this.
- **Phase 08, on-demand media.** Browser-mode `watch_video` accepts optional `media_mode`
  (`full`, `text_only`, `audio_only`, `video_only`) and `quality`. `text_only` uses platform
  subtitles or downloads only the audio track. A later `watch_video(url, refresh_media=true)`
  fetches the video (video track only for Bilibili) and reuses the existing transcript without
  running speech recognition again. `get_job_status` reports `media_state`,
  `transcript_available`, `video_available` and `text_source_kind`; `get_frames` returns
  `VIDEO_NOT_FETCHED` when the video was never fetched, distinct from `MEDIA_EXPIRED`.
- **Phase 08, Bilibili quality selection.** `quality` chooses among the tracks of the current
  player: `standard` (default, prefers 360P–480P), `ocr` (prefers 720P–1080P), `high`
  (highest available), or an explicit `360p` / `480p` / `720p` / `1080p` / `4k`.
- **Phase 09, DeepSeek Harness plugin.** The `kinolens-dsh` bundle (`package.json`, `dsh/`)
  registers the KinoLens skill, with a DSH addendum and startup diagnostics, and starts the
  local KinoLens MCP server (plus `kinolens-browser` when the browser bridge is configured)
  through the DSH MCP manager. It finds the runtime through `KINOLENS_MCP_BIN`,
  `KINOLENS_PYTHON`, PATH or the Windows installer environment. Verified on Windows with
  DSH 0.2.2-rc.3 and the web profile. See [docs/09-dsh-integration.md](docs/09-dsh-integration.md).
- **Phase 10, shared local Broker.** Several MCP clients of the same Windows user (WorkBuddy,
  Codex, Claude Code, DSH, …) can run browser-mode MCP at the same time and share one local
  Broker, which is started on demand in the background without a console window and exits after
  being idle (default 300 s, `KINOLENS_BROKER_IDLE_SECONDS`). Clients talk to it over a
  current-user Named Pipe (`.client`); no TCP port is opened. Edge and Chrome stay separate.
  See [docs/10-shared-bridge.md](docs/10-shared-bridge.md).
- `get_job_status` reports `queue_position` and `queued_count`.
- New error codes `BRIDGE_PERMISSION`, `BRIDGE_PIPE_ERROR`, `VIDEO_NOT_FETCHED`,
  `BRIDGE_LEGACY_CONFLICT`, `BROKER_PROTOCOL_MISMATCH` and `BROKER_CONFIG_MISMATCH`.

### Changed

- **Phase 07, bridge self-check.** `Bridge.ps1 Check` / `--browser --check` no longer reports
  every occupied pipe as `BRIDGE_BUSY`. When another MCP instance holds the pipe, a read-only
  status channel confirms whether its browser connection completed the handshake; if it did,
  the check passes and names the existing instance. Otherwise it reports `BRIDGE_BUSY`,
  `BRIDGE_PERMISSION` or `BRIDGE_PIPE_ERROR`. Existing processes are never killed.
- **Phase 08, HLS download.** Segments are fetched with bounded concurrency (4 by default,
  `concurrency = 1` keeps the serial path) and delivered in their original order, keeping
  `CHUNK`/`ACK` backpressure, `EXT-X-MAP` and buffer limits. On HTTP 429/503 the download
  drops to serial with a limited number of retries.
- **Phase 08, sniffing.** `webRequest` observations and completed tab loads wake a waiting
  sniff immediately (25 ms coalescing) instead of waiting for the fixed 350 ms poll.
- **Phase 10, shared jobs.** Clients requesting the same compatible video share one job with
  separate subscriptions. `cancel_job` only removes the caller's subscription; the job is
  cancelled when no subscriber remains. Each client session can only use `job_id`s it obtained
  through its own `watch_video`; others return `JOB_EXPIRED`.
- **Phase 10, frame transfer.** Frames stay on disk: the Broker returns a cache key and a
  short read lease, and the MCP client reads the local JPEG itself, so IPC messages stay far
  below the 900 KB limit.
- `Bridge.ps1` can find Python outside the project `.venv`.
- Documentation: `README.md`, `llms-install.md`, `docs/browser-bridge.md`,
  `docs/development.md` and `SKILL.md` describe the new configuration, media modes and shared
  Broker; `docs/privacy.md` lists the extension permissions and the local named-pipe Broker.

### Fixed

- Review hardening of Phase 08: the CID is checked on every candidate and backup URL and is
  never filled in from the request; unobserved lower-quality tracks are used only with verified
  part, structured track data and at least one observed track; an empty filtered track list
  returns `AMBIGUOUS_MEDIA`.
- Review hardening of subtitles: Chinese manual subtitles rank before Chinese AI, then other
  manual and other AI tracks; the next ranked track is tried when one fails, is corrupt or is
  empty; non-string subtitle content and segments starting at or beyond the video duration are
  rejected; subtitle bounds were tightened.
- Review hardening of HLS: backpressure also applies to prefetched segments that are not at the
  head of the queue, partial bytes are rolled back before a retry, readers are cancelled on
  quota overflow, and retries are prioritised so the head of the queue unblocks first.
- Events that arrive while the extension is running a script or guard now wake sniffing
  (monotonic event counter).
- `refresh_media` keeps the pinned transcript of the existing result instead of replacing it.
- Review hardening of Phase 10: watching and subscribing, and unsubscribing with conditional
  cancellation, run atomically under a consistent lock order; pipe reads and writes respect
  deadlines; lease timing was corrected; a verified non-empty transcript is reused from an
  in-memory snapshot, so the old media file can still be evicted under quota pressure.
- The Broker is started hidden, without flashing a console window.
- Cache matching for `media_mode` and `quality`: a `text_only` or lower-quality cached result
  no longer satisfies a `full` or higher-quality request, while a higher-quality cache still
  satisfies lower requests. Upgrades reuse the verified transcript. Expired media does not
  satisfy an explicit `full`, `quality` or `refresh_media=true` request.

### Security

- Diagnostics sent by the extension go through a strict allowlist and contain only
  non-sensitive structured metadata (no URL paths, page titles or raw errors).
- The subtitle adapter never reads or exports cookies or `Authorization` headers, and signed
  media URLs are not passed to the local Python process.
- Broker pipes use the current-user DACL, `PIPE_REJECT_REMOTE_CLIENTS` and
  `FILE_FLAG_FIRST_PIPE_INSTANCE`; a per-pipe mutex serialises cold starts. The handshake checks
  the protocol version and a configuration fingerprint. An older exclusive MCP instance holding
  the main pipe is reported as `BRIDGE_LEGACY_CONFLICT` and is not killed. `export_media`
  stays off by default and re-checks the session and current configuration.

## 0.2.1 — 2026-09-13

### Fixed

- YouTube auto-captions came out duplicated (`welcome to this talk the series where we
  explain the series where we explain …`) and the first cue of a file could be dropped:
  the parser split cues on blank lines, but YouTube puts a whitespace-only line *inside*
  a cue and repeats the previous line in every cue. Cues are now split on the timestamp
  lines, and only the newly spoken words (the ones carrying inline `<00:00:04.480><c>`
  timings) are kept. This affects every YouTube video without manual subtitles; all other
  srt/vtt sources go through the same parser, where a cue that only repeats the previous line
  is now folded into it. Videos already processed with 0.2.0 stay cached as they are — call
  `watch_video(..., refresh=true)`, or delete the video's folder under `~/kinolens_out`, to
  re-parse an affected video.
- A cue is now terminated by a blank line, so a WebVTT cue identifier, a `NOTE` block or an
  SRT index line can no longer leak into the previous cue's text, and a cue whose text is a
  bare number (`2024`, a `3 / 2 / 1` countdown) is no longer dropped.

### Added

- CI job that really transcribes on Linux and macOS (`tiny` model on CPU, CLI and MCP paths),
  so the pipeline is no longer only proven on the maintainer's Windows box; the two short test
  clips it uses are now part of the checkout.
- `Dockerfile` (CPU-only, ffmpeg from the distro) so registries that start the server and introspect it
  — Glama, Docker's MCP catalog — can run it, plus a CI job that builds the image and does an
  `initialize` + `tools/list` round trip over `docker run -i`.

## 0.2.0 — 2026-09-12

First release with an MCP server. Install with `uvx kinolens mcp --setup` or `pip install kinolens`.

### Added

- **MCP server** (`kinolens mcp`, `kinolens-mcp`, `python -m kinolens mcp`; stdio) with six tools:
  `watch_video`, `get_transcript`, `search_transcript`, `get_frames`, `get_frame_at`, `list_videos`.
  Results are cached per video under `~/kinolens_out` (`KINOLENS_OUT_DIR`); `watch_video` long-polls
  up to `wait_seconds` and answers `RUNNING` so hosts with short tool timeouts (Claude Desktop,
  Cursor) can simply call again; progress notifications every 1.5 s; one pipeline at a time with
  queueing; `.job` markers de-duplicate work across server processes; hard job timeout
  (`KINOLENS_JOB_TIMEOUT`, 7200 s) with process-tree kill.
- `kinolens mcp --setup` (version, ffmpeg path, GPU probe, Whisper model pre-download, 2-second
  smoke test, ready-to-paste client config), `--check`, `--version`.
- `--ui-lang {zh,en}`: language of report.md headings and labels (the server writes `en`).
- `--model auto`: large-v3-turbo on an NVIDIA GPU, small on CPU; if the GPU trial fails the
  request falls back to small on CPU.
- `manifest.json` schema 2: additive keys `schema`, `kinolens_version`, `created_at`, `ui_lang`,
  `options`, `out_dir`; `report.load_manifest()` rebases paths of moved folders and reads 0.1.x
  folders.
- New modules `mcp_server.py`, `store.py`, `query.py`, `models.py`, `__main__.py`.
- Listing artefacts: `server.json` (official MCP Registry, published by CI on release),
  `.mcp.json` + `.claude-plugin/plugin.json` (Claude Code project config / plugin),
  `llms-install.md` (Cline), `glama.json`, `docs/privacy.md`, `SECURITY.md`, icons in `docs/`.
- CI on Linux, Windows and macOS × Python 3.10 / 3.13 (`.github/workflows/ci.yml`).
- English-first `SKILL.md` that prefers the MCP tools when they are available and recommends an
  absolute `--out` (and `--ui-lang en` for English users) for the CLI flow.
- English README with per-client configuration, tool reference and a condensed Chinese section.

### Changed

- Requires Python 3.10+ (was 3.9). `mcp` is now a core dependency; `[cuda]` stays the only runtime extra.
- ffmpeg calls get timeouts (1200 s scene/audio, 60 s per frame), `stdin=DEVNULL` and no console
  window on Windows; yt-dlp gets a 30 s socket timeout and its warnings go through the log.
- `audio.wav` and the `_download/` folder are removed even when a run fails (unless `--keep`).
- When scene detection exceeds its 20-minute limit the run does not fail: keyframes are spaced evenly
  instead, the log says `场景检测超时，按固定间隔抽帧` and `manifest.json` records it in `notes`
  (shown as `Note:` in the MCP `DONE` reply).
- English PyPI summary, keywords and classifiers; `Development Status :: 4 - Beta`.
- `install.cmd` (Windows one-click) now also writes `kinolens-mcp.cmd`, runs `kinolens mcp --setup`
  and prints the Claude Desktop JSON with the absolute executable path (written with forward
  slashes, which JSON and Windows both accept — cmd.exe cannot reliably double backslashes).
- `kinolens mcp --setup` run through `uvx` prints the absolute path of `uvx` as the `command`,
  so hosts that start without the user's PATH (Claude Desktop) do not hit `spawn uvx ENOENT`.

### Compatibility

- CLI flags, defaults (`--model large-v3-turbo`, `./kinolens_out/<name>`, Chinese log lines and
  report.md) and the `--json` output line are unchanged from 0.1.x.
- Planned for 0.3: the CLI's default report language switches to English (`--ui-lang zh` keeps
  Chinese); `forget_video` / prune tools; `--all` (playlists) over MCP.

### Release checklist (maintainers)

1. `pytest -q -m "not asr and not net"` green locally and in CI; `pytest -m asr` once on a machine with the model cached.
2. Stdout purity: `python -m kinolens.mcp_server < NUL > wire.txt 2> err.txt` for a few seconds — every non-empty line of `wire.txt` must parse as JSON, `err.txt` has no `Traceback`.
3. `npx @modelcontextprotocol/inspector -e PYTHONUTF8=1 <venv>/Scripts/kinolens-mcp.exe` (or `uvx kinolens mcp` after release; the Inspector swallows a bare `-m`, so do not pass `<python> -m kinolens.mcp_server`): tools/list, `watch_video` on `test-media/test_zh.mp4`, images render.
4. `tests/test_version_sync.py` passes (server.json = pyproject = `__version__` = plugin.json); README line 1 carries the `mcp-name` marker.
5. TestPyPI upload, then `uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ kinolens mcp --check` and `--setup` cold.
6. GitHub Release → PyPI (trusted publishing) → MCP Registry (OIDC job). Registry versions are immutable: a bad 0.2.0 becomes 0.2.1.

## 0.1.3 — 2026-09-09

- Several inputs in one run (`kinolens a.mp4 b.mp4 <url>`), one folder each under `--out` plus an
  `index.md`; exit code 1 when any input failed.
- `--all`: process every entry of a Bilibili multi-part video / collection / playlist
  (`download.list_entries`).

## 0.1.2 — 2026-09-09

- Keyframes that are almost identical to the previous one (< 2 % of thumbnail pixels changed) are
  dropped; `--no-dedupe` keeps them.

## 0.1.1 — 2026-09-09

- Default keyframe density more than doubled (duration-based intervals: 2 s under 1 min … 20 s for
  very long videos); new `--interval` to set the seconds between keyframes directly.

## 0.1.0 — 2026-09-08

- First release: a local file or a URL (yt-dlp, ≤720p) becomes a timestamped transcript (platform
  subtitles first, local faster-whisper otherwise, GPU with CPU fallback), scene-change keyframes
  with burned-in `#number mm:ss` labels, 3x3 contact sheets and a `report.md` index; Claude Code
  skill (`--install-skill`); Windows `install.cmd`; README with a demo contact sheet.

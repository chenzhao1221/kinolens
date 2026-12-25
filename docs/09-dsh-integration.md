# Phase 09 — KinoLens (影镜) DeepSeek Harness (DSH) Integration & Distribution

> Worktree: `H:\Work\kinolens-dsh` · Branch: `feat/dsh-integration` · Baseline: `427ae65` · Package: `kinolens-dsh` (`v0.2.1`)

## 1. Architecture & Packaging Principles

- **Zero core duplication**: Reuses existing Python package, `kinolens-mcp` (local/standard and `--browser`), `kinolens-bridge`, `kinolens config`, and canonical `src/kinolens/skill/SKILL.md`. No ASR, sniffing, media download, or cache core code was modified.
- **No heavy or private assets bundled**: Root `package.json` `files` strictly includes only `dsh/`, `src/kinolens/skill/SKILL.md`, `README.md`, `LICENSE`, and `NOTICE`. Whisper models, FFmpeg binaries, browser extension runtime caches, user configs, and credentials are never packaged.
- **Root bundle manifest** (`package.json`): Declares `"name": "kinolens-dsh"`, `"version": "0.2.1"` (in sync with `pyproject.toml`), `"type": "module"`, `"main": "./dsh/index.js"`, `"dsh": { "bundle": { "patch": "./dsh/cordis.patch.yml" } }`, and `"engines": { "node": ">=20", "dsh": ">=0.1.5 || >=0.2.0-0" }`.
- **Cordis patch** (`dsh/cordis.patch.yml`):
  - `kinolens-mcp` (`@deepseek-ai/dsh-mcp-client`, `serverName: kinolens`, `transport: stdio`, `command: !!js process.execPath`, `failOnStartupError: false`) — launches `dsh/launcher.mjs --mode local`.
  - `kinolens-browser-mcp` (`@deepseek-ai/dsh-mcp-client`, `serverName: kinolens-browser`, `transport: stdio`, `command: !!js process.execPath`, `failOnStartupError: false`) — launches `dsh/launcher.mjs --mode browser`.
  - `kinolens-skill` (`kinolens-dsh`) — calls `apply(ctx)` in `dsh/index.js` to register the canonical `kinolens` Skill + DSH addendum via `ctx.skills.registerProvider()`.
- **Capability discovery & soft degradation**:
  - `dsh/launcher.mjs` resolves existing installations in order: `KINOLENS_MCP_BIN` -> `KINOLENS_PYTHON` -> `kinolens-mcp` on `PATH` -> well-known venv/user script directories -> `python`/`python3` on `PATH` with `import kinolens`. Never reinstalls an already-working user environment.
  - When the Windows Edge/Chrome browser bridge is missing (`~/.kinolens-bridge` not configured or non-Windows OS), `kinolens-browser-mcp` reports the exact missing steps (`kinolens-bridge Prepare` -> load extension -> `Install` -> `Check`) and exits cleanly while `kinolens` local video analysis stays fully operational.

## 2. Five-Stage Installation Separation

1. **DSH Plugin Install**: `dsh plugin --profile web add github:chenzhao1221/kinolens` (or `kinolens-dsh` after npm publish).
2. **Core Program Install**: Reuse existing `kinolens-mcp` / `python -m kinolens` if detected (or set `KINOLENS_MCP_BIN` / `KINOLENS_PYTHON`); otherwise install once via `install.cmd` (Windows) or `pip install git+https://github.com/chenzhao1221/kinolens.git`.
3. **Browser Extension Install (Optional, Windows Edge/Chrome)**: `kinolens-bridge Prepare` -> user loads unpacked extension -> `kinolens-bridge Install` -> `kinolens-bridge Check`.
4. **Initial Model Prep**: `kinolens mcp --setup` (reuses existing cached Whisper/GGML models under `HF_HOME` / `KINOLENS_VULKAN_MODELS`).
5. **User Authorization & Preferences**: `kinolens config offer` -> `kinolens config setup`. Preserves existing cache TTLs, cloud video policy, and media export preferences; never auto-enables `allow_media_export` or auto-sends full videos to cloud without explicit user consent.

## 3. Distribution Materials

### Short Descriptions
- **中文**：KinoLens（影镜）DSH 插件：在 DeepSeek Harness 中通过本地 MCP 与 Agent Skill 离线分析本地视频、音频及授权视频页面，输出带时间戳转写、关键帧与缩略图网格，无需 API Key。
- **English**: KinoLens plugin for DeepSeek Harness (DSH): analyze local videos, audio, and authorized video pages offline with timestamped transcripts, keyframes, and contact sheets via stdio MCP and Agent Skill.

### Install / Update / Uninstall Commands
- **Install (GitHub)**: `dsh plugin --profile web add github:chenzhao1221/kinolens`
- **Install (npm, after publish)**: `dsh plugin --profile web add kinolens-dsh`
- **Update**: `dsh plugin --profile web update kinolens-dsh`
- **Uninstall**: `dsh plugin --profile web remove kinolens-dsh`
- *(Substitute `--profile desktop` or `--profile headless` as needed.)*

### Minimal Runnable Example
```text
Prompt: "Analyze C:\Videos\demo.mp4 with KinoLens and summarize key moments with timestamps."
Tool flow: watch_video(video="C:\Videos\demo.mp4", mode="lean") -> get_transcript(...) -> get_frame_at(...)
```

### Supported Hosts & Profiles
- **DeepSeek Harness (DSH)**: `web`, `desktop`, `headless` (`engines.dsh: ">=0.1.5 || >=0.2.0-0"`, Node `>=20`).
- **OS**: Windows (local + optional Edge/Chrome browser bridge), macOS & Linux (local + standard URL mode).

### Permissions & Privacy
- Local media processing by default; no KinoLens cloud video API.
- Returned transcripts and selected frames enter the active DSH model context.
- Source media cache default TTL: 30 minutes; analysis cache default TTL: 30 days.
- `allow_media_export` defaults to `false`; `cloud_video_policy` defaults to `ask_first`. Never auto-enabled by the DSH plugin.
- See `docs/privacy.md` for full details.

### License & Third-Party Dependencies
- **License**: MIT (`LICENSE`, `NOTICE`).
- **DSH plugin runtime dependencies**: None (Node.js `>=20` built-in modules only).
- **KinoLens Python core dependencies**: `faster-whisper`, `imageio-ffmpeg`, `Pillow`, `av`, `yt-dlp`, `mcp`, `pywin32` (Windows).

### Screenshots & Checklist
- Existing visual assets in repo: `docs/demo-desktop.gif`, `docs/demo-grid.jpg`, `docs/icon-512.png`, `docs/logo-400.png`.
- **Additional screenshot checklist before `dsh-plugin.org` submission**:
  - [ ] DSH Plugins page showing `kinolens-dsh` installed.
  - [ ] DSH chat turn showing `kinolens` MCP tool discovery and timestamped transcript + keyframe result.

### Suggested GitHub Topics (Do NOT apply until release)
`dsh-plugin`, `deepseek-harness`, `mcp`, `mcp-server`, `video-analysis`, `whisper`, `offline`, `bilibili`, `youtube`, `agent-skill`

### `dsh-plugin.org` Submission Checklist
- [x] Root `package.json` with bundle name, version synced with `pyproject.toml`, and `dsh.bundle.patch`
- [x] Exports `apply(ctx)` module (`dsh/index.js`)
- [x] `README.md` includes exact listing statement linking to `https://dsh-plugin.org/`
- [x] `README.md` includes copyable `dsh plugin --profile web add` command, category (`Tools & Capabilities` / `tools`), permissions, and MIT license
- [ ] Merge Phase 07, Phase 08, and `feat/dsh-integration` into `main` & push to public GitHub repo
- [ ] Add GitHub topic `dsh-plugin` (held until release)
- [ ] Optional: publish `kinolens-dsh` to npm for one-click in-app Plugin Hub listing
- [ ] Submit issue at `https://dsh-plugin.org/submit`

## 4. Verification Results

### A. Real DSH CLI Tests (Executed on `chenshow`, DSH `0.2.2-rc.3`, Node `24.21.0`, pnpm `11.28.5`)
- **Install**: `dsh.cmd plugin --profile dsh-p09-test add H:\Work\kinolens-dsh` -> **PASS** (exit 0; `kinolens-dsh` added to `dependencies` and `dsh.profile.bundles`).
- **Module resolution from profile**: `import('kinolens-dsh')` inside `~/.dsh/profiles/dsh-p09-test` -> **PASS** (exported `name = 'kinolens-dsh'`, `inject = ['skills']`, `apply` function).
- **Uninstall**: `dsh.cmd plugin --profile dsh-p09-test remove kinolens-dsh` -> **PASS** (exit 0; cleanly removed from `dependencies` and `dsh.profile.bundles`, zero residue).

### B. Automated / Simulated Tests
- `node --test dsh/test/dsh-plugin.test.mjs` -> **PASS (4/4)**:
  - Root `package.json` & `dsh/cordis.patch.yml` validation + version sync with `pyproject.toml` + exclusion of models/FFmpeg/credentials.
  - `apply(ctx)` registers canonical `src/kinolens/skill/SKILL.md` + DSH addendum.
  - `resolveRuntime` priority (`KINOLENS_MCP_BIN` override, missing explicit bin, missing core diagnostic).
  - Missing browser bridge diagnostic (non-Windows and unconfigured Windows) without breaking local mode.
- `pytest tests/test_version_sync.py`: skipped (pytest not installed in runtime venv; version sync with `pyproject.toml` verified directly inside `dsh/test/dsh-plugin.test.mjs`).

### C. Unverified Items
- Live LLM turn inside running DeepSeek Harness Desktop/Web UI invoking `kinolens` / `kinolens-browser` MCP tools (recommended human smoke test + screenshot capture after Phase 07 & 08 merge).
- Live `github:chenzhao1221/kinolens` remote install (pending merge & push).

## 5. Post-Phase-07 & Post-Phase-08 Merge Follow-Ups

- **After Phase 07 merges**:
  - Sync `dsh/skill-dsh-addendum.md` with Phase 07's structured `kinolens config offer` interactive card schema and new `vulkan_models_dir` / `vulkan_bin_dir` config options.
  - Verify `kinolens-dsh` launcher respects Phase 07's config-based Vulkan paths without requiring env var duplication.
- **After Phase 08 merges**:
  - Re-run full compatibility & regression tests (`node --test dsh/test/dsh-plugin.test.mjs`, `pytest`, and real DSH CLI install/remove + live DSH turn) to confirm compatibility with Phase 08's multi-quality selection, platform subtitle fast-path, split audio/video pipeline, and concurrent HLS.

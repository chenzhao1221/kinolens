# Security policy — KinoLens（影镜）

## Reporting a problem

Contact the maintainer of the copy you received privately. Remove personal
paths, page identifiers, credentials and signed URLs from diagnostic logs.

## Scope and threat model

KinoLens（影镜） (package and CLI: kinolens) runs entirely on your machine. Things worth knowing when you assess it:

- **Local subprocesses.** The MCP server never processes media itself; it spawns
  `python -m kinolens.cli` as a child, which in turn runs the bundled ffmpeg (imageio-ffmpeg) and
  yt-dlp. Untrusted media files and URLs are parsed by those tools; keep them updated
  (from the source folder, run `python -m pip install --upgrade . yt-dlp`).
- **Network.** Video sites and their media hosts, model downloads and optional
  Vulkan runtime downloads are described in [the privacy guide](docs/privacy.md).
- **Browser cookies.** `cookies_from_browser` / `--cookies-from-browser` reads your browser's
  cookie store through yt-dlp so sites like Bilibili serve HD or member-only videos. Cookies are
  used for that download only and are never written to the output folder.
- **File system.** Results are written under `~/kinolens_out` (or `KINOLENS_OUT_DIR`, or an
  `output_dir` you pass). `watch_video(refresh=true)` deletes and recreates that one entry folder;
  nothing else is ever deleted. Any absolute path readable by your user can be passed as `video`,
  so run the server with the same privileges you would give the MCP client itself.
- **Model weights.** Whisper models are fetched from the Hugging Face repositories
  `Systran/faster-whisper-*` and `mobiuslabsgmbh/faster-whisper-large-v3-turbo` into the standard
  HF cache (`HF_HOME`). They are loaded by CTranslate2 (no pickle execution).

See [docs/privacy.md](docs/privacy.md) for the privacy policy.

# KinoLens（影镜） privacy policy

This policy describes the local CLI, MCP server and optional Windows browser bridge.

## Summary

KinoLens（影镜） (package and CLI: kinolens) is a local tool. It does not collect, store or transmit any personal data to the author
or to any third party. There is no telemetry, no analytics, no crash reporting, no update check and
no account.

## What runs where

All processing (reading the media file, subtitle parsing, speech recognition with faster-whisper or whisper.cpp,
scene detection and keyframe extraction with ffmpeg, contact-sheet rendering) happens on your
computer. Results are plain files in a folder you control.

## Network connections

The following features can use the network:

1. **The video site you name.** When you pass a URL, yt-dlp fetches that video (at most 720p) and
   its subtitles from the site hosting it. The site may use redirects and content delivery networks. kinolens is meant
   for videos you are entitled to process; downloaded files are deleted after processing unless you
   opt in with `KINOLENS_KEEP_SOURCE=1` or `--keep`.
2. **Hugging Face (model download).** The first time speech recognition runs, a Whisper model is
   downloaded once from huggingface.co (or the mirror you set in `HF_ENDPOINT`) into the standard
   Hugging Face cache. After that, recognition is fully offline.

3. **Optional Vulkan setup.** The Windows binary installer downloads the runtime from the configured GitHub release (default `chenzhao1221/kinolens`). GGML models are cached separately from faster-whisper.
4. **Optional browser bridge.** The extension opens the selected page in your browser session and accesses supported media hosts. The bridge does not pass browser cookies to the MCP client. Installation checks local browser settings for the download folder unless you specify it manually.

   For Bilibili pages, the extension also reads the video's subtitle list from `https://api.bilibili.com` and the subtitle text (manual or platform AI subtitles) from `https://aisubtitle.hdslb.com`, so the transcript can use platform subtitles instead of local speech recognition. These requests are made by the extension in your browser session only when a Bilibili video is being processed, and the subtitle text stays on your computer. The extension declares exactly these host permissions in `extension/manifest.json`:

   - Pages: `https://www.douyin.com/*`, `https://v.douyin.com/*`, `https://*.douyin.com/*`, `https://www.bilibili.com/*`, `https://b23.tv/*`
   - Bilibili subtitles: `https://api.bilibili.com/*`, `https://aisubtitle.hdslb.com/*`
   - Media hosts: `https://*.douyinvod.com/*`, `https://*.bytecdn.cn/*`, `https://*.bilivideo.com/*`, `https://*.bilivideo.cn/*`, `https://*.zjcdn.com/*`, `https://*.douyincdn.com/*`
   - Public HLS test streams: `https://test-streams.mux.dev/*`, `https://hlsjs.video-dev.org/*`

   The other extension permissions (`nativeMessaging`, `downloads`, `storage`, `alarms`, `scripting`, `declarativeNetRequest`, `offscreen`, `tabs`, `webRequest`) are used to talk to the local native host, save and clean up downloaded media, open the task page in the background, and observe media requests for that page.

   The extension, the native host, the local shared Broker and the MCP clients exchange data only through Windows named pipes that are restricted to your Windows user account and reject remote clients. The Broker opens no TCP or HTTP port. None of these components sends telemetry or uploads your media, subtitles or results.

## Browser cookies

If you use `cookies_from_browser` (MCP) or `--cookies-from-browser` (CLI), yt-dlp reads the cookie
store of the browser you name so the video site can serve the quality your account is entitled to.
Cookies are used for that download only; they are not copied into the output folder and never sent
anywhere except to the video site itself.

## What is stored, and for how long

Full-mode MCP outputs (`report.md`, `transcript.txt`, `transcript.srt`, `manifest.json`, `grid_*.jpg`,
`frames/*.jpg`) are written under `~/kinolens_out` by default (`KINOLENS_OUT_DIR` or `output_dir`
to change). They stay there until you delete the folder; kinolens never deletes results on its own
except the single entry you ask to redo with `refresh=true`. `manifest.json` records the source
path or canonical URL, the title and uploader reported by the site, timestamps and the options used.

Lean mode writes a manifest with the transcript and timestamps. The Windows bridge keeps original media for 30 minutes and results for 30 days by default, subject to capacity and access. Configuration and diagnostic logs under `~/.kinolens-bridge` can include local paths, page identifiers and site details. Uninstalling the bridge leaves these files in place.

## Where the transcript and frames go

When you use kinolens through an MCP client (Claude Desktop, Claude Code, Cursor, Cline, Windsurf,
VS Code, …), the transcript text and the images you request with `get_frames` / `get_frame_at` are
returned to that client, which sends them to whatever model provider the client is configured to
use. That transfer is governed by your client's and your model provider's privacy terms, not by
kinolens. kinolens itself has no server side and no model provider.

## Children

kinolens is a developer tool and is not directed at children.

## Changes

Changes to this policy are recorded in the project's [CHANGELOG](../CHANGELOG.md) and in the git
history of this file.

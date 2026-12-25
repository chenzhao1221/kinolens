@echo off
chcp 65001 >nul
setlocal
echo === kinolens install (Windows, no uv needed) ===
echo.

set "ROOT=%~dp0"
set "PY="
for %%P in (python py) do (
  if not defined PY (
    %%P -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=%%P"
  )
)
if not defined PY (
  echo Python 3.10+ not found. Install from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  echo Run this installer again after installing Python.
  pause & exit /b 1
)

set "VENV=%LOCALAPPDATA%\kinolens\venv"
echo [1/4] Python venv: %VENV%
if not exist "%VENV%\Scripts\python.exe" %PY% -m venv "%VENV%" || (echo venv failed & pause & exit /b 1)

echo [2/4] pip install kinolens (faster-whisper, yt-dlp, ffmpeg, mcp) - a few hundred MB, please wait
"%VENV%\Scripts\python.exe" -m pip install -q --upgrade pip
if exist "%ROOT%pyproject.toml" (
  "%VENV%\Scripts\python.exe" -m pip install -q "%ROOT%."
) else (
  echo Extract the complete source archive before running install.cmd.
  pause & exit /b 1
)
if errorlevel 1 (echo install failed & pause & exit /b 1)
nvidia-smi >nul 2>&1 && (
  echo       NVIDIA GPU detected, installing CUDA runtime for fast transcription
  "%VENV%\Scripts\python.exe" -m pip install -q nvidia-cublas-cu12 nvidia-cudnn-cu12
)

echo [3/4] Claude Code skill -^> %USERPROFILE%\.claude\skills\kinolens
"%VENV%\Scripts\kinolens.exe" --install-skill

set "BIN=%LOCALAPPDATA%\kinolens\bin"
if not exist "%BIN%" mkdir "%BIN%"
> "%BIN%\kinolens.cmd" echo @"%VENV%\Scripts\kinolens.exe" %%*
> "%BIN%\kinolens-mcp.cmd" echo @"%VENV%\Scripts\kinolens-mcp.exe" %%*

> "%BIN%\kinolens-bridge.cmd" echo @"%VENV%\Scripts\kinolens-bridge.exe" %%*
echo [4/4] MCP setup: GPU probe, speech-model download, 2-second smoke test (needs network once)
"%VENV%\Scripts\kinolens.exe" mcp --setup
if errorlevel 1 (
  echo Model setup failed. Check the messages above, then retry:
  echo "%BIN%\kinolens.cmd" mcp --setup
  pause & exit /b 1
)

set "MCP_EXE=%VENV%\Scripts\kinolens-mcp.exe"
rem JSON needs escaped backslashes, but cmd.exe cannot reliably turn \ into \\ (the %%V:\=\\%% form yields a single
rem backslash on current builds). Forward slashes are valid JSON and accepted by Windows CreateProcess.
set "MCP_JSON=%MCP_EXE:\=/%"
echo.
echo Done.
echo   CLI:           "%BIN%\kinolens.cmd" ^<video file or URL^>
echo   Browser setup: "%BIN%\kinolens-bridge.cmd" Prepare
echo   MCP server:    "%MCP_EXE%"
echo   Claude Code:   claude mcp add --transport stdio --scope user kinolens --env PYTHONUTF8=1 -- "%MCP_EXE%"
echo   Claude Desktop: paste into %%APPDATA%%\Claude\claude_desktop_config.json, then fully quit and reopen Claude:
echo.
echo   {
echo     "mcpServers": {
echo       "kinolens": {
echo         "command": "%MCP_JSON%",
echo         "env": { "PYTHONUTF8": "1" }
echo       }
echo     }
echo   }
echo.
echo   Cursor / Windsurf / Cline: same block ^(Cline: add "type": "stdio" and "timeout": 1800^).
echo   Local processing works offline with a cached model.
echo.
pause

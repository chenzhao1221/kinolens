"""Safe, offline checks for Bridge.ps1 browser selection. Never runs Install/Uninstall against a real registry."""
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from kinolens.bridge import tools

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "Bridge.ps1"
EDGE_KEY = r"HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.kinolens.bridge"
CHROME_KEY = r"HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.kinolens.bridge"


def _powershell():
    for name in ("powershell", "pwsh"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def script_text():
    return SCRIPT.read_text(encoding="utf-8-sig")


def test_browser_parameter_defaults_to_edge_and_maps_both_registries():
    text = script_text()
    assert "[ValidateSet('Edge','Chrome')][string]$Browser = 'Edge'" in text
    assert EDGE_KEY in text
    assert CHROME_KEY in text
    assert "'edge://extensions'" in text
    assert "'chrome://extensions'" in text
    assert '$missing += "$Browser handshake"' in text
    assert '$env:KINOLENS_BRIDGE_BROWSER = $Browser' in text


def test_uninstall_is_scoped_to_selected_browser_and_preserves_other_registration():
    text = script_text()
    uninstall = text.split("if ($Action -eq 'Uninstall') {", 1)[1].split("\n}", 1)[0]
    assert "$registeredManifest -in @($manifest,$legacyManifest)" in uninstall
    assert "Remove-Item -LiteralPath $key" in uninstall
    # Shared manifest survives while the other browser still registers it.
    assert "(Get-BridgeRegistration $otherKey) -ne $registeredManifest" in uninstall
    assert EDGE_KEY not in uninstall and CHROME_KEY not in uninstall


@pytest.mark.skipif(not _powershell(), reason="requires Windows PowerShell or pwsh")
def test_powershell_ast_has_valid_browser_validate_set_and_default():
    ps = r"""
$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:BRIDGE_SCRIPT, [ref]$tokens, [ref]$errors)
Write-Output ("PARSE_ERRORS=" + $errors.Count)
if ($errors.Count) { exit 2 }
$param = $ast.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'Browser' } | Select-Object -First 1
$val = $param.Attributes | Where-Object { $_.TypeName.Name -match 'ValidateSet' } | Select-Object -First 1
Write-Output ("VALIDATESET=" + (($val.PositionalArguments | ForEach-Object { $_.Value }) -join ','))
Write-Output ("DEFAULT=" + $param.DefaultValue.Value)
"""
    env = dict(os.environ, BRIDGE_SCRIPT=str(SCRIPT))
    p = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env)
    assert p.returncode == 0, p.stdout + p.stderr
    fields = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
    assert fields == {"PARSE_ERRORS": "0", "VALIDATESET": "Edge,Chrome", "DEFAULT": "Edge"}


@pytest.mark.skipif(not _powershell(), reason="requires Windows PowerShell or pwsh")
def test_powershell_rejects_unknown_browser_before_doing_anything():
    # PowerShell 5.1 writes localized errors in the OS code page (e.g. cp936 on Chinese Windows),
    # so decode with the platform default instead of forcing UTF-8.
    p = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(SCRIPT), "Check", "-Browser", "Firefox"],
                       capture_output=True, text=True, errors="replace", timeout=30)
    assert p.returncode != 0
    out = p.stdout + p.stderr
    allowed = re.sub(r"\s+", "", out)
    assert "Edge" in allowed and "Chrome" in allowed


@pytest.mark.skipif(os.name != "nt", reason="Windows installer")
def test_both_installers_detect_defaults_without_registry(tmp_path):
    import base64
    import hashlib
    import json

    # Substitute only the two registry targets and their writes. Exercise the real
    # PowerShell discovery, staging, native manifests and Python config commands.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copytree(REPO / "extension", tmp_path / "extension")
    script = scripts / "Bridge.ps1"
    content = script_text().replace(EDGE_KEY, "unused-edge").replace(CHROME_KEY, "unused-chrome")
    assert "HKCU:\\Software\\Microsoft\\Edge" not in content and "HKCU:\\Software\\Google" not in content
    content = content.replace("New-Item -Path $key -Force | Out-Null", "").replace(
        "Set-Item -LiteralPath $key -Value $manifest", "Write-Host $manifest")
    script.write_text(content, encoding="utf-8-sig")
    env = dict(os.environ, USERPROFILE=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               VIRTUAL_ENV=sys.prefix, PYTHONUTF8="1")
    root = tmp_path / ".kinolens-bridge"
    key = json.loads((REPO / "extension/manifest.json").read_text(encoding="utf8"))["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    expected = "".join(chr(97 + int(c, 16)) for c in digest)
    for browser, product in (("Edge", "Microsoft/Edge"), ("Chrome", "Google/Chrome")):
        folder = tmp_path / product / "User Data"
        profile = folder / "Profile 2"
        profile.mkdir(parents=True)
        (folder / "Local State").write_text('{"profile":{"last_used":"Profile 2"}}')
        downloads = tmp_path / ("下载 " + browser)
        downloads.mkdir()
        (profile / "Preferences").write_text(json.dumps({"download":{"default_directory":str(downloads)}}))
        for action in ("Prepare", "Install"):
            subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(script), action, "-Browser", browser], check=True, env=env,
                           cwd=tmp_path, timeout=30)
    for path, browser, exe in ((root, "Edge", "kinolens-host.exe"),
                               (root / "chrome", "Chrome", "kinolens-host-chrome.exe")):
        config = json.loads((path / "config.json").read_text(encoding="utf8"))
        assert config["extension"] == expected
        assert Path(config["downloads"]) == tmp_path / ("下载 " + browser)
        assert Path(config["workspace"]) == path / "cache"
        host = json.loads((path / "com.kinolens.bridge.json").read_text(encoding="utf8"))
        assert Path(host["path"]).name == exe
        assert host["allowed_origins"] == [f"chrome-extension://{expected}/"]


ASR_PROMPT = "ASR backend (whisper-cli/GGML or faster-whisper)"


def _asr_check_code():
    text = script_text()
    match = re.search(r'&\s*\$Python\s+-c\s+"([^"]*faster_whisper[^"]*)"', text)
    assert match, "Bridge.ps1 ASR readiness check not found"
    return match.group(1)


@pytest.mark.parametrize(
    "vulkan_ready,faster_whisper_installed,expected_exit",
    [
        ("1", False, 0),
        ("0", True, 0),
        ("0", False, 1),
    ],
)
def test_asr_readiness_accepts_vulkan_or_faster_whisper(tmp_path, vulkan_ready, faster_whisper_installed, expected_exit):
    stub = tmp_path / "stub"
    pkg = stub / "kinolens" / "vulkan"
    pkg.mkdir(parents=True)
    (stub / "kinolens" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "backend.py").write_text(
        "import os\n"
        "def is_ready(model):\n"
        "    return os.environ.get('STUB_VULKAN_READY') == '1'\n",
        encoding="utf-8",
    )
    if faster_whisper_installed:
        (stub / "faster_whisper.py").write_text("", encoding="utf-8")
    env = dict(os.environ, KINOLENS_DEVICE="auto", PYTHONPATH=str(stub), STUB_VULKAN_READY=vulkan_ready)
    p = subprocess.run(
        # -S isolates from site-packages so only the stub faster_whisper (if any) is visible.
        [sys.executable, "-S", "-c", _asr_check_code()],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p.returncode == expected_exit, p.stdout + p.stderr


def test_asr_failure_prompt_is_clear():
    text = script_text()
    assert f"if ($LASTEXITCODE) {{ $missing += '{ASR_PROMPT}' }}" in text
    assert "whisper-cli / GGML model" not in text


def test_serve_check_prints_selected_browser_handshake(monkeypatch, capsys):
    class Online:
        @staticmethod
        def wait(timeout):
            return True

    class FakeLink:
        def __init__(self, extension):
            self.online = Online()

        def close(self):
            pass

    monkeypatch.setattr(tools, "Config", types.SimpleNamespace(load=lambda: types.SimpleNamespace(extension="a" * 32)))
    monkeypatch.setattr(tools, "Link", FakeLink)

    monkeypatch.delenv("KINOLENS_BRIDGE_BROWSER", raising=False)
    assert tools.serve(check=True) == 0
    assert "Edge PING/PONG OK" in capsys.readouterr().err

    monkeypatch.setenv("KINOLENS_BRIDGE_BROWSER", "Chrome")
    assert tools.serve(check=True) == 0
    assert "Chrome PING/PONG OK" in capsys.readouterr().err


def test_find_bridge_python_supports_non_venv_prefix_layout(tmp_path):
    """GitHub Actions windows-latest installs Python globally (<prefix>/python.exe + <prefix>/Scripts/kinolens-host.exe)."""
    prefix = tmp_path / "hosted-py"
    scripts = prefix / "Scripts"
    scripts.mkdir(parents=True)
    py_exe = prefix / "python.exe"
    host_exe = scripts / "kinolens-host.exe"
    py_exe.write_bytes(b"")
    host_exe.write_bytes(b"")

    # Extract Find-BridgePython from Bridge.ps1 and run it with VIRTUAL_ENV pointing to non-venv prefix
    src = script_text()
    start = src.index("function Find-BridgePython")
    end = src.index("function Get-BridgeExtensionId")
    fn_block = src[start:end]
    ps_cmd = f"$hostName = 'kinolens-host.exe'; {fn_block}; Find-BridgePython"
    env = dict(os.environ, VIRTUAL_ENV=str(prefix), LOCALAPPDATA=str(tmp_path))
    res = subprocess.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
        check=True, capture_output=True, text=True, env=env, cwd=tmp_path, timeout=20,
    )
    assert Path(res.stdout.strip()) == py_exe

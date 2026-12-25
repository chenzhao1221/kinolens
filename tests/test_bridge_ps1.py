"""Safe, offline checks for Bridge.ps1 browser selection. Never runs Install/Uninstall against a real registry."""
import os
import shutil
import subprocess
import types
from pathlib import Path

import pytest

from yueying.bridge import tools

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "Bridge.ps1"
EDGE_KEY = r"HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.yueying.bridge"
CHROME_KEY = r"HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.yueying.bridge"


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
    assert '$env:YUEYING_BRIDGE_BROWSER = $Browser' in text


def test_uninstall_is_scoped_to_selected_browser_and_preserves_other_registration():
    text = script_text()
    uninstall = text.split("if ($Action -eq 'Uninstall') {", 1)[1].split("\n}", 1)[0]
    assert "(Get-BridgeRegistration $key) -eq $manifest" in uninstall
    assert "Remove-Item -LiteralPath $key" in uninstall
    # Shared manifest survives while the other browser still registers it.
    assert "(Get-BridgeRegistration $otherKey) -ne $manifest" in uninstall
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
    p = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(SCRIPT), "Check", "-Browser", "Firefox"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert p.returncode != 0
    out = p.stdout + p.stderr
    assert "Edge" in out and "Chrome" in out


@pytest.mark.skipif(not _powershell(), reason="requires Windows PowerShell or pwsh")
def test_chrome_install_missing_arguments_fails_before_registry_write():
    p = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(SCRIPT), "Install", "-Browser", "Chrome"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert p.returncode != 0
    out = p.stdout + p.stderr
    assert "Supply -ExtensionId from Chrome" in out
    assert "from Edge" not in out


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

    monkeypatch.delenv("YUEYING_BRIDGE_BROWSER", raising=False)
    assert tools.serve(check=True) == 0
    assert "Edge PING/PONG OK" in capsys.readouterr().err

    monkeypatch.setenv("YUEYING_BRIDGE_BROWSER", "Chrome")
    assert tools.serve(check=True) == 0
    assert "Chrome PING/PONG OK" in capsys.readouterr().err

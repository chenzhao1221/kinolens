"""Run the bridge installer from a checkout or the data files in a wheel."""
import os
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path


def script_path():
    dist = distribution("kinolens")
    for f in dist.files or ():
        if f.as_posix().endswith("share/kinolens/scripts/Bridge.ps1"):
            return Path(dist.locate_file(f)).resolve()
    # Editable installations reference src/kinolens directly.
    return Path(__file__).resolve().parents[3] / "scripts" / "Bridge.ps1"


def main():
    if os.name != "nt":
        sys.exit("The Edge/Chrome bridge requires Windows. Use kinolens mcp for files and URLs.")
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("kinolens-bridge Prepare|Install|Check|Uninstall [-Browser Edge|Chrome] [-Downloads PATH]")
        return 0
    if "-browser" not in (a.lower() for a in args) and os.getenv("KINOLENS_BRIDGE_BROWSER"):
        args += ["-Browser", os.environ["KINOLENS_BRIDGE_BROWSER"]]
    script = script_path()
    if not script.is_file():
        sys.exit("Missing Bridge.ps1. Reinstall KinoLens from the complete source folder or wheel.")
    if "-python" not in (a.lower() for a in args):
        args += ["-Python", sys.executable]
    return subprocess.call(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                            "Bypass", "-File", str(script), *args])

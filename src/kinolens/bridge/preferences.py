"""Local, non-interactive preferences for the KinoLens skill and Bridge.ps1."""
import argparse
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from . import policy
from .policy import Config, Failure, GIB, require
from ..store import out_root

PREFERENCES = ("understanding", "workspace", "media_ttl", "ttl", "capacity",
               "allow_media_export", "cloud_video_policy")
RESTART = ("workspace", "media_ttl", "ttl", "capacity", "allow_media_export")


def _save(path, cfg):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(cfg)
    if cfg.downloads is None:
        for key in ("downloads", "extension", "ffprobe"):
            data.pop(key)
    if not cfg.ffprobe:
        data.pop("ffprobe", None)
    f = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(data, f, default=str, ensure_ascii=False, indent=2)
            f.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def configure(action, **changes):
    path = policy.config_path()
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    previous = Config.parse(data, require_bridge=False)
    allowed = {"downloads", "extension", "ffprobe", "workspace"} if action == "install" else PREFERENCES
    require(not changes or action in {"setup", "set", "install"}, "INVALID_ARGUMENT")
    require(all(k in allowed for k in changes), "INVALID_ARGUMENT")
    require(action in {"show", "offer", "setup", "set", "reset", "install"}, "INVALID_ARGUMENT")
    offer = action == "offer" and not (previous.setup_prompted or previous.setup_complete)
    if action == "set":
        require(changes, "INVALID_ARGUMENT")
    if action == "reset":
        for key in PREFERENCES:
            data.pop(key, None)
    if offer or action in {"setup", "reset"}:
        data["setup_prompted"] = True
    if action in {"setup", "reset"}:
        data["setup_complete"] = True
    data.update(changes)
    cfg = Config.parse(data, require_bridge=action == "install")
    if offer or action in {"setup", "set", "reset", "install"}:
        _save(path, cfg)
    changed = [k for k in PREFERENCES if getattr(previous, k) != getattr(cfg, k)]
    return dict(config=str(path), **{k: getattr(cfg, k) for k in PREFERENCES},
                setup_prompted=cfg.setup_prompted, setup_complete=cfg.setup_complete,
                ask_user=offer, changed=changed, downloads=cfg.downloads, local_output=out_root(),
                restart_browser_mcp=bool(cfg.downloads and (action == "install" or set(changed).intersection(RESTART))))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kinolens config", allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("show", help="validate and print current preferences")
    sub.add_parser("offer", help="after successful checks, offer setup once")
    sub.add_parser("reset", help="restore preferences, keeping the bridge registration")
    for name in ("setup", "set"):
        help_text = "confirm first-run choices" if name == "setup" else "update only the specified preferences"
        p = sub.add_parser(name, help=help_text, allow_abbrev=False)
        p.add_argument("--workspace")
        p.add_argument("--understanding", choices=policy.MODES)
        p.add_argument("--media-ttl", type=int)
        p.add_argument("--ttl", type=int)
        p.add_argument("--capacity-gib", type=int)
        p.add_argument("--cloud-video-policy", choices=policy.CLOUD)
        p.add_argument("--allow-media-export", choices=("true", "false"))
    install = sub.add_parser("install", help="used by Bridge.ps1", allow_abbrev=False)
    install.add_argument("--downloads", required=True)
    install.add_argument("--extension", required=True)
    install.add_argument("--ffprobe", help=argparse.SUPPRESS)
    install.add_argument("--workspace")
    args = {k: v for k, v in vars(parser.parse_args(argv)).items() if v is not None}
    if "capacity_gib" in args:
        args["capacity"] = args.pop("capacity_gib") * GIB
    if "allow_media_export" in args:
        args["allow_media_export"] = args["allow_media_export"] == "true"
    try:
        result = configure(**args)
    except (OSError, ValueError, TypeError, Failure):
        parser.error("Invalid configuration or local path. Check config.json and the supplied options.")
    print(json.dumps(result, default=str))
    return 0

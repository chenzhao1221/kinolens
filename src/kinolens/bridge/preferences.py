"""Local, non-interactive preferences for the KinoLens skill and Bridge.ps1.

``show``/``set``/``setup``/``reset``/``install`` keep the original flat JSON
result.  ``offer`` additionally returns a structured ``questions`` list
(prompts, options, defaults, option descriptions and custom input types) so an
agent can render native question cards or fall back to plain text without
guessing.  Display/question construction is pure and separate from writing.
"""
import argparse
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from . import policy
from .policy import Config, Failure, GIB, require
from ..store import out_root

PREFERENCES = (
    "understanding",
    "workspace",
    "media_ttl",
    "ttl",
    "capacity",
    "allow_media_export",
    "cloud_video_policy",
    "vulkan_models_dir",
    "vulkan_bin_dir",
)
RESTART = ("workspace", "media_ttl", "ttl", "capacity", "allow_media_export")


def _save(path, cfg):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(cfg)
    if cfg.downloads is None:
        for key in ("downloads", "extension", "ffprobe"):
            data.pop(key, None)
    if not cfg.ffprobe:
        data.pop("ffprobe", None)
    for key in ("vulkan_models_dir", "vulkan_bin_dir"):
        if not data.get(key):
            data.pop(key, None)
    f = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(data, f, default=str, ensure_ascii=False, indent=2)
            f.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- structured display
def _default_values() -> dict:
    return {
        "understanding": "auto",
        "workspace": str(policy.config_path().parent / "cache"),
        "media_ttl": 1800,
        "ttl": 2592000,
        "capacity": 20 * GIB,
        "capacity_gib": 20,
        "allow_media_export": False,
        "cloud_video_policy": "ask_first",
        "vulkan_models_dir": "",
        "vulkan_bin_dir": "",
    }


def _resource_detection() -> dict:
    """Lightweight read-only Vulkan resource discovery for the onboarding prompt."""
    result = {
        "auto_detected": False,
        "whisper_cli": None,
        "discovered_bin_dir": None,
        "discovered_models_dir": None,
        "models": [],
        "auto_model": None,
        "needs_bin_dir": True,
        "needs_models_dir": True,
    }
    try:
        from ..vulkan import download as vkdl
        from ..vulkan import paths as vkpaths

        cli = vkpaths.cli_path()
        cli_ok = vkpaths.cli_ready()
        selected = vkdl.find_any_auto()
        found = []
        for directory in vkpaths.models_dirs():
            try:
                found.extend(str(p) for p in sorted(directory.glob("ggml-*.bin"))
                             if p.is_file() and p.stat().st_size > 1024)
            except OSError:
                pass
        result.update({
            "whisper_cli": str(cli) if cli_ok else None,
            "discovered_bin_dir": str(cli.parent) if cli_ok else None,
            "discovered_models_dir": str(selected.parent) if selected is not None else None,
            "models": found,
            "auto_model": selected.name if selected is not None else None,
            "needs_bin_dir": not cli_ok,
            "needs_models_dir": selected is None,
            "auto_detected": bool(cli_ok and selected is not None),
        })
    except Exception as exc:  # read-only detection must never break config commands
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def _option(value, label, description, default=False, selected=False):
    return {
        "value": value,
        "label": label,
        "description": description,
        "default": bool(default),
        "selected": bool(selected),
    }


def _question(qid, prompt, description, qtype, default, current, options, cli_flag,
              allow_custom=False, custom_input=None, sensitive=False, unit=None):
    return {
        "id": qid,
        "prompt": prompt,
        "description": description,
        "type": qtype,
        "default": default,
        "current": current,
        "options": options,
        "allow_custom": allow_custom,
        "custom_input": custom_input,
        "cli_flag": cli_flag,
        "sensitive": sensitive,
        "unit": unit,
    }


def _questions(cfg: Config, detection: dict) -> list[dict]:
    """Build the structured onboarding questions (pure: reads cfg, writes nothing)."""
    defaults = _default_values()
    dir_custom = {
        "type": "directory_path",
        "kind": "directory",
        "absolute": True,
        "supports_non_ascii": True,
        "supports_spaces": True,
        "placeholder": "",
    }
    qs = [
        _question(
            "understanding",
            "选择视频理解方式",
            "按本机能力和隐私偏好选择默认理解策略；之后每项任务仍可临时指定。",
            "single_choice",
            defaults["understanding"],
            cfg.understanding,
            [
                _option("auto", "auto 智能选择", "按视频类型自动选择本地转写、按需抽帧或宿主原生视频能力",
                        default=True, selected=cfg.understanding == "auto"),
                _option("local", "local 本地优先", "本地转写加按需抽帧，不把完整视频发给云端",
                        selected=cfg.understanding == "local"),
                _option("native", "native 宿主原生", "优先使用宿主原生视频能力；无法确认支持时自动退回按需抽帧",
                        selected=cfg.understanding == "native"),
            ],
            "--understanding",
        ),
        _question(
            "workspace",
            "选择浏览器工作区目录",
            "浏览器桥接任务和缓存存放位置。修改不会搬运或删除旧目录，旧目录不再自动回收。",
            "path",
            defaults["workspace"],
            str(cfg.workspace),
            [
                _option(defaults["workspace"], "默认工作区", "当前用户配置目录下的 cache 文件夹",
                        default=True, selected=str(cfg.workspace) == defaults["workspace"]),
            ],
            "--workspace",
            allow_custom=True,
            custom_input={**dir_custom, "placeholder": "例如 D:\\视频工作区"},
        ),
        _question(
            "media_ttl",
            "浏览器原片保留时间",
            "原片自索引完成或最近一次成功取帧起保留的时间（秒，正整数）。到期后停止提供新帧，文字和缓存帧仍可读。",
            "integer",
            defaults["media_ttl"],
            cfg.media_ttl,
            [
                _option(1800, "30 分钟", "默认值，节省磁盘空间", default=True, selected=cfg.media_ttl == 1800),
                _option(3600, "1 小时", "较长视频补看画面更方便", selected=cfg.media_ttl == 3600),
                _option(86400, "1 天", "一天内可反复从原片精确取帧", selected=cfg.media_ttl == 86400),
            ],
            "--media-ttl",
            allow_custom=True,
            custom_input={"type": "integer", "min": 1, "unit": "seconds", "placeholder": "任意正整数秒，例如 7200"},
            unit="seconds",
        ),
        _question(
            "ttl",
            "分析结果保留时间",
            "转写、时间轴和缓存画面自最近一次访问起保留的时间（秒，正整数）。",
            "integer",
            defaults["ttl"],
            cfg.ttl,
            [
                _option(864000, "10 天", "较短保留期限", selected=cfg.ttl == 864000),
                _option(2592000, "30 天", "默认值", default=True, selected=cfg.ttl == 2592000),
                _option(7776000, "90 天", "长期保留分析结果", selected=cfg.ttl == 7776000),
            ],
            "--ttl",
            allow_custom=True,
            custom_input={"type": "integer", "min": 1, "unit": "seconds", "placeholder": "任意正整数秒，例如 864000"},
            unit="seconds",
        ),
        _question(
            "capacity",
            "工作区总容量上限",
            "浏览器工作区任务结果总容量（GiB，正整数）。超出时按最近使用时间回收旧任务。",
            "integer",
            defaults["capacity_gib"],
            cfg.capacity // GIB,
            [
                _option(10, "10 GiB", "小容量，自动回收更积极", selected=cfg.capacity // GIB == 10),
                _option(20, "20 GiB", "默认值", default=True, selected=cfg.capacity // GIB == 20),
                _option(50, "50 GiB", "保存更多分析结果", selected=cfg.capacity // GIB == 50),
            ],
            "--capacity-gib",
            allow_custom=True,
            custom_input={"type": "integer", "min": 1, "unit": "GiB", "placeholder": "任意正整数，例如 30"},
            unit="GiB",
        ),
        _question(
            "allow_media_export",
            "允许导出浏览器原片",
            "敏感权限，默认关闭。开启后才注册 export_media 工具（需重启浏览器 MCP）；即使开启，每次导出仍须你明确要求并确认，绝不自动导出。",
            "boolean",
            defaults["allow_media_export"],
            cfg.allow_media_export,
            [
                _option(False, "保持关闭", "默认值；不注册导出工具", default=True,
                        selected=cfg.allow_media_export is False),
                _option(True, "开启导出权限", "仅在明确授权时开启；每次导出仍需单独确认",
                        selected=cfg.allow_media_export is True),
            ],
            "--allow-media-export",
            sensitive=True,
        ),
        _question(
            "cloud_video_policy",
            "云端视频理解授权",
            "仅在完整视频可能离开本机时生效。发送完整视频可能消耗额度；KinoLens 自身没有云端视频接口。",
            "single_choice",
            defaults["cloud_video_policy"],
            cfg.cloud_video_policy,
            [
                _option("ask_first", "首次发送前询问", "默认值；首次发送完整视频前集中询问长期选择",
                        default=True, selected=cfg.cloud_video_policy == "ask_first"),
                _option("always", "始终允许", "仅在已明确获准的范围内使用；仍可限定范围",
                        selected=cfg.cloud_video_policy == "always"),
                _option("ask_each", "每次询问", "每次发送前取得本次许可",
                        selected=cfg.cloud_video_policy == "ask_each"),
                _option("never", "始终禁止", "禁止完整视频离开本机，只用本地方案",
                        selected=cfg.cloud_video_policy == "never"),
            ],
            "--cloud-video-policy",
        ),
    ]

    if detection.get("needs_bin_dir"):
        custom = {**dir_custom, "placeholder": "例如 D:\\工具\\whisper-vulkan\\bin"}
        qs.append(_question(
            "vulkan_bin_dir",
            "已有 Vulkan whisper-cli 目录（可选）",
            "未自动发现 whisper-cli。若本机已有 whisper-cli.exe 及 DLL，填写其所在目录将直接引用，不复制、不移动、不覆盖；留空则使用默认目录（需要时再安装）。",
            "path",
            "",
            cfg.vulkan_bin_dir,
            [
                _option("", "使用默认目录", "默认 ~/.kinolens-vulkan/bin；保持旧版行为",
                        default=True, selected=not cfg.vulkan_bin_dir),
            ],
            "--vulkan-bin-dir",
            allow_custom=True,
            custom_input=custom,
        ))
    if detection.get("needs_models_dir"):
        custom = {**dir_custom, "placeholder": "例如 D:\\模型\\ggml 或 E:\\我的 模型"}
        qs.append(_question(
            "vulkan_models_dir",
            "已有 GGML 模型目录（可选）",
            "未自动发现可用 GGML 模型。若本机已有 ggml-*.bin，填写其所在目录将直接引用，不复制、不移动、不覆盖；留空则使用默认目录（Vulkan 无模型时默认下载量化版 large-v3-turbo-q5_0，约 574 MB）。",
            "path",
            "",
            cfg.vulkan_models_dir,
            [
                _option("", "使用默认目录", "默认 ~/.kinolens-vulkan/models；保持旧版行为",
                        default=True, selected=not cfg.vulkan_models_dir),
            ],
            "--vulkan-models-dir",
            allow_custom=True,
            custom_input=custom,
        ))
    return qs


def _display_summary(cfg: Config, detection: dict | None = None) -> dict:
    """Read-only presentation of the effective configuration."""
    summary = {
        "understanding": cfg.understanding,
        "workspace": str(cfg.workspace),
        "media_ttl_seconds": cfg.media_ttl,
        "ttl_seconds": cfg.ttl,
        "capacity_gib": cfg.capacity // GIB,
        "allow_media_export": cfg.allow_media_export,
        "cloud_video_policy": cfg.cloud_video_policy,
        "vulkan_models_dir": cfg.vulkan_models_dir or "",
        "vulkan_bin_dir": cfg.vulkan_bin_dir or "",
    }
    if detection is not None:
        summary["vulkan_resources"] = {
            "auto_detected": detection.get("auto_detected"),
            "whisper_cli": detection.get("whisper_cli"),
            "models_dir": detection.get("discovered_models_dir"),
            "auto_model": detection.get("auto_model"),
        }
    return summary


def configure(action, reopen=False, **changes):
    path = policy.config_path()
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    previous = Config.parse(data, require_bridge=False)
    allowed = {"downloads", "extension", "ffprobe", "workspace"} if action == "install" else PREFERENCES
    require(not changes or action in {"setup", "set", "install"}, "INVALID_ARGUMENT")
    require(all(k in allowed for k in changes), "INVALID_ARGUMENT")
    require(action in {"show", "offer", "setup", "set", "reset", "install"}, "INVALID_ARGUMENT")
    require(not reopen or action == "offer", "INVALID_ARGUMENT")
    offer = action == "offer" and (reopen or not (previous.setup_prompted or previous.setup_complete))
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
    result = dict(config=str(path), **{k: getattr(cfg, k) for k in PREFERENCES},
                  setup_prompted=cfg.setup_prompted, setup_complete=cfg.setup_complete,
                  ask_user=offer, changed=changed, downloads=cfg.downloads, local_output=out_root(),
                  restart_browser_mcp=bool(cfg.downloads and (action == "install" or set(changed).intersection(RESTART))))
    if action == "offer":
        detection = _resource_detection()
        result.update({
            "offer_schema": 1,
            "questions": _questions(previous, detection) if offer else [],
            "defaults": _default_values(),
            "resource_detection": detection,
            "display": _display_summary(cfg, detection),
        })
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kinolens config", allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("show", help="validate and print current preferences")
    offer_parser = sub.add_parser("offer", help="after successful checks, offer setup once as structured questions")
    offer_parser.add_argument("--reopen", action="store_true",
                              help="explicitly re-enter onboarding after a cancel/interrupt (does not mark setup complete)")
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
        p.add_argument("--vulkan-models-dir",
                       help="custom existing GGML model directory (absolute local path; quotes for spaces)")
        p.add_argument("--vulkan-bin-dir",
                       help="custom existing whisper-cli directory (absolute local path; quotes for spaces)")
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
    if not args.get("reopen", False):
        args.pop("reopen", None)
    try:
        result = configure(**args)
    except (OSError, ValueError, TypeError, Failure):
        parser.error("Invalid configuration or local path. Check config.json and the supplied options.")
    print(json.dumps(result, default=str))
    return 0

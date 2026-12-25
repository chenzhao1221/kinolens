"""Managed-local-file entry point for the main (browser) project.

This entry accepts ONLY local files (optionally constrained to ``KINOLENS_MANAGED_DIR``),
ignores ``KINOLENS_COOKIES_FROM_BROWSER`` / cookie arguments, rejects URLs outright and
never falls back to URL downloading.  The standalone ``kinolens`` CLI keeps its URL
support unchanged.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _is_url(s: str) -> bool:
    return s.startswith("http://") or s.startswith("https://")


def local_only_enabled() -> bool:
    return (os.environ.get("KINOLENS_LOCAL_ONLY") or "").strip() == "1"


def managed_root(root=None) -> Path | None:
    raw = root if root is not None else (os.environ.get("KINOLENS_MANAGED_DIR") or "").strip()
    if not raw:
        return None
    return Path(os.path.expanduser(str(raw))).resolve()


def validate_managed_local(path: str, root=None) -> str:
    """Validate a path for the managed-local entry and return its absolute path."""
    raw = (path or "").strip().strip('"')
    if not raw:
        raise ValueError("仅接收受管本地文件：路径为空")
    if _is_url(raw):
        raise ValueError(f"仅接收受管本地文件，不接受链接：{raw}")
    p = Path(os.path.expanduser(raw))
    if not p.is_file():
        raise FileNotFoundError(f"找不到受管本地文件：{raw}")
    resolved = p.resolve()
    base = managed_root(root)
    if base is not None:
        try:
            resolved.relative_to(base)
        except ValueError:
            raise ValueError(f"文件不在受管目录内（KINOLENS_MANAGED_DIR={base}）：{resolved}") from None
    return str(resolved)


def main(argv=None) -> int:
    """Console-script entry (``kinolens-local``): same options as the CLI, local-only enforced."""
    os.environ["KINOLENS_LOCAL_ONLY"] = "1"
    from . import cli
    args = list(sys.argv[1:] if argv is None else argv)
    if "--local-only" not in args:
        args = ["--local-only", *args]
    return cli.main(args)


if __name__ == "__main__":
    sys.exit(main())

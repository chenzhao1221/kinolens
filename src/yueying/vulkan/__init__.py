"""Vulkan speech recognition backend (whisper.cpp) for yueying.

This subpackage keeps everything the Vulkan path needs inside yueying:
runtime/model path discovery, local GGML model catalogue + optional download,
whisper-cli invocation and the JSON timeline parser.  It never modifies
site-packages or system drivers.
"""

from . import paths  # noqa: F401

__all__ = ["paths"]

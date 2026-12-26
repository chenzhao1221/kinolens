KinoLens (影镜) — Third-Party Notices and Upstream License
===========================================================

KinoLens is distributed under the MIT + No Capture License (MITNC-1.1)
(SPDX-License-Identifier: LicenseRef-MITNC-1.1), Copyright (c) 2026 chenzhao1221.
See LICENSE for the full text. All newly added code and the overall distribution
of this project are released under MITNC-1.1.

Part of the KinoLens base framework is derived from the upstream open-source
project yueying (https://github.com/vsh5dvsch7-png/yueying), which is released
under the MIT License, Copyright (c) 2026 yueying contributors. The original
MIT License and copyright notice are preserved verbatim below and remain in
effect for the upstream yueying code and its derivatives.

Upstream yueying — MIT License
------------------------------

MIT License

Copyright (c) 2026 yueying contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

Other upstream and third-party attributions
-------------------------------------------

1. Vulkan backend (src/kinolens/vulkan/)
   Path layout, GGML model lookup/download and whisper-cli invocation are adapted from
   yueying-vulkan (https://github.com/chenzhao1221/yueying-vulkan), MIT License,
   Copyright (c) 2026 yueying-vulkan contributors.
   This fork embeds the backend directly in the package; it does not modify site-packages
   or ship a patch installer.

2. whisper.cpp (https://github.com/ggml-org/whisper.cpp)
   MIT License. The local whisper-cli executable (v1.9.5-dev, GGML_VULKAN backend) is
   provided by the user's machine or installed separately; it is not redistributed here.

3. ggml (submodule of whisper.cpp)
   MIT License. Tensor backend including ggml-vulkan.

4. Whisper GGML models (ggml-*.bin)
   MIT License (ggerganov/whisper.cpp on Hugging Face). Not redistributed here; reused
   from the local model directory or downloaded on demand.

5. Vulkan loader / AMD Vulkan ICD
   The Vulkan loader is Apache-2.0 (Khronos Group). The AMD proprietary driver is not
   distributed or modified by this project; an existing local ICD is used only for this
   tool via VK_DRIVER_FILES. System drivers are never changed.

6. MinGW-w64 runtime DLLs shipped alongside a user-provided whisper-cli build
   GPL v3 with GCC Runtime Library Exception.

7. Optional Python dependencies
   faster-whisper / ctranslate2 (MIT), yt-dlp (Unlicense), mcp (MIT), Pillow (MIT-CMU),
   imageio-ffmpeg (BSD-2-Clause) and their transitive dependencies are installed from PyPI
   under their own licenses and are not bundled in this repository.

See NOTICE for the companion third-party notices summary.

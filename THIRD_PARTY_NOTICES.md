# Third-party notices

These notices cover the default models, media tools and selected dependencies of [OptiCue](README.md) 2.2.x. Each license applies to the named component. This file does not grant a license to OptiCue’s own source code.

From version 2.2.1, Windows setup saves these notices and the license texts below in `%LOCALAPPDATA%\Programs\OptiCue\THIRD_PARTY_NOTICES.txt`. Choose **Notices** after installation or repair to read them offline.

## Default models and tools

| Component | Role in OptiCue | License |
| --- | --- | --- |
| [Gemma 4 12B](https://ollama.com/library/gemma4:12b) · Google DeepMind | Checks transcripts, translates dialogue and proposes edits. The default Ollama tag is `gemma4:12b`. | [Apache 2.0](docs/licenses/Apache-2.0.txt) · [Google model card](https://huggingface.co/google/gemma-4-12B-it) |
| [Cohere Transcribe 2.0](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) · Cohere Labs | Transcribes speech and provides word timings. The speech service loads `CohereLabs/cohere-transcribe-2.0`. | [Apache 2.0](docs/licenses/Apache-2.0.txt) |
| [Ollama](https://github.com/ollama/ollama/tree/v0.40.26) · Copyright (c) Ollama | Runs the language model locally. Windows setup reuses an existing installation or downloads [v0.40.26](https://github.com/ollama/ollama/releases/tag/v0.40.26). | [MIT](docs/licenses/Ollama-MIT.txt) for Ollama’s own code · [Upstream license](https://github.com/ollama/ollama/blob/v0.40.26/LICENSE) |
| [FFmpeg and FFprobe](https://github.com/GyanD/codexffmpeg/releases/tag/9.1) · FFmpeg developers | Inspect media streams and extract audio or embedded subtitles. Windows setup uses Gyan Doshi’s 9.1 Essentials build. | [GNU GPL v3](docs/licenses/GPL-3.0.txt) for this [Windows build](https://www.gyan.dev/ffmpeg/builds/) |

### What setup downloads

The [Windows installer](installer/package.py) includes the compiled desktop client and the Python service code. It fetches FFmpeg and FFprobe separately. With **Install local AI** selected, [setup](installer/models.py) also downloads or reuses Ollama and the two models. Model licenses are independent of the runtime. If you select another model or provider, check its terms.

OptiCue invokes FFmpeg and FFprobe as separate programs. [Windows setup](installer/resources_setup.py) keeps the distributor’s license in `ffmpeg\LICENSE` under the installation directory. The Windows build uses [FFmpeg 9.1](https://github.com/FFmpeg/FFmpeg/tree/n9.1).

The [Docker image](Dockerfile) installs Debian’s `ffmpeg` package. [FFmpeg licensing depends on the build](https://ffmpeg.org/legal.html). Run `ffmpeg -L` and `ffprobe -L` in the relevant environment to check the license of each installed binary.

## Desktop and language libraries

- [Windows desktop notices](docs/licenses/desktop.txt) include React, Lucide, Tauri and the Rust runtime dependency inventory for OptiCue 2.2.x. Versions come from the [npm lockfile](desktop/package-lock.json) and [Cargo lockfile](desktop/src-tauri/Cargo.lock). The [source for option-ext 0.2.0](https://static.crates.io/crates/option-ext/option-ext-0.2.0.crate) is available under [MPL 2.0](https://www.mozilla.org/en-US/MPL/2.0/).
- The Windows client uses the [Microsoft WebView2 SDK loader](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3800.47/License) and the shared [WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/). Microsoft’s terms for these components are separate from the license for the Rust bindings.
- [PyKakasi 2.3.0](https://pypi.org/project/pykakasi/2.3.0/) by Hiroshi Miura and contributors is licensed under [GNU GPL v3 or later](docs/licenses/GPL-3.0.txt). OptiCue imports it for [Japanese readings](app/japanese.py) and uses its dictionary for [word boundaries](app/word_boundary.py). The package documents the KAKASI and UniDic dictionary credits.
- [OpenCC Python 0.1.7](https://pypi.org/project/opencc-python-reimplemented/0.1.7/) converts between Simplified and Traditional Chinese under [Apache 2.0](docs/licenses/Apache-2.0.txt). [Silero VAD Lite 0.4.0](https://pypi.org/project/silero-vad-lite/0.4.0/) detects speech. Its package includes MIT notices for the wrapper and Silero model.

Windows setup installs Python packages from the [API](installer/api.lock) and [speech](installer/speech.lock) lockfiles. The speech service also uses PyTorch and Torchaudio from the [CPU](installer/cpu.lock) or [CUDA](installer/cu128.lock) package list. See [installation components](installer/README.md#component-sources) for Python, uv and Microsoft runtimes. Consult each distribution for the terms of its bundled dependencies.

## Redistribution

Keep the license texts and attribution notices that accompany the components you distribute. If you redistribute model weights, review [Apache 2.0, section 4](https://www.apache.org/licenses/LICENSE-2.0). For GPL-covered binaries, review the [corresponding source requirements in GPL v3, section 6](https://github.com/FFmpeg/FFmpeg/blob/n9.1/COPYING.GPLv3) for the exact build, including its linked libraries. A link to upstream FFmpeg alone may not cover that build.

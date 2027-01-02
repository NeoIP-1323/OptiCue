# Windows setup

The Windows release contains a per-user installer for x64 Windows 10 and 11. It uses .NET Framework 4.8 and a standard Windows account. Release builds are currently unsigned. Obtain them from the [GitHub release](https://github.com/NeoIP-1323/OptiCue/releases/latest) and compare `Get-FileHash .\OptiCue-Setup.exe -Algorithm SHA256` with the published checksum. Follow your organisation’s software policy if Windows blocks the file.

## What the installer does

- Creates `%LOCALAPPDATA%\Programs\OptiCue` and checks for WebView2 and the Visual C++ runtime. If a runtime is missing, setup downloads the Microsoft installer and checks its publisher. Windows may prompt for administrator approval for the shared Visual C++ runtime.
- Extracts the compiled Tauri application, Python API, speech service and a generated two-track example. No GitHub password or API key is needed by setup.
- Checks a pinned uv archive, installs CPython 3.13.18 under `.runtime` without registering it globally, and sets up `.venv`. The package lists specify hashes for binary wheels. The FFmpeg and FFprobe build is also verified before use.
- When local AI is selected, creates `.venv-cohere`, chooses CUDA 12.8 for compatible NVIDIA cards or CPU otherwise, and checks PyTorch and the speech service. Setup obtains the public [Cohere Transcribe model](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) and [Gemma 4](https://ollama.com/library/gemma4:12b). It uses an existing Ollama CLI when available and downloads the standalone runtime otherwise. See [third-party notices](../THIRD_PARTY_NOTICES.md) for the model, runtime and media tool licenses.
- Reuses shared model caches. Keep a connection available during setup. On a fresh PC the two model downloads alone total approximately 12.3 GB. Additional packages vary by device. Allow 30 GB free for local AI or 2 GB for the smaller install. The progress bar indicates the current installation stage.
- Creates desktop and Start menu shortcuts, registers an entry in Windows Installed apps and only creates a local `.env` if one does not exist.

After installation or repair, select **Notices** to open the third-party license texts offline. You can also open `%LOCALAPPDATA%\Programs\OptiCue\THIRD_PARTY_NOTICES.txt` from File Explorer. Both setup options include this file. Repair restores it if missing and uninstall removes it.

## Recovery and removal

To upgrade from 2.1 or 2.2.0, close all OptiCue windows and run the newly downloaded [2.2.1 installer](https://github.com/NeoIP-1323/OptiCue/releases/download/v2.2.1/OptiCue-Setup.exe). Choose **Repair** to update in place. The copy already installed on your PC contains the previous version. If you run the subtitle API separately, restart it with the updated code before opening OptiCue.

Close the app before repair or removal. Use one copy at a time. A development copy and the installed desktop can otherwise connect to the same local services. Reopen the same EXE and use **Repair** to restore the application and dependencies. If you initially skipped AI, tick the checkbox before choosing **Repair**. If setup did not finish, reopen it and choose **Retry**. Check the local log at `%LOCALAPPDATA%\OptiCue\Setup\setup.log` for a failed step. Review it before sharing.

To remove the program, open setup again, select **Uninstall** and confirm. The same maintenance screen is available from Windows Installed apps. Removal deletes the installed code, private environments, bundled media tools, app-owned Ollama files and shortcuts. It keeps the local configuration, job database, logs, saved exports, GGUF files in `models\llm`, user-managed model caches, separately installed tools and the shared WebView profile. Reinstalling can reuse those files. The setup EXE that you downloaded is yours to keep or remove.

## Build from source

Use Windows x64, PowerShell, the .NET Framework compiler and the [desktop build prerequisites](../docs/development.md#windows-desktop). Python 3.13 and FFmpeg with libx264 and mov_text must be on PATH for the bundled demo. From the project root run

```powershell
powershell.exe -NoProfile -File .\installer\build.ps1
```

Output goes to `output\installer\OptiCue-Setup.exe` and `OptiCue-Setup.exe.sha256`. The build uses a separate Cargo target directory, remaps local paths and generates the demo from source. It packages application files and the blank configuration template. Never publish a working `.env`, developer environment or job folder.

For release testing, build with `-Lab` to redirect the install to `output\build\Lab profile\OptiCue` and use an isolated shortcut folder and test registration key. This test harness is excluded from the release. It uses the same installation and removal engine. Run it on a Windows test computer with the shared Microsoft runtimes installed. The following checks make real network requests and the optional AI step may involve large downloads.

```powershell
powershell.exe -NoProfile -File .\installer\build.ps1 -Lab
.\output\build\OptiCue-Lab.exe install
python installer\smoke.py
.\output\build\OptiCue-Lab.exe ai
.\output\build\OptiCue-Lab.exe uninstall
```

The smoke test uses its own API port. It inspects two subtitle tracks in the bundled video, checks the four converted cues and exports SRT and WebVTT. The installer’s Python tests cover integrity, cancellation and device selection. To refresh the pinned Windows wheel hashes after a requirements change, run `python installer\refresh_locks.py <uv.exe> <python.exe>` from a clean checkout with an x64 Python 3.13 interpreter and review the resulting lockfiles.

Before publishing a build, compare the model identifiers and archive versions with the [third-party notices](../THIRD_PARTY_NOTICES.md). Refresh the [desktop attributions](../docs/licenses/desktop.txt) when the npm or Cargo dependency graph changes. Include applicable license texts and source information with any redistributed components.

## Component sources

[uv](https://github.com/astral-sh/uv/releases/tag/0.14.0) · [Python builds](https://github.com/astral-sh/python-build-standalone) · [FFmpeg for Windows](https://github.com/GyanD/codexffmpeg/releases/tag/9.1) · [WebView2](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) · [PyTorch](https://pytorch.org/get-started/locally/) · [Ollama](https://github.com/ollama/ollama/releases/tag/v0.40.26)

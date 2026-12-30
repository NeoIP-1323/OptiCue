# Operations and recovery

## Stopping jobs and closing the desktop

**Stop generation** marks a queued or running job as `cancelled` in SQLite, interrupts its media processes and HTTP requests, and prevents late progress updates from reviving it. OptiCue keeps the original media, job settings and completed checkpoints. A speech model may need to finish loading or complete its current computation before it can stop decoding. An external provider may finish a request it already received.

**Resume from saved work** verifies the original file and any selected track, then requeues the same job. If the previous attempt is still stopping, wait a few seconds and retry. The percentage can stay at its last reading while OptiCue checks saved results. **Start over** lets you correct your settings and generate a separate job. The desktop and browser each remember their most recent job.

Windows groups services launched by OptiCue and their child processes in a shared Job Object. Closing or force-ending the last desktop instance releases the group, including its log readers. Services started independently, Docker containers and processes left by older versions stay outside this group. Closing the desktop during processing can leave an interrupted job for automatic recovery. Use **Stop generation** first if you want the job to wait for your decision.

## Installed Windows app

Use **OptiCue-Setup.exe** for installation, repair or removal. The default location is `%LOCALAPPDATA%\Programs\OptiCue`. The paths below are relative to that folder on an installed PC and to the repository root on a development PC. Setup writes a separate diagnostic log to `%LOCALAPPDATA%\OptiCue\Setup\setup.log`. Close OptiCue before rerunning setup. See [Windows maintenance](../installer/README.md#recovery-and-removal).

## Which log to open

The Windows launchers resolve `logs/` from the project directory. Launching from a shortcut or a different working directory should not create logs there.

| Symptom | First file to check | Source |
| --- | --- | --- |
| Cannot open the app, services fail to start or stay open | `logs/launcher.log` | Rust launcher, Python shortcut and fallback window |
| Upload, job or worker error | `logs/api.log` | Local Uvicorn and worker output |
| AI Assistant skipped a line | `logs/api.log` | Search for `Editor validation failed` to see the failure category, pass number and unresolved line count |
| Speech startup, transcription or device issue | `logs/speech.log` | Local Cohere service |
| Model server startup trouble | `logs/ollama.log` | Ollama when started by this project |
| Desktop code crashes | `logs/desktop.crash.log` | Native panic location or Python fallback fault handler |
| Docker request or worker error | `docker compose logs --tail 100 subtitle-api` | Docker's local logging driver |
| Incorrect transcription or translation | `data/jobs/<job_id>/monitor.json` and the monitor API | Per-job checks and SQLite history |

From the project root, follow a live log in PowerShell with `Get-Content -LiteralPath .\logs\launcher.log -Tail 40 -Wait`. Reopen it after a rotation. A reused server keeps its own output destination. For example, when the Ollama tray application already owns the server, its output stays with Ollama. Closing the last window leaves that tray-managed server running.

### Editor review

The assistant checks up to eight editable lines per request. A successful model HTTP response can still contain unreadable JSON (`invalid_json`), a missing changes list (`invalid_changes_array`), an unexpected or repeated ID, or an invalid replacement. The validation log records categories and counts without copying the instruction, dialogue or model reply.

The editor keeps valid suggestions while the service retries unresolved lines in smaller groups and finally one at a time. The API returns `skipped_ids` for lines it could not check and `retry_count` for additional model calls. The editor displays line numbers from the reviewed track. A model outage interrupts the scan, leaving available suggestions for manual review. Apply wanted changes before closing the editor or switching tracks.

### Retention and privacy

- The local API log reader checks the five desktop logs above and their numbered rotations at startup and every 24 hours while running. It removes ordinary records after 7 days and recognized errors, tracebacks and crashes after 30 days. The next check catches up after the app has been closed. Size rotation may discard older content sooner.
- The cleaner reads local timestamps, falls back to modification time for older untimestamped records, and rewrites mixed files under the shared writer lock. Locked files can be retried on a later pass. It skips links and unrelated files. Job databases, monitor reports, checkpoints, edits, subtitles, archived logs and externally managed Docker or Ollama logs are outside this policy.
- New desktop launcher and service messages use UTF-8 and local time in `YYYY-MM-DD HH:MM:SS` format. Each file rolls before the next complete record would exceed 5 MiB. The active file and the newest three generations remain, with `.1` the newest previous file.
- A small windowless Python reader receives each newly started service's combined output, using only the standard library. It can keep writing while another window uses the service and exits when the pipe closes. Closing the launcher does not keep a log file locked. If writes fail, the reader drains the pipe and reports the number of skipped records when it recovers.
- The fallback Python fault handler needs an open file descriptor. Its raw traces roll on the next fallback start. Native panic logging records the source location and omits the payload. A silent or unused service may have no log yet.
- The reader filters recognizable credential and environment records and bounds very long lines. Logs may still mention local paths, titles or filenames. Review excerpts before sharing. Keep archived logs out of version control.
- Container logs are separate, limited to four 5 MB files by the Compose logging driver. Manually started services continue to write to their terminal unless redirected.

## Speech environments

The desktop uses the Cohere speech server on port 8101 by default. The alternative Qwen server uses port 8100. Install each provider in its own Python environment because their Transformers dependencies differ. Follow the [speech setup instructions](development.md#cohere-speech-recognition) and test a short recording before changing an existing installation.

## Cleanup review

- Close the app and stop its services before maintenance. Keep the Python environments, launcher, configuration, media tools and model files used by that installation.
- Python test caches and desktop build outputs can be regenerated. Keep a working executable until you have verified the replacement.
- Back up the SQLite database together with its job files, editor drafts and exported subtitles. Keep runtime data, logs and backups outside Git. For Docker, back up the named volume separately.
- To recover source code, start from a clean checkout and restore local configuration separately. Confirm that the API responds and that a sample job completes before switching to the restored installation.

## Docker storage

The container uses Python 3.13 with FFmpeg to match the API environment and enable the supported Linux x86-64 voice detector. The build checks imports, assets, dependencies and detector initialization on that architecture. The container serves port 8000 internally. Compose publishes it on the PC's loopback interface at port 8001 so the local Windows API can retain 8000.

The named volume key remains `subtitle-data`. Keep using the same Compose project name for an existing deployment. Before upgrading a shared installation, stop the old worker and back up that volume. At startup the Compose entrypoint checks for a legacy root-owned `/data`. It adjusts ownership of recognized writable database and job files, title JSON and application directories, then runs the API as UID/GID 10001. Uploaded media and source-path files remain in place. The volume root marks completion. The normal startup path skips that directory walk. The desktop's Windows `data/` is never mounted by this Compose file.

Use `docker compose config --quiet` for validation without printing resolved environment values. Audio transcription needs a speech service reachable from Docker. Translation and AI review need a language model. When using Cohere on the PC with an older Qwen configuration, set `DOCKER_SPEECH_URL=http://host.docker.internal:8101` for Compose. See the [run instructions](development.md#docker-compose).

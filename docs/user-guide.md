# OptiCue for Windows

[Project overview](../README.md) · [Windows setup](../installer/README.md) · [Language model](#choose-a-language-model) · [Stop and resume](#stop-and-resume) · [Preview and edit](#preview-and-edit) · [Export](#export)

## Choose where to start

| What you have | What to do |
| --- | --- |
| A video or audio recording | [Generate subtitles](#generate-subtitles) from speech. |
| A video with selectable subtitles | [Use a built-in track](#use-a-built-in-track) to skip transcription. |
| Media and a separate subtitle file | [Open both files](#open-an-existing-subtitle-file) to edit immediately. |

## Generate subtitles

1. Drop a video or audio file onto OptiCue, or select **Choose file**. If prompted about built-in subtitles, choose **Transcribe audio**.
2. Set **Spoken language** or keep **Auto-detect**. For multiple soundtracks, choose the recording on the left and confirm or correct its language on the right. Select **Use selected track**. Reopen **Spoken language** to change either choice.
3. Under **Translate to**, choose a target language or **No translation** for a transcript in the original language.
4. If the filename is unclear, enter the **Movie or series title** to help identify names and terminology. Choose [how much to check](#choose-how-much-to-check).
5. Select **Generate subtitles**. The progress bar shows the stages for this job. Expand **Processing details** to check the current task and when progress last changed.
6. Under **Subtitle files**, select **Preview & Edit** to check the result or **Export** to save it directly.

### Use a built-in track

When OptiCue detects a text track, select **Use subtitles**. For several tracks, choose one and select **Use selected track**. Check **Subtitle language** and set it if the track is unlabelled. To switch sources before generation, select the track name under **Generate subtitles**.

OptiCue reads the dialogue and timing from text tracks such as SubRip, ASS/SSA, WebVTT and MP4 timed text. It skips audio processing and discards embedded styling. A **Forced** track may include only signs or occasional dialogue. For image-based subtitles such as PGS or text burned into the picture, choose **Transcribe audio** to capture the speech.

**Try it without AI models.** Drop the installed sample into OptiCue from `%LOCALAPPDATA%\Programs\OptiCue\output\demo\OptiCue-demo.mp4`. Choose the Simplified Chinese track and select **Traditional Chinese** under **Translate to**. Turn off **Background research** and **AI double-check**, then select **Generate subtitles**. The silent sample has four timed lines. OptiCue converts the script locally and keeps the timing.

### Choose how much to check

Open **Settings** (the gear at the top right) before starting a job. Both switches are on by default.

- **Audio preprocessing** checks for missed speech. Turn it off for a clear recording to skip extra processing.
- **Background research** uses the title or filename to look up names and terms on Wikipedia and Wikidata. Turn it off to skip these online lookups.

The **AI double-check** control sits beside **Generate subtitles**. **Focused** checks flagged lines with nearby dialogue and is the default. **Full** checks every line and takes longer. For speech input, it can also flag misheard words before translation. **Off** skips AI review while retaining timing and layout checks. [How OptiCue checks subtitle quality](subtitle-quality.md)

### Choose a language model

OptiCue uses Gemma 4 by default to translate and review subtitles. Advanced users can switch to a model that better suits their graphics memory (VRAM). Your own model **must be a single GGUF file** (`.gguf`). Choose a chat or instruct model and check a short translation first because quality varies.

1. Open **Settings → Advanced settings → Models** and select **Open models folder**. This opens `models\llm` inside the OptiCue folder.
2. Copy your `.gguf` file there. When the copy finishes, select **Refresh**.
3. Choose the file under **Choose a model** and select **Save changes**. OptiCue imports it into Ollama and switches when the import finishes.

The list also includes models already installed in Ollama, which need no import. To return to the original model, choose the one marked **Default**.

| Before you choose | What to expect |
| --- | --- |
| Graphics memory | OptiCue does not measure VRAM. Leave room beyond the file size. A model that is too large may run slowly or fail to load. |
| Disk space | An import needs about the same space again. You can delete the original file from `models\llm` afterwards. |
| Active jobs | Wait for queued or running jobs to finish before switching. A resumed job keeps the model it started with. |
| Unsupported files | Split GGUF files, vision add-ons (`mmproj`) and formats such as `.safetensors` cannot be used. |

The same page shows the speech model. Transcription always uses Cohere Transcribe.

## Stop and resume

During generation, select **Stop generation** (the square inside a circle). Wait for **Generation stopped** before choosing what to do next.

| Situation | Action |
| --- | --- |
| Continue later | Keep the original file in place. **Resume from saved work** reuses completed steps and the original settings. An unfinished step may run again. |
| Wrong language or track | Choose **Start over**, correct your selection and start a new job. |
| Connection lost | OptiCue reconnects automatically. Use **Retry services** to check the connection. |
| Generation failed | Choose **Retry from saved work** when available. If the source changed, start a new job. |

The desktop remembers the most recent job. **Reopen** restores a completed result and its local drafts. Export a copy before starting another job.

## Open an existing subtitle file

Drop the media and one SRT, VTT or ASS file together to open the editor directly. Alternatively, select **Edit existing subtitles**, choose both files and select **Preview & Edit**. Reopening the unchanged pair at the same paths restores your local draft.

Use a single track with non-overlapping lines, up to 16 MiB. Save it as UTF-8 or as UTF-16 with a byte order mark. Keep the original ASS file because some third-party effects may be lost on export.

## Preview and edit

![OptiCue editor with the fourth subtitle selected, video and text on the left, and timed lines on the right](screenshots/preview-and-edit.jpg)

For translated jobs, select the target language, the source language or **Target + Source** (bilingual) in the top bar. In bilingual mode, the translated line appears above a smaller source line on the video, and the track switch above the editor box or inside **Aa Style** selects which track to edit or style. Choose a line under **Subtitle lines**, use **Loop line** to replay it and edit the text below the player. OptiCue saves edits as a local draft. Export a file to use those edits in another player.

- **Review warnings.** If OptiCue flagged lines, select **Needs review**. Listen to each line, correct it if necessary and choose **Mark reviewed**. Use **Reviewed** to revisit it.
- **Split a line.** Place the cursor before the first word of the next subtitle and press **Ctrl+Enter** or select **Split at cursor**. OptiCue uses the word's start time when available. For an estimated split, adjust the slider or select **Use playhead**, then **Confirm split**. **Undo split** rejoins the last pair.
- **Change appearance.** Under **Aa Style**, choose **All subtitles** or **Selected line** before changing the font, colour, size or position.

### Suggest changes with AI Assistant

1. Open **AI Assistant** and give a specific instruction, such as “Use ‘North Pier’ for the station name throughout this scene.”
2. Choose **Entire subtitle**, **Selected line** or **Time range**. **Protect my edits and splits** is on by default.
3. Select **Find improvements**. Click a timestamp to review the scene, clear unwanted suggestions and choose **Apply selected**. **Undo last AI edit** is available during this session.

To accept changes without previewing them, enable **Apply automatically** and select **Find and apply changes**. If the review stops because the service is unavailable, check the suggestions collected so far before applying them.

The assistant uses the current draft and any saved job context. It skips transcription and online research. If a reply is unusable, the assistant keeps valid suggestions and retries unresolved lines for up to three passes in total. Check skipped lines manually. Apply any suggestions you want to keep before closing the editor. Choosing **Cancel** during review discards pending suggestions.

## Export

Check the active track (including **Target + Source** for paired bilingual subtitles on translated jobs), choose a format and select **Export**. SRT and VTT save text and timing. **ASS · Styled** also saves appearance—including the scaled secondary line in bilingual mode—and requires a compatible player and fonts. OptiCue suggests a separate filename for imported subtitles, such as `interview_edited.srt`.

To set the default format and folder, open **Settings → Advanced settings → Export** and select **Save changes**. Advanced settings also include appearance, processing preferences, [models](#choose-a-language-model), notifications and diagnostics. If a service stays unavailable, open **Diagnostics → Check services** or see [maintenance and recovery](maintenance.md).

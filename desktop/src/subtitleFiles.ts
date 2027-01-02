import { invoke } from "@tauri-apps/api/core";
import { save } from "@tauri-apps/plugin-dialog";
import { formatAss } from "./ass";
import { readStyles, type JobStyles } from "./captionStyles";
import { applyDraft, cueText, formatSubtitles, hasEdits, type Draft, type TrackChoice, type Version } from "./drafts";
import { suggestedSubtitleFilename } from "./logic";
import { readPreferences, type Preferences } from "./preferences";
import type { CueItem, JobView, LanguageOption, MediaFileInfo } from "./types";

export type Format = "srt" | "vtt" | "ass";
const formatNames: Record<Format, string> = {
  srt: "SubRip subtitle", vtt: "WebVTT subtitle", ass: "Advanced SubStation Alpha (styled)",
};

export function languageLabel(code: string | null | undefined, languages: LanguageOption[]) {
  if (!code || code === "auto") return "Original";
  return languages.find(option => option.code === code)?.name ?? code;
}

export function exportDestination(job: JobView, media: MediaFileInfo, version: TrackChoice,
  format: Format, prefs: Preferences, importedName?: string) {
  const language = version === "original" ? job.spoken_language : job.target_language;
  const suffix = language && language !== "none" && language !== "auto" && /^[a-zA-Z]{2,3}(-[a-zA-Z]+)*$/.test(language)
    ? "." + language : "";
  const base = suggestedSubtitleFilename(media, null, version, format);
  const name = importedName ? importedName.replace(/\.(srt|vtt|ass)$/i, "") + "_edited." + format
    : base.slice(0, -format.length - 1) + suffix + "." + format;
  const dir = prefs.folder === "video" ? media.path.slice(0, Math.max(0, media.path.lastIndexOf("\\"), media.path.lastIndexOf("/")))
    : prefs.folder === "custom" ? prefs.customFolder : "";
  return { name, quickPath: dir ? dir.replace(/[\\/]+$/, "") + "\\" + name : "" };
}

async function afterExport(path: string, openFolder: boolean) {
  if (openFolder) {
    // An Explorer failure should never turn a successful write into a failed export.
    try { await invoke("open_export_folder", { destinationPath: path }); } catch { /* saved */ }
  }
  return path;
}

// Both windows export the same track, including edits. Unedited files stay byte-for-byte
// identical to the service's export and remain available if the cue list failed to load.
export async function saveSubtitles(
  job: JobView, media: MediaFileInfo, version: TrackChoice, format: Format,
  cues: CueItem[], draft: Draft, styles?: JobStyles, importedName?: string,
): Promise<string | null> {
  const bilingual = version === "bilingual";
  const timelineVersion: Version = bilingual ? "translated" : version;
  const downloadPath = format === "ass" || importedName ? undefined : job.downloads?.[`${version}_${format}`];
  const synthesizeBilingual = bilingual && !downloadPath && cues.length > 0;
  if (!importedName && format !== "ass" && !downloadPath && !synthesizeBilingual) {
    throw new Error("This subtitle file isn't available yet.");
  }
  let text: string | undefined;
  if (importedName || synthesizeBilingual || hasEdits(draft, version) || format === "ass") {
    if (!cues.length) throw new Error("Couldn't load every edited line. Reopen the editor and try again.");
    const edited = applyDraft(cues, draft, timelineVersion);
    const ids = new Set(edited.map(c => c.id));
    for (const [id, pair] of Object.entries(draft)) {
      if (pair.parts?.[timelineVersion]?.some(part => !ids.has(part.id))
        || (pair[timelineVersion] !== undefined && !ids.has(Number(id)))) {
        throw new Error("Couldn't load every edited line. Try reopening the editor.");
      }
    }
    const checkedTracks: Version[] = bilingual ? ["translated", "original"] : [version];
    for (const [index, cue] of edited.entries()) {
      for (const track of checkedTracks) {
        if (cueText(cue, track).split(/\r\n?|\n/).some(line => !line.trim())) {
          const number = cue.source_id === undefined ? cue.id : index + 1;
          throw new Error(`Remove the empty line in subtitle #${number} before exporting.`);
        }
      }
    }
    if (format === "ass") {
      const jobStyles = styles ?? readStyles(job.job_id);
      const { width, height, duration } = { ...job.quality?.speech, ...job.speech_info, ...job.quality?.media };
      const ratio = jobStyles.aspectRatio ?? (width && height ? width / height : undefined);
      text = bilingual
        ? formatAss(edited, "bilingual", jobStyles.translated, ratio, duration, jobStyles.original)
        : formatAss(edited, version, jobStyles[version], ratio, duration);
    } else {
      text = formatSubtitles(edited, version, format);
    }
  }
  const prefs = readPreferences();
  const { name, quickPath } = exportDestination(job, media, version, format, prefs, importedName);
  if (quickPath && await invoke<boolean>("save_new_subtitle", {
    destinationPath: quickPath, text: text ?? null, downloadPath: downloadPath ?? null,
  })) {
    return afterExport(quickPath, prefs.openFolder);
  }
  const destinationPath = await save({
    title: importedName ? "Save edited subtitles" : `Save ${version} subtitles`,
    defaultPath: name,
    filters: [{ name: formatNames[format], extensions: [format] }],
  });
  if (!destinationPath) return null;
  if (!destinationPath.toLowerCase().endsWith(`.${format}`)) {
    throw new Error(`Choose a filename ending in .${format} for this export.`);
  }
  if (text !== undefined) {
    await invoke("save_edited_subtitle", { destinationPath, text });
  } else {
    await invoke("save_subtitle_file", { destinationPath, downloadPath });
  }
  return afterExport(destinationPath, prefs.openFolder);
}

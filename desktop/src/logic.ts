import type { JobView, MediaFileInfo } from "./types";

export const ALLOWED_EXTENSIONS = [
  "mp4",
  "mkv",
  "mov",
  "avi",
  "webm",
  "m4v",
  "wmv",
  "flv",
  "mpg",
  "mpeg",
  "ts",
  "mp3",
  "wav",
  "m4a",
  "aac",
  "flac",
  "ogg",
  "opus",
] as const;

export const STAGE_LABELS: Record<string, string> = {
  uploaded: "Selected",
  "reading-subtitles": "Reading built-in subtitles",
  extracting: "Extracting audio",
  preprocessing: "Audio preprocessing",
  transcribing: "Transcribing",
  researching: "Researching",
  translating: "Translating",
  "converting-script": "Converting Chinese script",
  "verifying-names": "Verifying names",
  finalizing: "Saving subtitles",
  "double-checking": "Double-checking",
  done: "Done",
  failed: "Failed",
};

export interface StepItem {
  key: string;
  label: string;
  state: "completed" | "active" | "failed" | "upcoming";
}

export function stageDisplayLabel(stageName: string, fallback?: string): string {
  if (!stageName) return fallback || "";
  return STAGE_LABELS[stageName] || fallback || stageName;
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  const mb = bytes / (1024 * 1024);
  if (mb >= 1024) {
    return `${(mb / 1024).toFixed(2)} GB (${mb.toFixed(1)} MB)`;
  }
  if (mb >= 1) {
    return `${mb.toFixed(1)} MB`;
  }
  const kb = bytes / 1024;
  return `${Math.max(0.1, kb).toFixed(1)} KB`;
}

export function formatTimestamp(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "00:00:00,000";
  const totalMs = Math.round(seconds * 1000);
  const ms = totalMs % 1000;
  const totalSec = Math.floor(totalMs / 1000);
  const s = totalSec % 60;
  const totalMin = Math.floor(totalSec / 60);
  const m = totalMin % 60;
  const h = Math.floor(totalMin / 60);
  const pad2 = (n: number) => String(n).padStart(2, "0");
  const pad3 = (n: number) => String(n).padStart(3, "0");
  return `${pad2(h)}:${pad2(m)}:${pad2(s)},${pad3(ms)}`;
}

export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return mins > 0 ? `${mins}m ${String(rem).padStart(2, "0")}s` : `${rem}s`;
}

export function pollRetryDelayMs(failureCount: number): number {
  return failureCount <= 10 ? 2000 : 5000;
}

export function suggestedSubtitleFilename(
  jobVideo: MediaFileInfo | null,
  selectedVideo: MediaFileInfo | null,
  version: "translated" | "original" | "bilingual",
  ext: "srt" | "vtt" | "ass" = "srt",
): string {
  const source = jobVideo ?? selectedVideo;
  const stem = source?.stem?.trim() || "subtitle";
  return `${stem}_${version}.${ext}`;
}

export function buildStageSteps(job: JobView | null): StepItem[] {
  const stages = job?.planned_stages?.filter(key => key !== "finalizing");
  const fallback = job?.subtitle_stream != null ? ["reading-subtitles"]
    : ["extracting", ...(job?.audio_preprocessing ? ["preprocessing"] : []), "transcribing", "double-checking"];
  const planned = ["uploaded", ...(stages?.length ? stages : fallback), "done"];

  if (!job) {
    return planned.map((key) => ({
      key,
      label: stageDisplayLabel(key),
      state: "upcoming",
    }));
  }

  if (job.status === "done") {
    return planned.map((key) => ({
      key,
      label: stageDisplayLabel(key),
      state: "completed",
    }));
  }

  const targetStage = job.status === "failed" ? job.failed_stage || job.stage : job.stage;
  const activeIdx = planned.indexOf(targetStage === "finalizing" ? "done" : targetStage);

  return planned.map((key, idx) => {
    const label = stageDisplayLabel(key);
    if (job.status === "failed") {
      if (activeIdx >= 0 && idx < activeIdx) return { key, label, state: "completed" };
      if (idx === activeIdx || (activeIdx === -1 && key === targetStage)) {
        return { key, label, state: "failed" };
      }
      return { key, label, state: "upcoming" };
    }
    if (activeIdx >= 0 && idx < activeIdx) {
      return { key, label, state: "completed" };
    }
    if (idx === activeIdx) {
      return { key, label, state: "active" };
    }
    return { key, label, state: "upcoming" };
  });
}

export function buildJobStatusLine(job: JobView): string {
  const pct = Math.max(0, Math.min(100, Number(job.percent || 0)));
  if (job.status === "failed") {
    return `Failed: ${job.error || "unknown error"}`;
  }
  let stageText: string;
  if (job.status === "queued") {
    stageText = "Waiting for the current job to finish";
  } else if (job.stage === "uploaded") {
    stageText = "Starting";
  } else {
    stageText = job.stage_label || stageDisplayLabel(job.stage);
  }
  const spoken = job.spoken_language
    ? ` · ${job.subtitle_stream != null ? "Subtitle" : "Spoken"} language: ${job.spoken_language}` : "";
  return `${Number(pct.toFixed(1))}% · ${stageText}${spoken}`;
}

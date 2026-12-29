import type { JobView, MediaFileInfo } from "./types";

const lastKey = "ai-subtitle.last-job.v1";
export interface LastJob { id: string; path: string }

export function readLastJob(): LastJob | null {
  try {
    const item = JSON.parse(localStorage.getItem(lastKey) || "null");
    if (item && typeof item.id === "string" && /^job_[a-zA-Z0-9_]{1,80}$/.test(item.id)
      && typeof item.path === "string" && item.path.trim() && !item.path.includes("\0")) {
      return { id: item.id, path: item.path };
    }
  } catch { /* Unavailable storage must never interrupt a running job. */ }
  return null;
}

export function rememberJob(item: LastJob) {
  try { localStorage.setItem(lastKey, JSON.stringify(item)); } catch { /* Session only. */ }
}

export function dismissJob(id: string) {
  try {
    if (readLastJob()?.id === id) localStorage.removeItem(lastKey);
  } catch { /* Session only. */ }
}

export function isProcessing(job: JobView) {
  return job.status === "running" || job.status === "queued";
}

export function elapsedForJob(job: JobView, now: number) {
  const start = Date.parse(job.attempt_at || job.created_at || "");
  const end = isProcessing(job) ? now : Date.parse(job.updated_at || "");
  return Number.isFinite(end - start) ? Math.max(0, Math.floor((end - start) / 1000)) : 0;
}

// Keep subtitles and edits exportable even if their original drive is offline.
// An empty path prevents invoking the editor or the "next to video" shortcut.
export function offlineMedia(job: JobView): MediaFileInfo {
  const name = job.original_filename?.split(/[\\/]/).pop() || "Subtitles";
  const dot = name.lastIndexOf(".");
  return { path: "", name, stem: dot > 0 ? name.slice(0, dot) : name,
    size_bytes: 0, extension: dot > 0 ? name.slice(dot) : "" };
}

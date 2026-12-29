import { useEffect, useMemo, useState } from "react";
import { needsReview, speechInfo } from "./jobReport";
import type { CueItem, JobView, QualityCheck, QualityIssue } from "./types";

export type ReviewItems = Map<number, QualityIssue[]>;
const labels: Record<string, string> = {
  translation_coverage: "Translation incomplete. Check the original dialogue.",
  name_coverage: "A name could not be verified.",
  finished_subtitle_source_review: "Source comparison incomplete.",
  focused_subtitle_review: "Focused review incomplete.",
  whole_subtitle_sense_fix: "Full review incomplete.",
};

// Warnings are attached to generated lines. Split lines share their parent's
// review decision, even when only one of the two language tracks is split.
export const sourceId = (cue: CueItem) => cue.source_id ?? cue.id;

export function reviewRows(cues: CueItem[], items: ReviewItems, marks: Set<number>) {
  const pending: number[] = [], reviewed: number[] = [];
  const seen = new Set<number>();
  cues.forEach((cue, index) => {
    const id = sourceId(cue);
    if (!items.has(id) || seen.has(id)) return;
    seen.add(id);
    (marks.has(id) ? reviewed : pending).push(index);
  });
  return { pending, reviewed };
}

export function reviewNeighbour(cues: CueItem[], rows: number[], selected: number, direction: 1 | -1) {
  const id = cues[selected] && sourceId(cues[selected]);
  const others = rows.filter(index => sourceId(cues[index]) !== id);
  const order = direction === 1 ? others : others.reverse();
  return order.find(index => direction * (index - selected) > 0) ?? order[0];
}

export function reviewItems(checks: QualityCheck[] = []): ReviewItems {
  const items: ReviewItems = new Map();
  const add = (issue: QualityIssue) => {
    if (!Number.isSafeInteger(issue.cue_id) || issue.cue_id < 1) return;
    const reasons = items.get(issue.cue_id) ?? [];
    if (!reasons.some(item => item.reason === issue.reason && item.track === issue.track)) {
      reasons.push(issue);
      items.set(issue.cue_id, reasons);
    }
  };
  for (const check of checks) {
    const detailed = new Set<number>();
    for (const issue of check.issues ?? []) {
      detailed.add(issue.cue_id);
      add(issue);
    }
    const signal = typeof check.signal === "object" ? check.signal : undefined;
    for (const id of check.unresolved_ids ?? check.coverage?.unresolved_ids ?? signal?.unresolved_ids ?? []) {
      if (!detailed.has(id)) add({ cue_id: id, reason: labels[check.check] ?? "Check this line." });
    }
  }
  return items;
}

export function reviewKey(jobId: string) {
  return `subtitle:reviewed:v1:${jobId}`;
}

export function readReviewed(jobId: string) {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(reviewKey(jobId)) ?? "[]");
    if (Array.isArray(raw)) return new Set<number>(raw.filter(id => Number.isSafeInteger(id) && id > 0));
  } catch { /* Keep the review queue available if local storage fails. */ }
  return new Set<number>();
}

export function writeReviewed(jobId: string, ids: Set<number>) {
  if (ids.size) localStorage.setItem(reviewKey(jobId), JSON.stringify([...ids]));
  else localStorage.removeItem(reviewKey(jobId));
}

export function reviewAttention(job: JobView, items: ReviewItems, reviewed: Set<number>) {
  if (!items.size) return needsReview(job);
  if (speechInfo(job).warnings?.length || [...items.keys()].some(id => !reviewed.has(id))) return true;
  // Reviewing lines cannot clear a separate job-level failure or unmatched speech.
  return Boolean(job.quality?.checks?.some(check => {
    if (check.check === "final_coverage") {
      return typeof check.signal === "object" && Boolean(check.signal?.unassigned);
    }
    if (check.issues?.length || check.unresolved_ids?.length || check.coverage?.unresolved_ids?.length ||
        (typeof check.signal === "object" && check.signal?.unresolved_ids?.length)) return false;
    return typeof check.after === "object" ? Object.values(check.after).some(Boolean) : Boolean(check.after);
  }));
}

// A completed editor review updates the generator and details dialog via
// WebView storage events, leaving the original report unchanged.
export function useReviewStatus(job: JobView | null) {
  const jobId = job?.job_id;
  const checks = job?.quality?.checks;
  const items = useMemo(() => reviewItems(checks), [checks]);
  const [state, setState] = useState(() => ({ jobId, marks: jobId ? readReviewed(jobId) : new Set<number>() }));
  useEffect(() => {
    if (!jobId) return;
    const reload = (event?: StorageEvent | FocusEvent) => {
      if (!event || !(event instanceof StorageEvent) || !event.key || event.key === reviewKey(jobId)) {
        setState({ jobId, marks: readReviewed(jobId) });
      }
    };
    reload();
    window.addEventListener("storage", reload);
    window.addEventListener("focus", reload);
    return () => {
      window.removeEventListener("storage", reload);
      window.removeEventListener("focus", reload);
    };
  }, [jobId]);
  const marks = state.jobId === jobId ? state.marks : new Set<number>();
  const pending = [...items.keys()].filter(id => !marks.has(id)).length;
  return { items, pending, marks, attention: job ? reviewAttention(job, items, marks) : false };
}

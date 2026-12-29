import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { QualityReport } from "./QualityReport";
import { CueList } from "./SubtitleEditor";
import {
  readReviewed, reviewAttention, reviewItems, reviewKey, reviewNeighbour, reviewRows, writeReviewed,
} from "./reviewQueue";
import type { CueItem, JobView, QualityCheck } from "./types";

const checks: QualityCheck[] = [
  { check: "name_coverage", unresolved_ids: [1], issues: [{ cue_id: 1, reason: "Uncertain name" }] },
  { check: "final_coverage", corrected_ids: [2, 3], issues: [{ cue_id: 1, reason: "Uncertain name" }],
    resolved: [{ cue_id: 2, reason: "Spelling fixed" }] },
  { check: "focused_subtitle_review", coverage: { unresolved_ids: [3] } },
];
const job: JobView = { job_id: "review", status: "done", stage: "done", percent: 100, target_language: "en",
  planned_stages: [], needs_review: true, quality: { cue_count: 4, checks } };
const cues: CueItem[] = [1, 2, 3, 4].map(id => ({
  id, start: id * 2, end: id * 2 + 2, original_text: "Bonjour", translated_text: "Hello",
}));

afterEach(() => vi.unstubAllGlobals());

describe("editor review queue", () => {
  it("deduplicates issues across checks, excluding resolved items and retaining incomplete reviews", () => {
    const items = reviewItems(checks);
    expect([...items.keys()]).toEqual([1, 3]);
    expect(items.get(1)).toHaveLength(1);
    expect(items.get(3)?.[0].reason).toContain("Focused review");
    expect(reviewAttention(job, items, new Set([1]))).toBe(true);
    expect(reviewAttention(job, items, new Set([1, 3]))).toBe(false);
    expect(reviewAttention({ ...job, speech_info: { warnings: ["Audio unavailable"] } }, items, new Set([1, 3])))
      .toBe(true);
  });

  it("navigates by generated ID after a split and never double counts newly created parts", () => {
    const split = [{ ...cues[0], source_id: 1, end: 3 }, { ...cues[0], source_id: 1, id: 5, start: 3 },
      ...cues.slice(1)];
    const items = reviewItems(checks);
    const { pending } = reviewRows(split, items, new Set());
    expect(pending).toEqual([0, 3]);
    expect(reviewNeighbour(split, pending, 1, 1)).toBe(3);
    expect(reviewNeighbour(split, pending, 3, -1)).toBe(0);
    expect(reviewNeighbour(split, pending, 3, 1)).toBe(0);
    const marked = reviewRows(split, items, new Set([1]));
    expect(marked).toEqual({ pending: [3], reviewed: [0] });
    expect(reviewNeighbour(split, marked.pending, 3, 1)).toBeUndefined();
  });

  it("remembers marks locally for one job and tolerates corrupt data", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", { getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value), removeItem: (key: string) => store.delete(key) });
    writeReviewed("review", new Set([1, 3]));
    expect(readReviewed("review")).toEqual(new Set([1, 3]));
    expect(readReviewed("other")).toEqual(new Set());
    const html = renderToStaticMarkup(createElement(QualityReport, { job, cues, source: "French", target: "English" }));
    expect(html).toContain("1 without warnings · 1 auto-corrected");
    expect(html).toContain("2 reviewed");
    expect(html).not.toContain("Review recommended");
    expect(html).not.toContain("Spelling fixed");
    writeReviewed("review", new Set());
    expect(store.size).toBe(0);
    store.set(reviewKey("review"), "{");
    expect(readReviewed("review")).toEqual(new Set());
  });

  it("shows a compact filter and both tracks only when warnings exist", () => {
    const render = (checks: QualityCheck[]) => renderToStaticMarkup(createElement(CueList, {
      cues, checks, jobId: "review", selected: 0, active: -1, changed: new Set<number>(), hidden: false,
      sourceLabel: "French", targetLabel: "English", translated: true, jump: vi.fn(), inspect: vi.fn(),
    }));
    const html = render(checks);
    for (const text of ["Needs review", "Bonjour", "Hello", "Uncertain name"]) expect(html).toContain(text);
    expect(render([])).not.toContain("Needs review");
  });
});

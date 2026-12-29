import { describe, expect, it, vi } from "vitest";
import { commitEdits, parseTime, requestEdits, selectLines, type Batch } from "./assistant";
import { applyDraft, readDraft, setDraftText, splitLine, type Draft } from "./drafts";
import type { CueItem } from "./types";

const generated: CueItem[] = Array.from({ length: 20 }, (_, i) => ({
  id: i + 4, start: i * 3, end: i * 3 + 2, original_text: "The train " + i, translated_text: "列車 " + i,
}));
const every = { scope: "all" as const, selected: 1, start: 0, end: 60, protect: true };
const model = async (batch: Batch) => ({
  changes: batch.lines.filter(l => l.editable).map(l => ({ id: l.id, text: "火車 " + l.id, reason: "Localize" })),
});
function proposals(draft: Draft = {}, indices = [1, 2]) {
  return requestEdits(applyDraft(generated, draft, "translated"), draft, "translated", indices, "Localize",
    model, new AbortController().signal, vi.fn());
}

describe("assistant scope", () => {
  it("accepts timestamps and keeps a range half open", () => {
    expect(parseTime("1:12:23,201")).toBeCloseTo(4343.201);
    expect(parseTime("02:10.7")).toBeCloseTo(130.7);
    expect(parseTime("90")).toBe(90);
    for (const bad of ["", "-0.1", "2:60", "1:70:30", "23:00a", "4.1002"]) expect(parseTime(bad)).toBeNaN();
    expect(selectLines(generated, {}, "original", { ...every, scope: "range", start: 2, end: 6 }).indices)
      .toEqual([1]);
    expect(selectLines(generated, {}, "original", { ...every, scope: "selected" }).indices).toEqual([1]);
  });

  it("protects earlier manual edits and both sides of a split but can revisit AI changes", async () => {
    const manual = setDraftText({}, generated[0], "translated", "手動");
    const { draft } = commitEdits(generated, manual, "translated", await proposals(manual));
    const cut = splitLine(generated, draft, generated[3], "translated",
      { before: "列車", after: "3", time: 10, timing: "estimate" });
    const lines = applyDraft(generated, cut.draft, "translated");
    const safe = selectLines(lines, cut.draft, "translated", every);
    expect(safe.protectedCount).toBe(3);
    expect(safe.indices.slice(0, 3)).toEqual([1, 2, 5]);
    expect(selectLines(lines, cut.draft, "translated", { ...every, protect: false }).indices).toHaveLength(21);
    expect(selectLines(applyDraft(generated, cut.draft, "original"), cut.draft, "original", every).protectedCount)
      .toBe(0);
    const edited = await proposals(cut.draft, [4]);
    const result = commitEdits(generated, cut.draft, "translated", edited);
    const editedLines = applyDraft(generated, result.draft, "translated");
    expect(editedLines[4]).toMatchObject({ id: cut.id, start: 10, end: 11, translated_text: "火車 " + cut.id });
    expect(commitEdits(generated, result.draft, "translated", result.applied, true).draft).toEqual(cut.draft);
  });
});

describe("batch review", () => {
  it("batches each requested line once with current source edits and read-only neighbors", async () => {
    const manual = setDraftText({}, generated[0], "original", "Next stop");
    const send = vi.fn(model), progress = vi.fn();
    const lines = applyDraft(generated, manual, "translated");
    const edits = await requestEdits(lines, manual, "translated", lines.slice(1).map((_, i) => i + 1),
      "Localize", send, new AbortController().signal, progress);
    expect(edits.map(p => p.id)).toEqual(lines.slice(1).map(l => l.id));
    expect(send).toHaveBeenCalledTimes(3);
    expect(send.mock.calls[0][0].lines[0]).toMatchObject({ editable: false, source: "Next stop" });
    expect(send.mock.calls[1][0].lines.length).toBe(12);
    expect(progress.mock.calls).toEqual([[8, 8], [16, 16], [19, 19]]);
  });

  it("cancels outstanding work without returning partial proposals", async () => {
    const controller = new AbortController();
    const send = vi.fn(async (batch: Batch) => {
      if (batch.lines[0].id > 4) controller.abort();
      return model(batch);
    });
    const edits = await requestEdits(generated, {}, "original", generated.map((_, i) => i),
      "Localize", send, controller.signal, vi.fn());
    expect(edits).toEqual([]);
    expect(send).toHaveBeenCalledTimes(2);
  });

  it("refuses responses for read-only neighbors", async () => {
    await expect(requestEdits(generated, {}, "original", [1], "Localize",
      async () => ({ changes: [{ id: 4, text: "oops", reason: "oops" }] }), new AbortController().signal, vi.fn()))
      .rejects.toThrow("Invalid assistant edit");
  });
});

describe("assistant apply and undo", () => {
  it("skips stale lines and any later edits without rewriting the other track", async () => {
    const edits = await proposals();
    for (const track of ["original", "translated"] as const) {
      const draft = setDraftText({}, generated[1], track, "edited while awaiting model");
      const result = commitEdits(generated, draft, "translated", edits);
      expect(result.applied).toEqual([edits[1]]);
      expect(result.draft[5]).toEqual(draft[5]);
      const later = setDraftText(result.draft, generated[2], "translated", "edited after AI");
      expect(commitEdits(generated, later, "translated", result.applied, true).draft).toEqual(later);
      expect(later[6]).toEqual({ translated: "edited after AI" });
    }
  });

  it("can restore overwritten manual edits and keeps authorship after reload", async () => {
    const manual = setDraftText({}, generated[1], "translated", "my own wording");
    const result = commitEdits(generated, manual, "translated", await proposals(manual));
    expect(result.draft[5].assistant?.translated).toBe(true);
    vi.stubGlobal("localStorage", { getItem: () => JSON.stringify(result.draft) });
    try { expect(readDraft("test")).toEqual(result.draft); } finally { vi.unstubAllGlobals(); }
    const restore = commitEdits(generated, result.draft, "translated", result.applied, true);
    expect(restore.draft).toEqual(manual);
    expect(generated[1].translated_text).toBe("列車 1");
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { applyDraft, draftKey, formatSubtitles, readDraft, setDraftText, writeDraft } from "./drafts";
import type { CueItem } from "./types";

const cues: CueItem[] = [
  { id: 3, start: 0.42, end: 1, original_text: "光", corrected_text: "ひかり", translated_text: "光號" },
  { id: 7, start: 3600, end: 3602.125, original_text: "行こう", translated_text: "出發" },
];

describe("subtitle drafts", () => {
  it("edits tracks independently and restores generated wording without altering source data", () => {
    const first = setDraftText({}, cues[0], "original", "ひかり号");
    const both = setDraftText(first, cues[0], "translated", "");
    const edited = applyDraft(cues, both);
    expect(first).toEqual({ 3: { original: "ひかり号" } });
    expect(edited[0]).toEqual({ ...cues[0], corrected_text: "ひかり号", translated_text: "" });
    expect(edited[1]).toBe(cues[1]);
    expect(cues[0].corrected_text).toBe("ひかり");
    const restored = setDraftText(both, cues[0], "original", "ひかり");
    expect(restored).toEqual({ 3: { translated: "" } });
    expect(setDraftText(restored, cues[0], "translated", "光號")).toEqual({});
    expect(setDraftText({}, cues[1], "original", "行こう")).toEqual({});
  });

  describe("job storage", () => {
    beforeEach(() => {
      const storage = new Map<string, string>();
      vi.stubGlobal("localStorage", {
        getItem: (key: string) => storage.get(key) ?? null,
        setItem: (key: string, value: string) => storage.set(key, value),
        removeItem: (key: string) => storage.delete(key),
      });
    });
    afterEach(() => { vi.unstubAllGlobals(); });

    it("isolates jobs and clears fully restored drafts", () => {
      const draft = { 3: { original: "", translated: "新\n文字" } };
      writeDraft("one", draft);
      expect(readDraft("one")).toEqual(draft);
      expect(readDraft("two")).toEqual({});
      writeDraft("one", {});
      expect(localStorage.getItem(draftKey("one"))).toBeNull();
    });

    it("ignores malformed records while retaining valid text", () => {
      const key = draftKey("one");
      localStorage.setItem(key, "{");
      expect(readDraft("one")).toEqual({});
      localStorage.setItem(key, '{"__proto__":{"original":"x"},"01":{"original":"x"},"2":[],"3":{"start":2,"original":false,"translated":"好"},"4":null}');
      expect(readDraft("one")).toEqual({ 3: { translated: "好" } });
    });

    it("propagates write failures", () => {
      vi.stubGlobal("localStorage", { setItem: () => { throw new Error("Quota exceeded"); } });
      expect(() => writeDraft("one", { 3: { original: "text" } })).toThrow("Quota exceeded");
    });
  });
});

describe("edited subtitle export", () => {
  it("uses consecutive SRT indices, original timing, corrected text and multiline edits", () => {
    const edited = applyDraft(cues, { 7: { original: "次の駅へ\r\n行こう" } });
    expect(formatSubtitles(edited, "original", "srt")).toBe(
      "1\n00:00:00,420 --> 00:00:01,000\nひかり\n\n2\n01:00:00,000 --> 01:00:02,125\n次の駅へ\n行こう\n",
    );
  });

  it("uses WebVTT header and timestamps with no cue indices for translated output", () => {
    const edited = applyDraft(cues, { 7: { translated: "去下一站" } });
    expect(formatSubtitles(edited, "translated", "vtt")).toBe(
      "WEBVTT\n\n00:00:00.420 --> 00:00:01.000\n光號\n\n01:00:00.000 --> 01:00:02.125\n去下一站\n",
    );
    expect(formatSubtitles([], "translated", "vtt")).toBe("WEBVTT\n\n");
    expect(formatSubtitles([], "original", "srt")).toBe("");
  });

  it("exports paired bilingual SRT and WebVTT with translated line above original line", () => {
    const edited = applyDraft(cues, { 3: { original: "ひかり号" }, 7: { translated: "去下一站" } }, "translated");
    expect(formatSubtitles(edited, "bilingual", "srt")).toBe(
      "1\n00:00:00,420 --> 00:00:01,000\n光號\nひかり号\n\n2\n01:00:00,000 --> 01:00:02,125\n去下一站\n行こう\n",
    );
    expect(formatSubtitles(edited, "bilingual", "vtt")).toBe(
      "WEBVTT\n\n00:00:00.420 --> 00:00:01.000\n光號\nひかり号\n\n01:00:00.000 --> 01:00:02.125\n去下一站\n行こう\n",
    );
  });
});

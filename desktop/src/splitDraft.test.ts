import { afterEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { save } from "@tauri-apps/plugin-dialog";
import { formatAss } from "./ass";
import { defaultCaption } from "./captionStyles";
import {
  applyDraft, cueText, draftKey, formatSubtitles, hasEdits, lastSplit, readDraft, setDraftText,
  splitLine, undoSplit, writeDraft, type Draft, type Version,
} from "./drafts";
import { splitProposal } from "./splitTiming";
import { saveSubtitles } from "./subtitleFiles";
import type { CueItem } from "./types";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ save: vi.fn() }));

const cues: CueItem[] = [
  {
    id: 3, start: 0, end: 2.8, original_text: "Hello I am Leo", corrected_text: "Hello, I am Leo.",
    translated_text: "我是李奧。",
    words: [
      { text: "Hello", start: 0, end: 0.7 }, { text: "I", start: 0.8, end: 1 },
      { text: "am", start: 1.08, end: 1.3 }, { text: "Leo", start: 1.65, end: 2.7 },
    ],
  },
  { id: 9, start: 3, end: 5, original_text: "See you.", translated_text: "再見。" },
];

function cut(draft: Draft, id: number, version: Version, caret: number) {
  const line = applyDraft(cues, draft, version).find(c => c.id === id)!;
  const proposal = splitProposal(cueText(line, version), caret, line, version);
  if (!proposal) throw new Error("Expected a valid cut");
  return splitLine(cues, draft, line, version, proposal);
}

function edit(draft: Draft, id: number, version: Version, text: string) {
  const base = applyDraft(cues, draft, version, false).find(c => c.id === id)!;
  return setDraftText(draft, base, version, text);
}

function texts(draft: Draft, version: Version) {
  return applyDraft(cues, draft, version).map(line => cueText(line, version));
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("split drafts", () => {
  it("projects and undoes each language independently without duplicating its text", () => {
    const first = cut({}, 3, "original", 12);
    expect(first.id).toBeGreaterThan(9);
    expect(hasEdits(first.draft, "original")).toBe(true);
    expect(hasEdits(first.draft, "translated")).toBe(false);
    expect(texts(first.draft, "translated")).toEqual(["我是李奧。", "再見。"]);
    const second = cut(first.draft, 3, "translated", 2);
    expect(second.id).toBeGreaterThan(first.id);
    let draft = edit(second.draft, second.id, "translated", "里奧。");
    draft = edit(draft, first.id, "original", "LEO!");
    expect(texts(draft, "original")).toEqual(["Hello, I am", "LEO!", "See you."]);
    expect(texts(draft, "translated")).toEqual(["我是", "里奧。", "再見。"]);
    expect(applyDraft(cues, draft, "translated").map(c => c.start)).toEqual([0, 1.4, 3]);
    expect(applyDraft(cues, draft, "original").map(c => c.start)).toEqual([0, 1.65, 3]);
    draft = undoSplit(cues, draft, "original");
    expect(lastSplit(draft, "original")).toBeUndefined();
    expect(lastSplit(draft, "translated")?.id).toBe(second.id);
    expect(texts(draft, "original")).toEqual(["Hello, I am LEO!", "See you."]);
    expect(applyDraft(cues, draft, "original")[0].translated_text).toBe("我是里奧。");
    expect(texts(draft, "translated")).toEqual(["我是", "里奧。", "再見。"]);
    expect(undoSplit(cues, draft, "translated")).toEqual({
      3: { original: "Hello, I am LEO!", translated: "我是里奧。" },
    });
    expect(texts(first.draft, "original")).toEqual(["Hello, I am", "Leo.", "See you."]);
  });

  it("partitions words by their start and allows successive cuts inside different children", () => {
    const middle = cut({}, 3, "original", 9);
    const early = cut(middle.draft, 3, "original", 7);
    const late = cut(early.draft, middle.id, "original", 3);
    const rows = applyDraft(cues, late.draft, "original");
    expect(rows.map(c => c.id)).toEqual([3, early.id, middle.id, late.id, 9]);
    expect(rows.slice(0, 4).map(c => [c.start, c.end, c.source_id])).toEqual([
      [0, 0.8, 3], [0.8, 1.08, 3], [1.08, 1.65, 3], [1.65, 2.8, 3],
    ]);
    expect(rows.slice(0, 4).map(c => c.words)).toEqual(cues[0].words!.map(w => [w]));
    expect(lastSplit(late.draft, "original")).toEqual({ source: 3, id: late.id, left: middle.id });
    const edited = edit(late.draft, early.id, "original", "we");
    const back = undoSplit(cues, edited, "original");
    expect(lastSplit(back, "original")).toEqual({ source: 3, id: early.id, left: 3 });
    expect(texts(back, "original")).toEqual(["Hello,", "we", "am Leo.", "See you."]);
    const earlier = undoSplit(cues, back, "original");
    expect(texts(earlier, "original")).toEqual(["Hello, we", "am Leo.", "See you."]);
    expect(undoSplit(cues, earlier, "original")).toEqual({ 3: { original: "Hello, we am Leo." } });
    expect(undoSplit(cues, middle.draft, "original")).toEqual({});
  });

  it("keeps changes from before and after a cut, including the exact line separator", () => {
    const padded = edit({}, 3, "original", "  Hello,\n   I am Leo.  ");
    const separated = cut(padded, 3, "original", 12);
    expect(undoSplit(cues, separated.draft, "original")).toEqual(padded);
    expect(applyDraft(cues, separated.draft, "translated")[0].corrected_text).toBe(padded[3].original);
    const before = edit({}, 3, "original", "Hi,\r\n  I am Leo.");
    const result = cut(before, 3, "original", 7);
    expect(undoSplit(cues, result.draft, "original")).toEqual(before);
    const left = edit(result.draft, 3, "original", "Bonjour,");
    const both = edit(left, result.id, "original", "I’m Leo.");
    expect(undoSplit(cues, both, "original")).toEqual({ 3: { original: "Bonjour,\r\n  I’m Leo." } });
    expect(texts(both, "original")).toEqual(["Bonjour,", "I’m Leo.", "See you."]);
  });

  it("uses the latest insertion across source cues even when the new split is earlier", () => {
    const later = cut({}, 9, "original", 4);
    const earlier = cut(later.draft, 3, "original", 12);
    expect(lastSplit(earlier.draft, "original")?.source).toBe(3);
    expect(undoSplit(cues, earlier.draft, "original")).toEqual(later.draft);
    expect(undoSplit(cues, later.draft, "translated")).toBe(later.draft);
  });

  it("preserves sparse cuts and child edits across storage, dropping corrupt part metadata only", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
      removeItem: (key: string) => store.delete(key),
    });
    const first = cut({}, 3, "translated", 2);
    const second = cut(first.draft, 3, "original", 12);
    const draft = edit(second.draft, first.id, "translated", "里奧。");
    writeDraft("test", draft);
    expect(readDraft("test")).toEqual(draft);
    expect(readDraft("other")).toEqual({});
    expect(texts(readDraft("test"), "translated")).toEqual(["我是", "里奧。", "再見。"]);
    const broken = JSON.parse(store.get(draftKey("test"))!);
    broken[3].parts.original[1].start = 0;
    store.set(draftKey("test"), JSON.stringify(broken));
    expect(readDraft("test")[3].parts?.original).toBeUndefined();
    expect(texts(readDraft("test"), "translated")).toEqual(["我是", "里奧。", "再見。"]);
  });

  it("exports each projected line once with consecutive indices and shared time boundaries", () => {
    const result = cut({}, 3, "original", 12);
    const draft = edit(result.draft, result.id, "original", "Leo!");
    const source = applyDraft(cues, draft, "original");
    expect(formatSubtitles(source, "original", "srt")).toBe(
      "1\n00:00:00,000 --> 00:00:01,650\nHello, I am\n\n"
      + "2\n00:00:01,650 --> 00:00:02,800\nLeo!\n\n"
      + "3\n00:00:03,000 --> 00:00:05,000\nSee you.\n",
    );
    expect(formatSubtitles(applyDraft(cues, draft, "translated"), "translated", "vtt")).toBe(
      "WEBVTT\n\n00:00:00.000 --> 00:00:02.800\n我是李奧。\n\n00:00:03.000 --> 00:00:05.000\n再見。\n",
    );
    const file = formatAss(source, "original", { base: defaultCaption, lines: { [result.id]: { colour: "#ff0000" } } });
    expect(file.match(/^Dialogue:/gm)).toHaveLength(3);
    expect(file).toContain("Dialogue: 0,0:00:01.65,0:00:02.80,LineStyle1,,0,0,0,,Leo!");
  });

  it("rejects boundary timestamps and stale splits that would discard text", () => {
    const valid = splitProposal(cueText(cues[0], "original"), 12, cues[0], "original")!;
    for (const bad of [{ time: 0 }, { time: 2.8 }, { before: "Hello," }, { after: "Liam." }]) {
      expect(() => splitLine(cues, {}, cues[0], "original", { ...valid, ...bad })).toThrow();
    }
  });

  it("saves a cut-only draft locally, preserves uncut downloads and exports edited translated children", async () => {
    const job = {
      job_id: "test", status: "done", stage: "done", percent: 100, target_language: "zh-Hant",
      planned_stages: [], translation_made: true, downloads: { original_srt: "generated.srt", translated_vtt: "generated.vtt" },
    };
    const media = { path: "clip.mp4", name: "clip.mp4", stem: "clip", extension: "mp4", size_bytes: 5 };
    const first = cut({}, 3, "original", 12);
    vi.mocked(save).mockResolvedValueOnce("cut.srt").mockResolvedValueOnce("plain.vtt").mockResolvedValueOnce("cut.vtt");
    await saveSubtitles(job, media, "original", "srt", cues, first.draft);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "cut.srt", text: expect.stringContaining("2\n00:00:01,650 --> 00:00:02,800\nLeo."),
    });
    await saveSubtitles(job, media, "translated", "vtt", cues, first.draft);
    expect(invoke).toHaveBeenCalledWith("save_subtitle_file", {
      destinationPath: "plain.vtt", downloadPath: "generated.vtt",
    });
    const second = cut(first.draft, 3, "translated", 2);
    const edited = edit(second.draft, second.id, "translated", "里奧。");
    await saveSubtitles(job, media, "translated", "vtt", cues, edited);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "cut.vtt",
      text: "WEBVTT\n\n00:00:00.000 --> 00:00:01.400\n我是\n\n00:00:01.400 --> 00:00:02.800\n里奧。\n\n00:00:03.000 --> 00:00:05.000\n再見。\n",
    });
    expect(invoke).toHaveBeenLastCalledWith("open_export_folder", {destinationPath: "cut.vtt"});
  });
});

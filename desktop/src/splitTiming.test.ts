import { describe, expect, it } from "vitest";
import { splitProposal, suggestCaret } from "./splitTiming";
import type { CueItem } from "./types";

const cue: CueItem = {
  id: 1, start: 0, end: 2.8, original_text: "Hello, I am Leo.",
  words: [
    { text: "hello", start: 0, end: 0.6 },
    { text: ",", start: 0.6, end: 0.6 },
    { text: " I", start: 0.8, end: 1.02 },
    { text: "am", start: 1.08, end: 1.3 },
    { text: "Leo", start: 1.65, end: 2.78 },
  ],
};

describe("split at the caret", () => {
  it("requires confirmation for estimated or out-of-range speech times", () => {
    for (const patch of [{ timing: "estimated" }, { timing: "restored" }, { end: 3 }]) {
      const words = cue.words!.map(word => word.text === "Leo" ? { ...word, ...patch } : word);
      expect(splitProposal(cue.original_text, 12, { ...cue, words }, "original")?.timing).toBe("estimate");
    }
  });

  it("uses the spoken word start on either side of a space, preserving edited punctuation", () => {
    const text = "Hello! I am Leo.";
    for (const caret of [11, 12]) {
      expect(splitProposal(text, caret, cue, "original")).toEqual({
        before: "Hello! I am", after: "Leo.", time: 1.65, timing: "word",
      });
    }
  });

  it("distinguishes repeated words and doesn't use timings for a different sentence", () => {
    const words = [
      { text: "Go", start: 0, end: 0.3 }, { text: "go", start: 0.5, end: 0.8 },
      { text: "go", start: 1.5, end: 2.3 },
    ];
    expect(splitProposal("Go go GO!", 6, { ...cue, words }, "original")).toMatchObject({ time: 1.5, timing: "word" });
    expect(splitProposal("Go go", 3, { ...cue, words }, "original")?.timing).toBe("estimate");
    expect(splitProposal("Hello, I am Liam.", 12, cue, "original")?.timing).toBe("estimate");
    expect(splitProposal(cue.original_text, 12, cue, "translated")?.timing).toBe("estimate");
  });

  it("only claims word timing at actual token boundaries in unspaced subtitles", () => {
    const words = [{ text: "你好", start: 0, end: 0.7 }, { text: "世界", start: 1.1, end: 2 }];
    expect(splitProposal("你好，世界", 3, { ...cue, words }, "original")).toEqual({
      before: "你好，", after: "世界", time: 1.1, timing: "word",
    });
    expect(splitProposal("你好世界", 1, { ...cue, words }, "original")).toMatchObject({
      before: "你", after: "好世界", time: 0.7, timing: "estimate",
    });
  });

  it("estimates when word timings are absent, non-finite or ambiguous", () => {
    const first = { text: "one", start: 0.1, end: 0.3 };
    for (const words of [undefined, [], [{ ...first }, { ...first, text: "two" }],
      [first, { text: "two", start: NaN, end: 0.9 }]]) {
      expect(splitProposal("one two", 4, { ...cue, words }, "original")).toEqual({
        before: "one", after: "two", time: 1.4, timing: "estimate",
      });
    }
  });

  it("rejects empty, punctuation-only, mid-word and mid-grapheme cuts", () => {
    const cases: [string, number][] = [
      ["Hey", 0], ["Hey", 3], ["Hey", 5], ["  Hey", 1], ["hello.", 5], ["(Hello)", 1],
      ["Hello Leo", 7], ["don’t go", 3], ["co-op now", 3], ["Hi 👋", 4], ["👩‍💻 go", 2],
      ["e\u0301lan go", 1], ["か\u3099んばれ", 1], ["Hi\r\nthere", 3],
    ];
    for (const [text, position] of cases) expect(splitProposal(text, position, cue, "original")).toBeNull();
  });

  it("keeps both halves at least 60ms long and rejects invalid durations", () => {
    for (const end of [0, 0.119, -1, NaN]) {
      expect(splitProposal("one two", 4, { ...cue, end }, "original")).toBeNull();
    }
    expect(splitProposal("a bbbbb", 2, { ...cue, start: 2, end: 2.12 }, "original")?.time).toBe(2.06);
    expect(splitProposal("aaaaa b", 6, { ...cue, start: 2, end: 2.14 }, "original")?.time).toBe(2.08);
    expect(splitProposal(cue.original_text, 12, { ...cue, end: 1.66 }, "original")?.timing).toBe("estimate");
  });
});

describe("suggest a matching text boundary", () => {
  it("returns a usable UTF-16 caret nearest the corresponding content fraction", () => {
    expect(suggestCaret("Hello, I am Leo.", 0.75)).toBe(12);
    expect(suggestCaret("👩‍💻 你好", 0.33)).toBe("👩‍💻 ".length);
    expect(suggestCaret("你好世界", 0.5)).toBe(2);
    expect(suggestCaret("abc", 0.5)).toBeNull();
    expect(suggestCaret("one two", NaN)).toBeNull();
  });
});

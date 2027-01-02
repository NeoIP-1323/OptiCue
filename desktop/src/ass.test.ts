import { describe, expect, it } from "vitest";
import { formatAss } from "./ass";
import type { TrackStyles } from "./captionStyles";
import type { CueItem } from "./types";

const cues: CueItem[] = [
  { id: 5, start: 0.42, end: 1.005, original_text: "光", corrected_text: "ひかり", translated_text: "光號" },
  { id: 11, start: 1.005, end: 59.999, original_text: "行こう", translated_text: "走吧，\r\n我們出發" },
  { id: 16, start: 3600.001, end: 3600.002, original_text: "Next", translated_text: "下一站" },
];
const track: TrackStyles = {
  base: { font: "Segoe UI", size: 40, colour: "#e5b014", bold: true, outline: true, backing: false, position: "bottom" },
  lines: {
    11: { colour: "#ffffff", bold: false, backing: true, position: "top" },
    16: { backing: true, bold: false, position: "top", colour: "#ffffff" },
  },
};

describe("styled ASS export", () => {
  it("rejects overlaps caused by rounding and never writes an event beyond the video", () => {
    const tiny = { ...cues[0], start: 0, end: .002 };
    const next = { ...cues[1], start: .002, end: 1.007 };
    expect(() => formatAss([tiny, next], "original", track)).toThrow(/10 ms/);
    expect(() => formatAss([tiny], "original", track, undefined, .002)).toThrow(/10 ms/);
    expect(formatAss([next], "original", track, undefined, 1.007)).toContain(",0:00:01.00,");
    expect(() => formatAss([next], "original", track, undefined, 1)).toThrow(/timing/);
  });

  it("checks source timing and empty lines after converting line breaks", () => {
    for (const start of [-1, NaN, Infinity, 1.005]) {
      expect(() => formatAss([{...cues[0], start}], "original", track)).toThrow(/timing/);
    }
    expect(() => formatAss([{...cues[0], corrected_text: "one\u2028\u0000\nthree"}], "original", track))
      .toThrow(/empty line/);
  });

  it("exports corrected text with shared, ID-based styles and centisecond timing", () => {
    const file = formatAss(cues, "original", track);
    expect(file).toContain("PlayResX: 1280\r\nPlayResY: 720");
    const styles = file.split("\r\n").filter(row => row.startsWith("Style: "));
    expect(styles).toHaveLength(2);
    expect(styles[0]).toContain("Style: Default,Segoe UI,40,&H0014B0E5,");
    expect(styles[0]).toContain(",-1,0,0,0,100,100,0,0,1,2,0,2,51,51,50,1");
    expect(styles[1]).toContain("Style: LineStyle1,Segoe UI,40,&H00FFFFFF,");
    expect(styles[1]).toContain(",0,0,0,0,100,100,0,0,4,2,4,8,51,51,50,1");
    expect(file).toContain("Dialogue: 0,0:00:00.42,0:00:01.01,Default,,0,0,0,,ひかり\r\n");
    expect(file).toContain("Dialogue: 0,0:00:01.01,0:01:00.00,LineStyle1,,0,0,0,,行こう\r\n");
    expect(file).toContain("Dialogue: 0,1:00:00.00,1:00:00.01,LineStyle1,,0,0,0,,Next\r\n");
  });

  it("uses portrait sizing, background without outline and translated line breaks", () => {
    const styles: TrackStyles = {
      base: { ...track.base, font: "Microsoft JhengHei", position: "centre", backing: true, outline: false },
      lines: {},
    };
    const file = formatAss(cues, "translated", styles, 9 / 16);
    expect(file).toContain("PlayResX: 405");
    expect(file).toContain("Style: Default,Microsoft JhengHei,40,");
    expect(file).toContain(",3,4,0,5,16,16,50,1");
    expect(file).toContain(",,走吧，\\N我們出發\r\n");
    expect(file).not.toContain("ひかり");
    expect(formatAss(cues, "translated", styles, NaN)).toContain("PlayResX: 1280");
  });

  it("treats braces, ASS controls, line breaks and commas in user input as text", () => {
    const text = "{\\pos(0,0)}C:\\new\\Here, text\r\nDialogue: fake\u0000";
    const file = formatAss([{ ...cues[0], corrected_text: text }], "original", track);
    expect(file.match(/^Dialogue:/gm)).toHaveLength(1);
    expect(file).toContain(",,\\{\\pos(0,0)\\}C:\\\u2060new\\Here, text\\NDialogue: fake\r\n");
    expect(file).not.toContain("\u0000");
  });

  it("exports bilingual ASS with scaled Secondary style and checks empty lines on both tracks", () => {
    const primaryTrack: TrackStyles = {
      base: { font: "Microsoft JhengHei", size: 40, colour: "#ffffff", bold: true, outline: true, backing: false, position: "bottom" },
      lines: {},
    };
    const secondaryTrack: TrackStyles = {
      base: { font: "Yu Gothic UI", size: 40, colour: "#ffd16c", bold: false, outline: true, backing: false, position: "top" },
      lines: {},
    };
    const file = formatAss(cues, "bilingual", primaryTrack, 16 / 9, undefined, secondaryTrack);
    expect(file).toContain("Style: Default,Microsoft JhengHei,40,&H00FFFFFF,");
    // Secondary line scales 40px -> 29px (72%) and aligns with primary position (bottom = 2)
    expect(file).toContain("Style: Secondary,Yu Gothic UI,29,&H006CD1FF,");
    expect(file).toContain("Dialogue: 0,0:00:00.42,0:00:01.01,Default,,0,0,0,,光號\\N{\\rSecondary}ひかり\r\n");
    expect(() => formatAss([{ ...cues[0], corrected_text: "あ\n\nい" }], "bilingual", primaryTrack)).toThrow(/empty line/);
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { save } from "@tauri-apps/plugin-dialog";
import { formatAss } from "./ass";
import { defaultCaption, readStyles, writeStyles, type TrackStyles } from "./captionStyles";
import { formatSubtitles, splitLine } from "./drafts";
import { saveSubtitles } from "./subtitleFiles";
import { parseSubtitleFile } from "./subtitleImport";
import type { JobView } from "./types";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/plugin-dialog", () => ({ save: vi.fn() }));

const cues = [
  { id: 1, start: 0, end: 1.25, original_text: "下一站\n新宿駅", translated_text: "Next, Shinjuku" },
  { id: 2, start: 1.25, end: 3600.06, original_text: "{\\pos(0,0)} C:\\new\\Here, text", translated_text: "Hello" },
];
const track: TrackStyles = {
  base: { ...defaultCaption, font: "Microsoft JhengHei", size: 44, colour: "#ae1345", position: "centre" },
  lines: { 2: { colour: "#012abc", bold: false, outline: false, backing: true, position: "top" } },
};
const job: JobView = {
  job_id: "import_abc", stage: "done", status: "done", percent: 100, planned_stages: [], target_language: "none",
};
const media = { name: "clip.mp4", stem: "clip", extension: "mp4", size_bytes: 4500, path: "clip.mp4" };

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("subtitle file import", () => {
  it.each(["srt", "vtt"] as const)("reads OptiCue %s exports as one self-contained track", format => {
    for (const version of ["original", "translated"] as const) {
      const text = "\uFEFF" + formatSubtitles(cues, version, format).replace(/\n/g, "\r\n");
      const file = parseSubtitleFile({ name: "subtitle." + format, format, text });
      expect(file.cues).toEqual(cues.map(({ id, start, end, original_text, translated_text }) => ({
        id, start, end, original_text: version === "original" ? original_text : translated_text,
      })));
      expect(formatSubtitles(file.cues, "original", format)).toBe(formatSubtitles(cues, version, format));
    }
  });

  it("reads WebVTT metadata, cue IDs and positioning without adding them to the dialogue", () => {
    const text = "WEBVTT Clip\nLanguage: en\n\nNOTE ignore\ncomment\n\nSTYLE\n::cue {color: lime}\n\n"
      + "cue-b\n00:03.000 --> 00:05.500 align:start\nGoodbye\n\ncue-a\n00:00.047 --> 00:02.000\nHello";
    expect(parseSubtitleFile({ name: "clip.vtt", format: "vtt", text }).cues).toEqual([
      { id: 1, start: .047, end: 2, original_text: "Hello" },
      { id: 2, start: 3, end: 5.5, original_text: "Goodbye" },
    ]);
  });

  it("round-trips OptiCue ASS styles, portrait sizing, literal braces, commas, paths and line breaks", () => {
    const text = formatAss(cues, "original", track, 9 / 16);
    const file = parseSubtitleFile({ name: "film.ass", format: "ass", text });
    expect(file.warning).toBeUndefined();
    expect(file.styles?.original).toEqual(track);
    expect(file.styles?.aspectRatio).toBe(9 / 16);
    expect(formatAss(file.cues, "original", file.styles!.original, file.styles!.aspectRatio)).toEqual(text);
  });

  it("ignores non-dialogue events, handles custom column order and warns before simplifying unsupported effects", () => {
    const text = "[Events]\nFormat: Style, Start, End, Text\nComment: notes\n"
      + "Dialogue: Default,0:00:00.23,0:00:02.60,{\\i1}Welcome, everyone\\NBye";
    const result = parseSubtitleFile({ name: "clip.ass", format: "ass", text });
    expect(result.cues).toEqual([{ id: 1, start: .23, end: 2.6, original_text: "Welcome, everyone\nBye" }]);
    expect(result.warning).toContain("ASS");
  });

  it("remembers an intentional reset of imported ASS styling", () => {
    const records = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => records.get(key) ?? null,
      setItem: (key: string, value: string) => records.set(key, value),
    });
    const { styles } = parseSubtitleFile({ name: "sub.ass", format: "ass", text: formatAss(cues, "original", track) });
    expect(readStyles("import_one", styles).original).toEqual(track);
    writeStyles("import_one", readStyles("unused"), styles);
    expect(readStyles("import_one", styles).original.base).toEqual(defaultCaption);
    expect(readStyles("import_two", styles).original).toEqual(track);
  });

  it.each([
    ["", /No subtitle/],
    ["1\n00:00:00,000 --> 00:00:01,000\nHello\n\n2\nbad time\nBye", /timing/],
    ["00:00:00,000 --> 00:01:60,000\nHello", /timestamp/],
    ["00:00:00,001 --> 00:00:00,001\nHello", /after/],
    ["00:00:00,000 --> 00:00:01,000\n\n", /empty/],
    ["00:00:00,000 --> 00:00:01,000\nA\n\n00:00:00,990 --> 00:00:02,000\nB", /overlap/],
    ["00:00:00,000 --> 00:00:01,000\nA\n00:00:01,000 --> 00:00:02,000\nB", /blank line/],
  ] as const)("rejects invalid timing or missing dialogue without dropping cues (%#)", (text, error) => {
    expect(() => parseSubtitleFile({ name: "sub.srt", format: "srt", text })).toThrow(error);
  });

  it("exports an unedited import or a split draft locally without a generated job", async () => {
    const { name, cues: lines } = parseSubtitleFile({
      format: "srt", name: "episode.zh-Hant.SRT", text: "1\n00:00:00,100 --> 00:00:01,500\nHello there",
    });
    vi.mocked(save).mockResolvedValue("copy.srt");
    await saveSubtitles(job, media, "original", "srt", lines, {}, undefined, name);
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ defaultPath: "episode.zh-Hant_edited.srt" }));
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "copy.srt", text: "1\n00:00:00,100 --> 00:00:01,500\nHello there\n",
    });
    const { draft } = splitLine(lines, {}, lines[0], "original", { before: "Hello", after: "there", time: .7, timing: "estimate" });
    vi.mocked(save).mockResolvedValue("copy.vtt");
    await saveSubtitles(job, media, "original", "vtt", lines, draft, undefined, name);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "copy.vtt", text: "WEBVTT\n\n00:00:00.100 --> 00:00:00.700\nHello\n\n00:00:00.700 --> 00:00:01.500\nthere\n",
    });
  });
});

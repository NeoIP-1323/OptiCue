import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { changeStyle, defaultCaption, hasStyle, readStyles, styleFor, styleKey, writeStyles } from "./captionStyles";

describe("caption styling", () => {
  beforeEach(() => {
    const records = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => records.get(key) ?? null,
      setItem: (key: string, value: string) => records.set(key, value),
      removeItem: (key: string) => records.delete(key),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("applies a property to every line while preserving unrelated overrides", () => {
    const start = readStyles("a").original;
    const line = changeStyle(start, 5, { colour: "#abcd01", bold: false });
    const track = changeStyle(line, null, { size: 48 });
    expect(styleFor(track, 5)).toMatchObject({ size: 48, colour: "#abcd01", bold: false });
    expect(styleFor(track, 9)).toEqual({ ...defaultCaption, size: 48 });
    const recoloured = changeStyle(track, null, { colour: "#ffd16c" });
    expect(recoloured.lines).toEqual({ 5: { bold: false } });
    const cleared = changeStyle(recoloured, 5, null);
    expect(styleFor(cleared, 5)).toEqual(recoloured.base);
    expect(hasStyle(changeStyle(cleared, null, null))).toBe(false);
    expect(hasStyle(start)).toBe(false);
  });

  it("keeps the aspect ratio, job and language with the saved styles", () => {
    const job = readStyles("one");
    job.aspectRatio = 9 / 16;
    job.translated = changeStyle(job.translated, 2, { font: "Microsoft JhengHei", position: "top", backing: true });
    writeStyles("one", job);
    expect(readStyles("one")).toEqual(job);
    expect(hasStyle(readStyles("one").original)).toBe(false);
    expect(hasStyle(readStyles("two").translated)).toBe(false);
    job.translated = changeStyle(job.translated, null, null);
    writeStyles("one", job);
    expect(localStorage.getItem(styleKey("one"))).toBeNull();
  });

  it("drops malformed fields and IDs without losing valid settings", () => {
    localStorage.setItem(styleKey("a"), "{");
    expect(hasStyle(readStyles("a").original)).toBe(false);
    localStorage.setItem(styleKey("a"), JSON.stringify({
      original: {
        base: { font: "bad,font", colour: "#ZZZZZZ", size: 1000, position: "top", bold: 0 },
        lines: { 1: { colour: "#ABCDEF", backing: true }, "0": { size: 60 }, "-2": { size: 28 } },
      },
      translated: false, aspectRatio: -1,
    }));
    expect(readStyles("a").original).toEqual({
      base: { ...defaultCaption, position: "top" },
      lines: { 1: { colour: "#abcdef", backing: true } },
    });
    expect(readStyles("a").aspectRatio).toBeUndefined();
  });

  it("allows the editor to warn about storage failures", () => {
    const job = readStyles("a");
    job.original = changeStyle(job.original, null, { outline: false });
    vi.stubGlobal("localStorage", { setItem: () => { throw new Error("quota"); } });
    expect(() => writeStyles("a", job)).toThrow("quota");
  });
});

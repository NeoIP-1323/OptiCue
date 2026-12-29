import { afterEach, describe, expect, it, vi } from "vitest";
import { accents, defaultPreferences, parsePreferences } from "./preferences";
import { diagnosticSummary } from "./Settings";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe("desktop settings", () => {
  it("starts with all optional processes on, focused review and the system theme", () => {
    expect(defaultPreferences).toMatchObject({
      audioPreprocessing: true, research: true, review: true, depth: "focused", theme: "system",
      color: "Tangerine", folder: "ask", format: "srt", textSize: "default",
    });
    for (const value of Object.values(defaultPreferences)) {
      if (typeof value === "boolean") expect(value).toBe(true);
    }
  });

  it("keeps valid older settings while rejecting invalid options, paths and CSS", () => {
    expect(parsePreferences([])).toEqual(defaultPreferences);
    expect(parsePreferences({
      theme: "dark", animations: false, review: false, research: "false",
      depth: "fastest", color: "toString", folder: "custom", customFolder: "../notes",
      format: "pdf", unknown: "ignored",
    })).toEqual({ ...defaultPreferences, theme: "dark", animations: false, review: false });
    for (const customFolder of ["C:\\Subtitles", "\\\\server\\share\\字幕"]) {
      expect(parsePreferences({ folder: "custom", customFolder })).toMatchObject({ folder: "custom", customFolder });
    }
  });

  it("persists quick options and preferences across fresh sessions", async () => {
    const data = new Map<string, string>();
    vi.stubGlobal("localStorage", { getItem: data.get.bind(data), setItem: data.set.bind(data) });
    const initial = await import("./preferences");
    initial.updatePreferences({ audioPreprocessing: false, research: false, review: true, depth: "full" });
    initial.updatePreferences({ theme: "dark", color: "Sky", format: "ass" });
    vi.resetModules();
    const reopened = await import("./preferences");
    expect(reopened.readPreferences()).toMatchObject({
      audioPreprocessing: false, research: false, review: true, depth: "full", theme: "dark", color: "Sky", format: "ass",
    });
  });

  it("survives damaged or unavailable storage and indicates session-only changes", async () => {
    vi.stubGlobal("localStorage", {
      getItem: () => "{",
      setItem: () => { throw new Error("Storage unavailable"); },
    });
    const prefs = await import("./preferences");
    expect(prefs.readPreferences()).toEqual(defaultPreferences);
    prefs.updatePreferences({ review: false });
    expect(prefs.readPreferences().review).toBe(false);
    expect(prefs.preferencesUnsaved()).toBe(true);
  });

  it("updates themes across windows without applying unrelated editor storage changes", async () => {
    const host = new EventTarget();
    const style = { colorScheme: "", setProperty: vi.fn() };
    const dataset = {};
    vi.stubGlobal("window", host);
    vi.stubGlobal("document", { documentElement: { style, dataset } });
    let saved = "";
    let key = "";
    vi.stubGlobal("localStorage", {
      getItem: () => saved,
      setItem: (name: string, text: string) => { key = name; saved = text; },
    });
    const prefs = await import("./preferences");
    const stop = prefs.installAppearance();
    expect(style.colorScheme).toBe("light dark");
    prefs.updatePreferences({ theme: "dark" });
    expect(style.colorScheme).toBe("dark");
    saved = JSON.stringify({ theme: "light", color: "Mint", textSize: "large", animations: false });
    host.dispatchEvent(Object.assign(new Event("storage"), { key: "subtitle-draft" }));
    expect(style.colorScheme).toBe("dark");
    host.dispatchEvent(Object.assign(new Event("storage"), { key }));
    expect(style.colorScheme).toBe("light");
    expect(dataset).toEqual({ uiSize: "large", motion: "off" });
    expect(style.setProperty).toHaveBeenCalledWith("--accent-light", accents.Mint.light);
    expect(style.setProperty).toHaveBeenCalledWith("--accent-dark", accents.Mint.dark);
    expect(style.setProperty).toHaveBeenCalledWith("--tint", accents.Mint.tint);
    stop();
  });

  it.each(Object.entries(accents))("keeps %s labels readable in both themes", (_, palette) => {
    function luminance(hex: string) {
      const [r, g, b] = hex.slice(1).match(/../g)!.map(channel => {
        const c = parseInt(channel, 16) / 255;
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    function contrast(bright: string, dim: string) {
      return (luminance(bright) + 0.05) / (luminance(dim) + 0.05);
    }
    expect(contrast("#ffffff", palette.light)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(palette.dark, "#171d30")).toBeGreaterThanOrEqual(4.5);
    expect(contrast(palette.tint, palette.lightText)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(palette.darkText, "#202433")).toBeGreaterThanOrEqual(4.5);
  });

  it("never includes project paths or untrusted version strings in diagnostics", () => {
    const result = diagnosticSummary({
      speech_ready: true, ollama_ready: true, ollama_model_ready: false, api_ready: true,
      all_ready: false, project_root: "C:\\private\\project",
    }, "2.0.0\nother private data");
    expect(result).toContain("Subtitle API · Ready");
    expect(result).toContain("Language model · Unavailable");
    expect(result).toContain("Speech recognition · Ready");
    expect(result).not.toContain("private");
  });
});

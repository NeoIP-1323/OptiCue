import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { invoke } from "@tauri-apps/api/core";
import { save } from "@tauri-apps/plugin-dialog";
import { defaultPreferences, readPreferences, setReviewMode, updatePreferences } from "./preferences";
import { Progress } from "./Progress";
import { ReviewMode } from "./Settings";
import { generationOptions, languageSelection, notificationEvent, previewSteps, rememberSelection } from "./generationOptions";
import { exportDestination, saveSubtitles } from "./subtitleFiles";
import type { JobView } from "./types";

vi.mock("@tauri-apps/api/core", () => ({invoke: vi.fn()}));
vi.mock("@tauri-apps/plugin-dialog", () => ({save: vi.fn()}));

const defaults = { ...defaultPreferences };
const media = { name:"clip.mp4", stem:"clip", extension:".mp4", path:"C:\\Videos\\clip.mp4", size_bytes:30 };
const job: JobView = { job_id:"job_12", percent:100, status:"done", stage:"done", planned_stages:[],
  spoken_language:"ja", target_language:"zh-Hant", downloads:{translated_srt:"/translated.srt"} };

beforeEach(() => {
  vi.clearAllMocks();
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem:(key:string) => store.get(key) ?? null,
    setItem:(key:string,data:string) => store.set(key,data), removeItem:(key:string) => store.delete(key) });
  updatePreferences(defaults);
});
afterEach(() => vi.unstubAllGlobals());

describe("review mode in the generator heading", () => {
  const renderMode = (busy = false) =>
    renderToStaticMarkup(createElement(ReviewMode, { mode: generationOptions(readPreferences()).reviewMode, busy }));

  function renderBar(embedded: boolean, current: JobView | null = null, busy = false) {
    const prefs = readPreferences();
    return renderToStaticMarkup(createElement(Progress, {
      job: current, busy, selected: true, preview: previewSteps("en", "zh-Hant", prefs, embedded),
      previewMode: generationOptions(prefs, embedded).reviewMode, detailed: true,
      pollFailures: 0, times: null, elapsed: 0, startup: "",
    }));
  }

  it("switches the one progress bar and request together for audio or built-in tracks", () => {
    for (const mode of ["off", "focused", "full", "off"] as const) {
      setReviewMode(mode);
      const html = renderMode();
      expect(html.match(/type="radio"/g)).toHaveLength(3);
      expect(html.match(/checked=""/g)).toHaveLength(1);
      expect(html.match(/<input[^>]*checked=""[^>]*>/)?.[0]).toContain(`value="${mode}"`);
      expect(html).not.toContain("disabled");
      expect(html).toContain({off: "Skip AI review.", focused: "Check flagged lines only.", full: "Check every subtitle line."}[mode]);
      for (const embedded of [true, false]) {
        expect(generationOptions(readPreferences(), embedded).reviewMode).toBe(mode);
        const bar = renderBar(embedded);
        expect(bar.match(/role="progressbar"/g)).toHaveLength(1);
        expect(bar.match(/<li /g)).toHaveLength((embedded ? 4 : 6) + (mode === "off" ? 0 : 1));
        expect(bar).toContain(embedded ? "Read subtitles" : "Transcribe");
        expect(bar).toContain("Verify names");
        expect(bar.includes("Focused review")).toBe(mode === "focused");
        expect(bar.includes("Full review")).toBe(mode === "full");
      }
    }
  });

  it("locks the switch during a run and keeps that run’s own review mode", () => {
    setReviewMode("off");
    expect(renderMode(true).match(/disabled=""/g)).toHaveLength(3);
    const running: JobView = { ...job, percent: 50, status: "running", review_mode: "full",
      stage: "double-checking", planned_stages: ["reading-subtitles", "double-checking"] };
    const current = renderBar(true, running, true);
    expect(current).toContain("Full review");
    expect(current).toContain("50%");
  });

  it("previews a changed mode after completion without relabeling the finished job", () => {
    const completed: JobView = { ...job, review_mode: "full", planned_stages: ["reading-subtitles", "double-checking"] };
    setReviewMode("off");
    const next = renderBar(true, completed);
    expect(next).toContain("Next generation");
    expect(next).not.toContain("Full review");
    expect(next).not.toContain("100%");
    setReviewMode("full");
    expect(renderBar(true, completed)).toContain("100%");
  });
});

describe("the generator plan", () => {
  it("enables optional processing by default and sends the selected review depth", () => {
    expect(generationOptions(defaults)).toEqual({audioPreprocessing:true, researchEnabled:true, reviewMode:"focused", releaseModels:true});
    expect(generationOptions({...defaults, depth:"full"}).reviewMode).toBe("full");
    expect(generationOptions({...defaults, review:false, depth:"full"}).reviewMode).toBe("off");
  });
  it("keeps standard audio extraction and transcription when preprocessing is off", () => {
    const clean = { ...defaults, audioPreprocessing: false };
    expect(generationOptions(clean)).toEqual({ ...generationOptions(defaults), audioPreprocessing: false });
    expect(previewSteps("auto", "en", clean)).toEqual(
      previewSteps("auto", "en", defaults).filter(key => key !== "preprocessing"));
  });
  it("skips preprocessing for a built-in track without overwriting the audio preference", () => {
    expect(generationOptions(defaults, true).audioPreprocessing).toBe(false);
    expect(generationOptions(defaults, false).audioPreprocessing).toBe(true);
  });
  it("drops only the work which is disabled", () => {
    expect(previewSteps("auto","zh-Hant",defaults)).toEqual([
      "extracting","preprocessing","transcribing","researching","translating","verifying-names","double-checking",
    ]);
    expect(previewSteps("ja","en",{...defaults,review:false})).toContain("verifying-names");
    expect(previewSteps("auto","en",{...defaults,research:false})).toEqual([
      "extracting","preprocessing","transcribing","translating","double-checking",
    ]);
    const fast = {...defaults, research:false, review:false};
    expect(previewSteps("zh-Hans", "zh-Hant", fast)).toEqual([
      "extracting", "preprocessing", "transcribing", "converting-script",
    ]);
    expect(previewSteps("zh-Hant", "zh-Hans", defaults, true)).toEqual([
      "reading-subtitles", "researching", "converting-script", "double-checking",
    ]);
    expect(previewSteps("zh", "zh-Hant", fast, true)).toEqual(["reading-subtitles", "converting-script"]);
    for (const pair of [["auto","none"],["zh-Hant","zh-Hant"],["ja","ja"]]) {
      expect(previewSteps(pair[0],pair[1],fast)).toEqual(["extracting","preprocessing","transcribing"]);
    }
  });
  it("restores known language codes and forgets them when disabled", () => {
    const list = ["none","ja","zh-Hant"].map(code => ({name:code, code}));
    rememberSelection(true,"ja","none");
    expect(languageSelection(list,true)).toEqual({source:"ja",target:"none"});
    rememberSelection(false,"ja","none");
    expect(languageSelection(list,true)).toEqual({source:"auto",target:"zh-Hant"});
    rememberSelection(true,"invalid","bad");
    expect(languageSelection(list,true)).toEqual({source:"auto",target:"zh-Hant"});
  });
  it("uses one notification even if two options apply", () => {
    expect(notificationEvent(job, defaults)).toBe("done");
    expect(notificationEvent({...job,needs_review:true},defaults)).toBe("review");
    expect(notificationEvent({...job,status:"failed"},defaults)).toBe("failed");
    expect(notificationEvent(job,{...defaults, notifyDone:false})).toBeNull();
    expect(notificationEvent({...job,status:"running"},defaults)).toBeNull();
  });
});

describe("export preferences", () => {
  it("uses the media's directory or the chosen folder and language suffix", () => {
    expect(exportDestination(job,media,"translated","srt",{...defaults,folder:"video"}).quickPath)
      .toBe("C:\\Videos\\clip_translated.zh-Hant.srt");
    expect(exportDestination(job,media,"original","ass",{...defaults,folder:"custom",customFolder:"D:\\發佈\\"}).quickPath)
      .toBe("D:\\發佈\\clip_original.ja.ass");
  });
  it("uses exclusive creation, and falls back to Save As on collision", async () => {
    updatePreferences({folder:"video",openFolder:false});
    vi.mocked(invoke).mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    vi.mocked(save).mockResolvedValueOnce(null);
    const run = () => saveSubtitles(job,media,"translated","srt",[],{});
    expect(await run()).toBe("C:\\Videos\\clip_translated.zh-Hant.srt");
    expect(invoke).toHaveBeenCalledWith("save_new_subtitle",expect.objectContaining({downloadPath:"/translated.srt"}));
    expect(save).not.toHaveBeenCalled();
    expect(await run()).toBeNull();
    expect(save).toHaveBeenCalledTimes(1);
    expect(invoke).toHaveBeenCalledTimes(2);
  });
});

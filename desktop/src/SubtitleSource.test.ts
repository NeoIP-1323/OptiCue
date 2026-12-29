import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { preferredTrack, TrackPicker } from "./SubtitleSource";
import { previewSteps } from "./generationOptions";
import { checkSummary, spokenLabel } from "./jobReport";
import { defaultPreferences } from "./preferences";
import { observeJob, Progress } from "./Progress";
import type { JobView, SubtitleTrack } from "./types";

const english: SubtitleTrack = {
  index: 3, language: "en", language_name: "English", codec: "subrip", title: null,
  default: false, hearing_impaired: false, forced: false, supported: true,
};
const italian = { ...english, index: 5, language: "it", language_name: "Italian", default: true };
const images = { ...english, index: 2, supported: false, codec: "hdmv_pgs_subtitle", default: true };

function picker(...tracks: SubtitleTrack[]) {
  return renderToStaticMarkup(createElement(TrackPicker, { tracks, current: null,
    dismiss() {}, choose() {} }));
}

describe("built-in subtitle source", () => {
  it("shows a language once while keeping a meaningful track title", () => {
    expect(picker({ ...english, title: "ENGLISH" })).not.toContain("ENGLISH");
    expect(picker({ ...english, title: "Director commentary" })).toContain("Director commentary");
  });

  it("offers confirmation and audio for one track, even when its language is unknown", () => {
    const html = picker({ ...english, language: null, language_name: null });
    expect(html).toContain("Use the built-in subtitles?");
    expect(html).toContain("Unknown language");
    expect(html).toContain("Transcribe audio");
    expect(html).toContain("Use subtitles");
    expect(html).not.toContain('type="radio"');
  });

  it("preselects a usable track and respects a user's existing selection", () => {
    const tracks = [images, english, italian];
    expect(preferredTrack(tracks, null)?.index).toBe(5);
    expect(preferredTrack(tracks, english)?.index).toBe(3);
    expect(preferredTrack([images, { ...italian, forced: true }, english], null)).toBe(english);
    const html = picker(...tracks);
    expect(html).toContain("Choose a subtitle track");
    expect(html).toContain("Italian · Track 3");
    expect(html).toContain("Unsupported format");
    expect(html.match(/type="radio"/g)).toHaveLength(3);
    expect(html.match(/checked=""/g)).toHaveLength(1);
  });

  it("does not offer image-based subtitles as text or hide the audio fallback", () => {
    expect(preferredTrack([images], null)).toBeUndefined();
    expect(picker(images)).not.toContain("Use subtitles");
    expect(picker(images)).toContain("Transcribe audio");
    expect(picker({ ...italian, forced: true })).toContain("Forced subtitles may cover");
  });

  it("removes only audio work and honors language and review options", () => {
    expect(previewSteps("it", "en", defaultPreferences, true)).toEqual([
      "reading-subtitles", "researching", "translating", "verifying-names", "double-checking",
    ]);
    expect(previewSteps("it", "it", defaultPreferences, true))
      .toEqual(["reading-subtitles", "researching", "double-checking"]);
    expect(previewSteps("en", "none", { ...defaultPreferences, review: false, research: false }, true))
      .toEqual(["reading-subtitles"]);
    expect(previewSteps("en", "none", defaultPreferences, false).slice(0, 3))
      .toEqual(["extracting", "preprocessing", "transcribing"]);
  });
});

const job: JobView = {
  job_id: "job_example", target_language: "en", status: "running", stage: "translating", percent: 25,
  planned_stages: ["reading-subtitles", "translating"], subtitle_stream: 0, speech_info: null,
  work_progress: { completed: 8, total: 21, unit: "lines", retries: 2 },
};

function progress(current: JobView) {
  return renderToStaticMarkup(createElement(Progress, {
    job: current, busy: true, selected: true, preview: [], detailed: true, pollFailures: 0,
    times: observeJob(null, current, Date.now()), elapsed: 8, startup: "",
  }));
}

describe("embedded subtitle progress", () => {
  it("labels the source and shared timing, with no speech or phantom stage indicators", () => {
    const html = progress({ ...job, stage: "reading-subtitles", work_progress: null });
    expect(html).toContain("Reading built-in subtitles");
    expect(html).toContain("Stage 1 of 2");
    expect(html).not.toMatch(/Extract audio|Transcribe|Speech recognition|Stage 0|Finalize/);
    expect(spokenLabel(job)).toBe("Built-in subtitles");
    expect(checkSummary({ check: "final_coverage", signal: { words: 0, timing_source: "embedded" } })?.value)
      .toBe("Built-in track");
  });

  it("shows actual progress counts and retries and treats a retry as activity", () => {
    const html = progress(job);
    expect(html).toContain("Stage 2 of 2");
    expect(html).toContain("8 of 21 lines");
    expect(html).toContain("13 remaining · 2 retries");
    expect(progress({ ...job, work_progress: { completed: 0, total: 0, unit: "", retries: 0 } }))
      .not.toContain("0 remaining");
    const first = observeJob(null, job, 10);
    expect(observeJob(first, { ...job, work_progress: { ...job.work_progress!, retries: 3 } }, 20))
      .toMatchObject({ moved: 20, entered: 10 });
  });
});

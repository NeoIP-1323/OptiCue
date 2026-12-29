import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { wrapHint } from "./CaptionPanel";
import { checkSummary, needsReview, spokenLabel } from "./jobReport";
import { observeJob, Progress } from "./Progress";
import { QualityReport } from "./QualityReport";
import type { JobView } from "./types";

const job: JobView = {
  job_id: "test", target_language: "fr", status: "running", stage: "translating",
  percent: 50, planned_stages: ["transcribing", "translating", "finalizing"],
  language_model: "custom-translation", spoken_language: "ko",
  speech_info: { model: "custom-speech", aligner: "custom-alignment", language_source: "inferred",
    inferred_language: "ko", chunks: 8, reused_chunks: 3 },
};

function progress(current: JobView) {
  return renderToStaticMarkup(createElement(Progress, {
    job: current, busy: current.status === "running", selected: true, detailed: true, elapsed: 120,
    times: observeJob(null, current, Date.now()), preview: [], pollFailures: 0, startup: "",
  }));
}

describe("processing details", () => {
  it("shows a real preprocessing step and no extra step while saving", () => {
    const plan = ["extracting", "preprocessing", "transcribing"];
    const html = progress({ ...job, audio_preprocessing: true, planned_stages: plan, stage: "preprocessing" });
    expect(html).toContain("Stage 2 of 3");
    expect(html).toContain("Audio preprocessing</li>");
    const saving = progress({ ...job, stage: "finalizing", percent: 99.9, planned_stages: [...plan, "finalizing"] });
    expect(saving).toContain("Saving subtitles");
    expect(saving).not.toMatch(/Finalize|Starting generation|Stage 4|100%/);
    expect(saving.match(/class="completed"/g)).toHaveLength(3);
  });
  it("shows the submitted audio option and reports a dialogue mix only when used", () => {
    expect(progress({ ...job, audio_preprocessing: false })).toContain("Audio preprocessing</dt><dd>Off");
    expect(progress({ ...job, audio_preprocessing: true })).toContain("Audio preprocessing</dt><dd>On</dd>");
    expect(progress({ ...job, subtitle_stream: 0, audio_preprocessing: false })).toContain("Audio preprocessing</dt><dd>Skipped");
    const done = { ...job, status: "done", audio_preprocessing: true, speech_info: { audio_mix: "dialogue" } };
    const html = renderToStaticMarkup(createElement(QualityReport, { job: done, source: "Korean", target: "French" }));
    expect(html).toContain("Audio preprocessing</dt><dd>On · Dialogue mix");
  });
  it("uses actual model metadata and separates an inference from detection", () => {
    const html = progress(job);
    expect(html).toContain("custom-translation");
    expect(html).toContain("custom-speech");
    expect(html).toContain("custom-alignment");
    expect(html).toContain("ko (inferred from text)");
    expect(html).toContain("8 · 3 reused");
    expect(spokenLabel({ ...job, speech_info: { language_source: "detected" } })).toBe("ko (detected)");
    expect(spokenLabel({ ...job, speech_info: { language_source: "unknown" } })).toMatch(/unknown/);
    expect(progress({ ...job, speech_info: {}, stage: "transcribing" })).toContain("Speech recognition");
  });

  it("shows missed reviews separately from final track warnings, even before cues arrive", () => {
    const completed: JobView = { ...job, stage: "done", status: "done", percent: 100, translation_made: true,
      quality: { checkpoints_reused: 4, stage_seconds: { translating: 75 }, checks: [
        { check: "focused_subtitle_review", coverage: { requested: 10, completed: 8, unresolved_ids: [23, 24] },
          signal: { total_cues: 120 } },
        { check: "final_coverage", signal: { words: 150, unassigned: 1 },
          issues: [{ cue_id: 15, start: 42.97, end: 44.2, track: "translated", reason: "Check numbers" }] },
      ] },
    };
    const html = renderToStaticMarkup(createElement(QualityReport, {job: completed, source: "Korean", target: "French"}));
    expect(needsReview(completed)).toBe(true);
    expect(progress(completed)).toContain("Subtitles ready for review");
    expect(html).toContain("Korean (inferred from text)");
    expect(html).toContain("8 of 10 requested lines completed · 120 lines total");
    expect(html).toContain("#23, #24");
    expect(html).toContain("149 of 150");
    expect(html).toContain("00:00:42,970 – 00:00:44,200");
    expect(html).toContain("Translation · Check numbers");
    expect(html).toContain("Checkpoints reused");
    expect(html).toContain("1m 15s");
  });

  it("does not count unverified names or force AI checks when disabled", () => {
    const summary = checkSummary({ check: "name_coverage", signal: { identified: 7, verified: 4,
      unresolved: 3, failed_batches: 1 }, unresolved_ids: [1, 5] });
    expect(summary?.value).toContain("4 of 7 verified · 3 unresolved");
    expect(summary?.value).toContain("Failed batches 1");
    expect(summary?.ids).toEqual([1, 5]);
    const html = renderToStaticMarkup(createElement(QualityReport, {
      job: {...job, review_mode: "off", quality: null}, source: "Korean", target: "French",
    }));
    expect(html).toContain("AI double-check off");
    expect(html).not.toContain("verified");
    expect(html).not.toContain("undefined");
  });
});

describe("measured preview hints", () => {
  it("distinguishes saved breaks from visual wraps and clipping", () => {
    expect(wrapHint("一二三", 1, false)).toBe("");
    expect(wrapHint("一二三", 2, false)).toContain("1 soft wrap");
    expect(wrapHint("一二\r\n三", 2, false)).toBe("2 preview rows · 1 saved break");
    expect(wrapHint("一二\n三", 4, false)).toContain("1 saved break · 2 soft wraps");
    expect(wrapHint("wide", 1, true)).toContain("extends beyond the picture");
  });
});

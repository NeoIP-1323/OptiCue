import { describe, expect, it } from "vitest";
import {
  ALLOWED_EXTENSIONS,
  buildJobStatusLine,
  buildStageSteps,
  formatFileSize,
  formatTimestamp,
  pollRetryDelayMs,
  stageDisplayLabel,
  suggestedSubtitleFilename,
} from "./logic";
import type { JobView, MediaFileInfo } from "./types";

describe("desktop UI logic parity & edge cases", () => {
  it("lists all 18 allowed media extensions matching backend ALLOWED_EXT", () => {
    expect(ALLOWED_EXTENSIONS).toHaveLength(18);
    expect(ALLOWED_EXTENSIONS).toContain("mkv");
    expect(ALLOWED_EXTENSIONS).toContain("mp4");
    expect(ALLOWED_EXTENSIONS).toContain("opus");
  });

  it("uses Selected instead of Uploaded and includes Extracting audio", () => {
    expect(stageDisplayLabel("uploaded")).toBe("Selected");
    expect(stageDisplayLabel("extracting")).toBe("Extracting audio");
    expect(
      buildJobStatusLine({
        job_id: "job_1",
        status: "running",
        stage: "uploaded",
        percent: 0,
        target_language: "zh-Hant",
        planned_stages: ["extracting", "transcribing", "double-checking"],
      }),
    ).toBe("0% · Starting");
  });

  it("locks suggested save filename to jobVideo rather than newly selected video", () => {
    const jobVid: MediaFileInfo = {
      path: "D:\\first.mp4",
      name: "first.mp4",
      stem: "first",
      extension: ".mp4",
      size_bytes: 1024,
    };
    const nextVid: MediaFileInfo = {
      path: "D:\\second.mkv",
      name: "second.mkv",
      stem: "second",
      extension: ".mkv",
      size_bytes: 2048,
    };
    expect(suggestedSubtitleFilename(jobVid, nextVid, "translated", "srt")).toBe(
      "first_translated.srt",
    );
    expect(suggestedSubtitleFilename(jobVid, nextVid, "original", "vtt")).toBe(
      "first_original.vtt",
    );
  });

  it("computes stage stepper states accurately for running, done, and failed jobs", () => {
    const running: JobView = {
      job_id: "job_1",
      status: "running",
      stage: "extracting",
      percent: 12,
      target_language: "zh-Hant",
      planned_stages: ["extracting", "transcribing", "translating", "double-checking"],
    };
    const steps = buildStageSteps(running);
    expect(steps.map((s) => `${s.label}:${s.state}`)).toEqual([
      "Selected:completed",
      "Extracting audio:active",
      "Transcribing:upcoming",
      "Translating:upcoming",
      "Double-checking:upcoming",
      "Done:upcoming",
    ]);

    const failed: JobView = {
      ...running,
      status: "failed",
      failed_stage: "transcribing",
      error: "speech server down",
    };
    const fSteps = buildStageSteps(failed);
    expect(fSteps.find((s) => s.key === "extracting")?.state).toBe("completed");
    expect(fSteps.find((s) => s.key === "transcribing")?.state).toBe("failed");
  });

  it("backs off polling cleanly after 10 transient failures without stopping", () => {
    expect(pollRetryDelayMs(1)).toBe(2000);
    expect(pollRetryDelayMs(10)).toBe(2000);
    expect(pollRetryDelayMs(11)).toBe(5000);
    expect(pollRetryDelayMs(25)).toBe(5000);
  });

  it("formats multi-GB file size and SRT timestamps cleanly", () => {
    expect(formatFileSize(7_333_852_774)).toContain("6.83 GB");
    expect(formatTimestamp(62.48)).toBe("00:01:02,480");
  });
});

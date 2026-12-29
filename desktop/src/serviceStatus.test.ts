import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { defaultPreferences } from "./preferences";
import { previewSteps } from "./generationOptions";
import { diagnosticSummary } from "./Settings";
import { canRetryServices, serviceStatus } from "./serviceStatus";
import { Progress } from "./Progress";
import type { ServiceHealth } from "./types";

const health: ServiceHealth = {
  speech_ready: true, ollama_ready: true, ollama_model_ready: false, api_ready: true,
  local_ollama: true, llm_model_configured: true, llm_provider: "ollama",
  ffmpeg_ready: true, ffprobe_ready: true, all_ready: false, project_root: "",
};
const translation = previewSteps("en", "ja", defaultPreferences);

describe("dependencies for the selected workflow", () => {
  it("blocks translation before starting speech when a required local model is missing", () => {
    expect(serviceStatus(health, translation, true).problem).toContain("Ollama");
    expect(serviceStatus({...health, ollama_model_ready: true}, translation, true).problem).toBe("");
    expect(serviceStatus({...health, llm_model_configured: false}, translation, true).problem).toContain("LLM_MODEL");
  });

  it("leaves a plain transcript and local Chinese conversion available", () => {
    const plain = previewSteps("auto", "none", {...defaultPreferences, research: false, review: false});
    expect(serviceStatus(health, plain, true)).toMatchObject({ problem: "", usesModel: false });
    const script = previewSteps("zh-Hans", "zh-Hant", defaultPreferences, true);
    const local = serviceStatus({...health, speech_ready: false}, script, true);
    expect(local.problem).toBe("");
    expect(local.hint).toContain("AI checks");
  });

  it("only requires speech when transcribing audio", () => {
    const withoutSpeech = {...health, speech_ready: false, ollama_model_ready: true};
    expect(serviceStatus(withoutSpeech, translation, true).problem).toContain("8101");
    const embedded = previewSteps("en", "ja", defaultPreferences, true);
    expect(serviceStatus(withoutSpeech, embedded, true).problem).toBe("");
  });

  it("avoids falsely reporting custom providers as ready or requiring local Ollama", () => {
    const custom = {...health, local_ollama: false, ollama_ready: false, llm_model: "private-model"};
    for (const llm_provider of ["openai", "ollama"]) {
      const status = serviceStatus({...custom, llm_provider}, translation, true);
      expect(status.model).toBe("Configured");
      expect(status.problem).toBe("");
    }
    const summary = diagnosticSummary(custom, "1.2.3");
    expect(summary).toContain("Language model · Configured");
    expect(summary).not.toMatch(/Ollama|private-model/);
  });

  it("reports missing media tools and permits the default audio fallback without FFprobe", () => {
    const audio = ["extracting", "transcribing"];
    expect(serviceStatus({...health, ffmpeg_ready: false}, audio, true).problem).toContain("FFmpeg");
    const status = serviceStatus({...health, ffprobe_ready: false}, audio, true);
    expect(status.problem).toBe("");
    expect(status.hint).toContain("FFprobe");
  });
});

describe("service outage while generating", () => {
  it("enables service repair while disconnected without enabling retries while healthy or starting", () => {
    expect(canRetryServices(false, false, true, 1)).toBe(true);
    expect(canRetryServices(false, false, true, 0)).toBe(false);
    expect(canRetryServices(false, true, false, 0)).toBe(false);
    expect(canRetryServices(true, false, true, 2)).toBe(false);
    expect(canRetryServices(false, false, false, 0)).toBe(true);
  });

  it("preserves the last percent and offers service recovery only during a disconnect", () => {
    const progress = (pollFailures: number) => renderToStaticMarkup(createElement(Progress, {
      job: { job_id: "job_test", target_language: "ja", status: "running", stage: "translating",
        percent: 61, planned_stages: translation },
      busy: true, selected: true, preview: [], detailed: true, pollFailures, retryServices: () => {},
      times: null, elapsed: 12, startup: "",
    }));
    expect(progress(0)).not.toContain("Retry services");
    expect(progress(3)).toContain("Retry services");
    expect(progress(3)).toContain("61%");
    expect(progress(3)).toContain("Reconnecting");
  });
});

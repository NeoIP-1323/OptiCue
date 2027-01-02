import type { ServiceHealth } from "./types";

// A custom provider is checked at submission. Polling a remote server every
// four seconds would disclose app activity even without a translation job.
export function modelState(health: ServiceHealth | null) {
  if (!health) return "Unknown";
  if (health.llm_provider === "fake") return "Ready";
  if (health.llm_model_configured === false) return "Unavailable";
  if (health.local_ollama === false || health.llm_provider === "openai") return "Configured";
  return health.ollama_model_ready ? "Ready" : "Unavailable";
}

export function serviceStatus(health: ServiceHealth | null, plan: string[], languagesLoaded: boolean) {
  const speech = plan.includes("transcribing");
  const translation = plan.includes("translating");
  const usesModel = translation || plan.includes("researching") || plan.includes("double-checking");
  const model = modelState(health);
  const problem = !health?.api_ready ? "Start the subtitle API or retry services." :
    !languagesLoaded ? "Retry services to load the language list." :
    health.ffmpeg_ready === false ? "Install FFmpeg and restart OptiCue." :
    speech && !health.speech_ready ? "Start speech recognition on port 8101 or choose built-in subtitles." :
    translation && model === "Unavailable" ? (
      health.llm_model_configured === false ? "Set LLM_MODEL in .env and restart OptiCue, or choose No translation." :
      !health.ollama_ready ? "Start Ollama or choose No translation." :
      "This model isn’t in Ollama. Pick another in Advanced settings → Models, or choose No translation."
    ) : "";
  // FFprobe is optional for default audio extraction. Research and review
  // have a separate best-effort path and do not block a local conversion.
  const hint = problem || (health?.ffprobe_ready === false ? "Install FFprobe to choose tracks." :
    usesModel && model === "Unavailable" ? "AI checks may be skipped. Check your language model." : "");
  return { speech, usesModel, model, problem, hint };
}

export function canRetryServices(booting: boolean, starting: boolean, polling: boolean, failures: number) {
  return !booting && !starting && (!polling || failures > 0);
}

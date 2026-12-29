import type { Preferences } from "./preferences";
import type { JobView, LanguageOption } from "./types";

const languageKey = "ai-subtitle.languages.v1";

export function languageSelection(options: LanguageOption[], remember: boolean) {
  const fallback = {
    source: "auto",
    target: options.some(l => l.code === "zh-Hant") ? "zh-Hant" : options[0]?.code ?? "none",
  };
  if (!remember) return fallback;
  try {
    const saved = JSON.parse(localStorage.getItem(languageKey) ?? "{}");
    const available = (code: unknown) => options.some(l => l.code === code);
    if (available(saved?.source) && saved.source !== "none") fallback.source = saved.source;
    if (available(saved?.target)) fallback.target = saved.target;
  } catch { /* Ignore unavailable storage and damaged old preferences. */ }
  return fallback;
}

export function rememberSelection(remember: boolean, source: string, target: string) {
  try {
    if (remember) localStorage.setItem(languageKey, JSON.stringify({ source, target }));
    else localStorage.removeItem(languageKey);
  } catch { /* Language selection remains available for this session. */ }
}

export function generationOptions(prefs: Preferences, embedded = false) {
  return {
    audioPreprocessing: !embedded && prefs.audioPreprocessing,
    researchEnabled: prefs.research,
    reviewMode: prefs.review ? prefs.depth : "off",
    releaseModels: prefs.releaseModels,
  } as const;
}

// Preview the plan until the job is created. The server owns the final list
// after filename parsing and automatic speech-language detection.
export function previewSteps(source: string, target: string, prefs: Preferences, embedded = false) {
  const chinese = ["zh", "zh-Hans", "zh-Hant"];
  const convert = chinese.includes(source) && (target === "zh-Hans" || target === "zh-Hant") && source !== target;
  const translate = target !== "none" && source !== target
    && !(chinese.includes(source) && chinese.includes(target));
  const steps = embedded ? ["reading-subtitles"] : ["extracting"];
  if (!embedded) {
    if (prefs.audioPreprocessing) steps.push("preprocessing");
    steps.push("transcribing");
  }
  if (prefs.research) steps.push("researching");
  if (convert) steps.push("converting-script");
  else if (translate) {
    steps.push("translating");
    if (prefs.research) steps.push("verifying-names");
  }
  if (prefs.review) steps.push("double-checking");
  return steps;
}

export function notificationEvent(job: Pick<JobView, "status" | "needs_review">, prefs: Preferences) {
  if (job.status === "failed") return prefs.notifyFailed ? "failed" : null;
  if (job.status !== "done") return null;
  if (job.needs_review && prefs.notifyReview) return "review";
  return prefs.notifyDone ? "done" : null;
}

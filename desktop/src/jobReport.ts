import type { JobView, QualityCheck, SpeechInfo } from "./types";

export function speechInfo(job: JobView): SpeechInfo {
  return { ...job.quality?.speech, ...job.speech_info };
}

export function preprocessingLabel(job: JobView): string {
  if (job.subtitle_stream != null || job.quality?.subtitle_track) return "Skipped";
  if (job.audio_preprocessing == null) return "Unknown";
  if (!job.audio_preprocessing) return "Off";
  return speechInfo(job).audio_mix === "dialogue" ? "On · Dialogue mix" : "On";
}

export function spokenLabel(job: JobView, label?: string) {
  const speech = speechInfo(job);
  const name = label || job.spoken_language || speech.inferred_language || speech.detected_language;
  if (job.subtitle_stream != null) {
    const language = job.quality?.subtitle_track?.language_name || name;
    return language && language !== "Original" ? language + " (built-in subtitles)" : "Built-in subtitles";
  }
  switch (speech.language_source) {
    case "mixed": return "Multiple languages detected";
    case "unknown": return "Spoken language unknown";
    case "requested": return (name || job.requested_spoken_language) + " (selected)";
    case "detected": return name + " (detected)";
    case "inferred": return name + " (inferred from text)";
    default: return name || "";
  }
}

export function needsReview(job: JobView) {
  return Boolean(job.needs_review || job.quality?.needs_review || job.quality?.signal
    || speechInfo(job).warnings?.length || job.quality?.checks?.some(c =>
      c.unresolved_ids?.length || c.coverage?.unresolved_ids?.length ||
      (typeof c.signal === "object" && c.signal?.unresolved_ids?.length) ||
      (c.check === "final_coverage" && c.issues?.length)));
}

// Different checks report different units. Never add words, names and lines
// together or present a focused review as covering the entire transcript.
export function checkSummary(check: QualityCheck) {
  const signal = typeof check.signal === "object" ? check.signal : undefined;
  const coverage = check.coverage ?? signal;
  const ids = check.unresolved_ids ?? coverage?.unresolved_ids ?? [];
  let label: string;
  let value = "";
  switch (check.check) {
    case "translation_coverage": label = "Translation"; break;
    case "script_conversion": label = "Chinese script conversion · OpenCC"; break;
    case "finished_subtitle_source_review": label = "Source comparison"; break;
    case "focused_subtitle_review": label = "Focused review"; break;
    case "whole_subtitle_sense_fix": label = "Full review"; break;
    case "name_coverage":
      label = "Name verification";
      if (signal?.verified !== undefined && signal.identified !== undefined)
        value = signal.verified + " of " + signal.identified + " verified";
      if (signal?.unresolved) value += " · " + signal.unresolved + " unresolved";
      if (signal?.failed_batches) value += " · Failed batches " + signal.failed_batches;
      if (signal?.searches !== undefined) value += " · Searches " + signal.searches;
      if (signal?.cache_hits !== undefined) value += " · Cache hits " + signal.cache_hits;
      break;
    case "name_lookup":
      if (!check.after) return null;
      label = "Name verification";
      value = "Lookup failed";
      break;
    case "background_research":
      label = "Background research";
      value = check.outcome?.replaceAll("_", " ") ?? "";
      break;
    case "empty_transcription":
      if (!check.after && !check.retried) return null;
      label = "Speech recognition";
      value = [check.retried && "Retried once", check.after && "Check speech timing"].filter(Boolean).join(" · ");
      break;
    case "final_coverage":
      if (signal?.timing_source === "embedded") {
        label = "Subtitle timing";
        value = "Built-in track";
        break;
      }
      label = "Speech alignment";
      if (signal?.words !== undefined && signal.unassigned !== undefined)
        value = (signal.words - signal.unassigned) + " of " + signal.words + " speech tokens assigned";
      break;
    default: return null;
  }
  if (coverage?.completed !== undefined && coverage.requested !== undefined) {
    value = coverage.completed + " of " + coverage.requested + " requested lines completed";
    if (signal?.total_cues !== undefined && signal.total_cues !== coverage.requested)
      value += " · " + signal.total_cues + " lines total";
  }
  if (!value && !ids.length) return null;
  return { label, value, ids, warning: Boolean(ids.length || check.after) };
}

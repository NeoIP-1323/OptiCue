export interface ServiceHealth {
  ollama_ready: boolean;
  ollama_model_ready: boolean;
  llm_provider?: string | null;
  llm_model?: string | null;
  llm_model_configured?: boolean | null;
  local_ollama?: boolean | null;
  ffmpeg_ready?: boolean | null;
  ffprobe_ready?: boolean | null;
  speech_ready: boolean;
  api_ready: boolean;
  all_ready: boolean;
  project_root: string;
}

export interface StartupProgressEvent {
  step: string;
  message: string;
}

export interface MediaFileInfo {
  path: string;
  name: string;
  stem: string;
  extension: string;
  size_bytes: number;
}

export interface LanguageOption {
  code: string;
  name: string;
}

export interface SubtitleTrack {
  index: number;
  codec: string;
  language: string | null;
  language_name: string | null;
  title: string | null;
  default: boolean;
  forced: boolean;
  hearing_impaired: boolean;
  supported: boolean;
}

export interface AudioTrack {
  index: number;
  language: string | null;
  language_name: string | null;
  title: string | null;
  default: boolean;
  commentary: boolean;
  channels: number | null;
  channel_layout: string | null;
  codec: string;
}

export interface SubtitleTracks {
  audio_tracks?: AudioTrack[];
  tracks: SubtitleTrack[];
  fingerprint: string;
}

export interface JobDownloads {
  original_srt?: string | null;
  original_vtt?: string | null;
  translated_srt?: string | null;
  translated_vtt?: string | null;
  bilingual_srt?: string | null;
  bilingual_vtt?: string | null;
}

export interface SpeechInfo {
  hint_ignored?: boolean;
  audio_mix?: string;
  language_source?: string;
  inferred_language?: string | null;
  detected_language?: string | null;
  model?: string | null;
  aligner?: string | null;
  chunks?: number;
  reused_chunks?: number;
  warnings?: string[];
  duration?: number;
  width?: number;
  height?: number;
}

interface Coverage {
  requested?: number;
  completed?: number;
  unresolved_ids?: number[];
  total_cues?: number;
  identified?: number;
  verified?: number;
  unresolved?: number;
  failed_batches?: number;
  searches?: number;
  cache_hits?: number;
  words?: number;
  unassigned?: number;
  timing_source?: string;
}

export interface QualityIssue {
  cue_id: number;
  reason: string;
  start?: number;
  end?: number;
  track?: string;
}

export interface QualityCheck {
  check: string;
  signal?: Coverage | number;
  coverage?: Coverage;
  after?: number | Record<string, number>;
  unresolved_ids?: number[];
  issues?: QualityIssue[];
  resolved?: QualityIssue[];
  corrected_ids?: number[];
  outcome?: string;
  retried?: boolean;
}

interface JobQuality {
  cue_count?: number;
  signal?: number;
  needs_review?: boolean;
  speech?: SpeechInfo;
  subtitle_track?: SubtitleTrack | null;
  media?: { width?: number | null; height?: number | null; duration?: number };
  retries?: number;
  checks?: QualityCheck[];
  stage_seconds?: Record<string, number>;
  checkpoints_reused?: number;
  checkpoint_storage_ok?: boolean;
  research_outcome?: string;
}

export interface JobView {
  job_id: string;
  original_filename?: string;
  can_retry?: boolean;
  attempt_at?: string;
  status: "queued" | "running" | "done" | "failed" | string;
  stage: string;
  stage_label?: string;
  percent: number;
  failed_stage?: string | null;
  error?: string | null;
  title?: string | null;
  target_language: string;
  spoken_language?: string | null;
  speech_info?: SpeechInfo | null;
  subtitle_stream?: number | null;
  audio_stream?: number | null;
  audio_position?: number | null;
  audio_track_count?: number | null;
  audio_fingerprint?: string | null;
  work_progress?: { completed: number; total: number; unit: string; retries: number } | null;
  language_model?: string | null;
  requested_spoken_language?: string;
  planned_stages: string[];
  research_ran?: boolean;
  audio_preprocessing?: boolean;
  research_enabled?: boolean;
  review_mode?: "focused" | "full" | "off";
  research_summary?: string | null;
  stage_detail?: string | null;
  research_status?: string | null;
  translation_made?: boolean;
  translation_skip_reason?: string | null;
  needs_review?: boolean;
  quality?: JobQuality | null;
  downloads?: JobDownloads;
  created_at?: string;
  updated_at?: string;
}

export interface PollJobResponse {
  http_status: number;
  job: JobView | null;
  error: string | null;
}

export interface CueItem {
  id: number;
  // Split lines keep the generated ID for word alignment and single-line AI suggestions.
  source_id?: number;
  words?: { text: string; start: number; end: number; timing?: string }[];
  start: number;
  end: number;
  original_text: string;
  corrected_text?: string | null;
  translated_text?: string | null;
}

export interface CorrectionItem {
  cue_id?: number | null;
  kind: string;
  original?: string | null;
  corrected?: string | null;
  reason?: string | null;
  support_entry?: string | null;
  pass_no?: number;
}

export interface BackgroundDoc {
  job_id?: string;
  status?: string;
  title?: string;
  series?: string | null;
  characters?: string[];
  places?: string[];
  terms?: string[];
  lore?: string | null;
  world?: string | null;
  source?: string | null;
  skip_reason?: string | null;
}

export interface JobInsights {
  cues: CueItem[];
  background: BackgroundDoc | null;
  corrections: {
    grammar_changes?: CorrectionItem[];
    grammar_flags?: CorrectionItem[];
    translation_flags?: CorrectionItem[];
  } | null;
}

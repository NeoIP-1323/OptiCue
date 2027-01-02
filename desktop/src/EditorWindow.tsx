import { useEffect, useMemo, useRef, useState } from "react";
import { convertFileSrc, invoke } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { SubtitleEditor } from "./SubtitleEditor";
import { WindowBar } from "./WindowBar";
import { commitEdits, type Proposal } from "./assistant";
import { changeStyle, readStyles, writeStyles, type TrackStyles } from "./captionStyles";
import { applyDraft, lastSplit, readDraft, setDraftText, splitLine, undoSplit, writeDraft, type Draft, type TrackChoice, type Version } from "./drafts";
import type { SplitProposal } from "./splitTiming";
import { languageLabel, saveSubtitles, type Format } from "./subtitleFiles";
import { parseSubtitleFile, type ImportedTrack, type SubtitleFile } from "./subtitleImport";
import type { CueItem, JobInsights, JobView, LanguageOption, MediaFileInfo, PollJobResponse } from "./types";

interface EditorData {
  job: JobView;
  media: MediaFileInfo;
  cues: CueItem[];
  languages: LanguageOption[];
  imported?: ImportedTrack;
}

async function loadEditor(jobId: string): Promise<EditorData> {
  if (jobId.startsWith("import_")) {
    // The native window owns a snapshot of the chosen file. Manual editing
    // works offline, without a generation job or a running subtitle service.
    const [media, file] = await Promise.all([
      invoke<MediaFileInfo>("editor_media"),
      invoke<SubtitleFile>("editor_subtitle"),
    ]);
    const imported = parseSubtitleFile(file);
    return {
      media, imported, cues: imported.cues, languages: [],
      job: { job_id: jobId, status: "done", stage: "done", percent: 100, target_language: "none", planned_stages: [] },
    };
  }
  const [media, result, details, languages] = await Promise.all([
    invoke<MediaFileInfo>("editor_media"),
    invoke<PollJobResponse>("poll_subtitle_job", { jobId }),
    invoke<JobInsights>("fetch_job_insights", { jobId, includeWords: true }),
    invoke<{ languages: LanguageOption[] }>("fetch_languages").catch(() => ({ languages: [] })),
  ]);
  if (!result.job || result.job.status !== "done") throw new Error(result.error || "Job is not ready.");
  if (!details.cues.length) throw new Error("No subtitle lines are available for this job.");
  return { job: result.job, media, cues: details.cues, languages: languages.languages };
}

export function EditorWindow({ jobId }: { jobId: string }) {
  const [attempt, setAttempt] = useState(0);
  const [data, setData] = useState<EditorData | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [draft, setDraft] = useState(() => readDraft(jobId));
  const current = useRef(draft);
  const [unsaved, setUnsaved] = useState(false);
  const [styles, setStyles] = useState(() => readStyles(jobId));
  const [styleUnsaved, setStyleUnsaved] = useState(false);
  const [track, setTrack] = useState<TrackChoice | null>(null);
  const [editFocus, setEditFocus] = useState<Version>("translated");
  const [lastAI, setLastAI] = useState<Record<Version, Proposal[]>>({ original: [], translated: [] });
  const trackChoice: TrackChoice = track ?? (data?.job.translation_made ? "translated" : "original");
  const version: Version = trackChoice === "bilingual" ? editFocus : trackChoice;
  const cues = useMemo(() => applyDraft(data?.cues ?? [], draft, version), [data, draft, version]);
  const originals = useMemo(() => applyDraft(data?.cues ?? [], draft, version, false), [data, draft, version]);
  const last = useMemo(() => lastSplit(draft, version), [draft, version]);
  useEffect(() => {
    let cancelled = false;
    setError("");
    loadEditor(jobId).then(result => {
      if (cancelled) return;
      if (result.imported) {
        setStyles(readStyles(jobId, result.imported.styles));
        setNotice(result.imported.warning ?? "");
      }
      setData(result);
    }).catch(reason => {
      if (!cancelled) setError(String(reason));
    });
    return () => { cancelled = true; };
  }, [jobId, attempt]);

  const close = () => { void getCurrentWindow().close(); };
  if (!data) return (
    <main className="subtitle-editor">
      <WindowBar className="se-header"><h1>Preview &amp; Edit</h1></WindowBar>
      <div className="editor-loading" role="status">
        <h2>{error || "Opening preview…"}</h2>
        {error && !jobId.startsWith("import_")
          && <button className="app-button" onClick={() => setAttempt(n => n+1)}>Retry</button>}
        <button className="app-button" onClick={close}>
          {jobId.startsWith("import_") ? "Back to file selection" : "Back to subtitle files"}
        </button>
      </div>
    </main>
  );
  const { job, media, languages, imported } = data;
  const store = (next: Draft) => {
    current.current = next;
    setDraft(next);
    setNotice("");
    try {
      writeDraft(jobId, next);
      setUnsaved(false);
    } catch {
      setUnsaved(true);
    }
  };
  const change = (id: number, version: Version, text: string) => {
    const base = originals.find(c => c.id === id);
    if (base) store(setDraftText(current.current, base, version, text));
  };
  const commitAI = (changes: Proposal[], undo: boolean) => {
    const result = commitEdits(data.cues, current.current, version, changes, undo);
    if (result.applied.length) store(result.draft);
    if (undo || result.applied.length) {
      setLastAI(previous => ({ ...previous, [version]: undo ? [] : result.applied }));
    }
    return result.applied.length;
  };
  const styleChange = (version: Version, track: TrackStyles, aspectRatio?: number) => {
    const next = { ...styles, [version]: track, aspectRatio: aspectRatio ?? styles.aspectRatio };
    setStyles(next);
    setNotice("");
    try {
      writeStyles(jobId, next, imported?.styles);
      setStyleUnsaved(false);
    } catch {
      setStyleUnsaved(true);
    }
  };
  const download = async (exportTrack: TrackChoice, format: Format, aspectRatio?: number) => {
    try {
      const path = await saveSubtitles(job, media, exportTrack, format, data.cues, current.current,
        { ...styles, aspectRatio: aspectRatio ?? styles.aspectRatio }, imported?.name);
      if (path) setNotice(`Saved to ${path}`);
    } catch (reason) {
      setNotice(String(reason));
    }
  };
  const split = (line: CueItem, proposal: SplitProposal) => {
    try {
      const result = splitLine(data.cues, current.current, line, version, proposal);
      const track = styles[version];
      const override = track.lines[line.id];
      if (override) styleChange(version, changeStyle(track, result.id, override));
      store(result.draft);
      return true;
    } catch (reason) {
      setNotice(String(reason));
      return false;
    }
  };
  const undo = () => {
    if (!last) return;
    if (styles[version].lines[last.id]) styleChange(version, changeStyle(styles[version], last.id, null));
    store(undoSplit(data.cues, current.current, version));
  };
  return <SubtitleEditor
    jobId={jobId} checks={job.quality?.checks}
    filename={imported ? imported.name + " · " + media.name : media.name}
    importedFormat={imported?.format}
    mediaUrl={convertFileSrc(jobId, "preview")}
    audioSelection={job.audio_stream == null ? undefined : {
      position: job.audio_position ?? -1, count: job.audio_track_count ?? 0,
    }}
    cues={cues} originalCues={originals}
    assistant={{ draft, commit: commitAI, undo: lastAI[version] }}
    version={version}
    trackChoice={trackChoice}
    onTrackChoice={next => {
      setTrack(next);
      if (next !== "bilingual") setEditFocus(next);
      setNotice("");
    }}
    onVersion={next => {
      if (trackChoice === "bilingual") setEditFocus(next);
      else setTrack(next);
      setNotice("");
    }}
    onSplit={split} onUndo={undo} undoIndex={last ? cues.findIndex(c => c.id === last.left) : -1}
    translated={Boolean(job.translation_made)}
    sourceLabel={imported ? "Imported " + imported.format.toUpperCase()
      : languageLabel(job.spoken_language || job.requested_spoken_language, languages)}
    targetLabel={languageLabel(job.target_language, languages)}
    styles={styles} onStyleChange={styleChange}
    onChange={change} onClose={close} onExport={download}
    notice={unsaved || styleUnsaved
      ? "Local storage failed. Export from this window before closing. " + notice : notice}
  />;
}

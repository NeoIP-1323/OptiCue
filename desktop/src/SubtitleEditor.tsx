import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft, AudioLines, Check, ChevronLeft, ChevronRight, Download, History, Pause, Play, Repeat1, RotateCcw,
  Scissors, Search, SkipBack, SkipForward, Sparkles, Undo2, VideoOff, Volume2, VolumeX,
} from "lucide-react";
import { AssistantPanel, type AssistantEdits } from "./AssistantPanel";
import { WindowBar } from "./WindowBar";
import { Caption, CaptionPanel } from "./CaptionPanel";
import { hasStyle, styleFor, type JobStyles, type TrackStyles } from "./captionStyles";
import { cueText, type TrackChoice, type Version } from "./drafts";
import { formatTimestamp } from "./logic";
import { selectNativeAudio, syncPreviewAudio, type AudioSelection } from "./previewAudio";
import { splitProposal, type SplitProposal } from "./splitTiming";
import { usePreferences } from "./preferences";
import type { Format } from "./subtitleFiles";
import type { CueItem, QualityCheck } from "./types";
import { readReviewed, reviewItems, reviewNeighbour, reviewRows, sourceId, writeReviewed } from "./reviewQueue";
import "./editor.css";

interface EditorProps {
  jobId: string;
  checks?: QualityCheck[];
  filename: string;
  importedFormat?: Format;
  mediaUrl: string;
  audioSelection?: AudioSelection;
  cues: CueItem[];
  originalCues: CueItem[];
  assistant: AssistantEdits;
  translated: boolean;
  sourceLabel: string;
  targetLabel: string;
  onChange: (id: number, version: Version, text: string) => void;
  onClose: () => void;
  version: Version;
  onVersion: (version: Version) => void;
  trackChoice?: TrackChoice;
  onTrackChoice?: (track: TrackChoice) => void;
  styles: JobStyles;
  onStyleChange: (version: Version, track: TrackStyles, aspectRatio?: number) => void;
  onExport: (version: TrackChoice, format: Format, aspectRatio?: number) => void;
  onSplit: (line: CueItem, proposal: SplitProposal) => boolean;
  onUndo: () => void;
  undoIndex: number;
  notice: string;
}

function clock(seconds: number, precise = false) {
  const stamp = formatTimestamp(seconds).replace(",", ".").replace(/^00:/, "");
  return precise ? stamp : stamp.split(".")[0];
}

// Cues arrive in time order. Keep the previous line selectable through a silent gap,
// but only draw its text on the video while inside its actual timing interval.
function lineBefore(cues: CueItem[], time: number) {
  let lo = 0, hi = cues.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (cues[mid].start <= time) lo = mid + 1;
    else hi = mid;
  }
  return Math.max(0, lo - 1);
}

type ListProps = Pick<EditorProps, "jobId" | "checks" | "cues" | "translated" | "sourceLabel" | "targetLabel"> & {
  hidden: boolean;
  selected: number;
  active: number;
  changed: Set<number>;
  jump: (index: number) => void;
  inspect: (index: number) => void;
};

// Keep long transcripts out of the playback clock's render path.
export const CueList = memo(function CueList({
  cues, selected, active, translated, sourceLabel, targetLabel, changed, jump, hidden, jobId, checks, inspect,
}: ListProps) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"all" | "pending" | "reviewed">("all");
  const [marks, setMarks] = useState(() => readReviewed(jobId));
  const [storageError, setStorageError] = useState(false);
  const items = useMemo(() => reviewItems(checks), [checks]);
  const rows = useMemo(() => reviewRows(cues, items, marks), [cues, items, marks]);
  const indices = filter === "all" ? [] : rows[filter];
  const currentId = cues[selected] && sourceId(cues[selected]);
  const canMark = filter !== "all" && items.has(currentId) && marks.has(currentId) === (filter === "reviewed");
  const previous = reviewNeighbour(cues, indices, selected, -1);
  const next = reviewNeighbour(cues, indices, selected, 1);
  function choose(value: typeof filter) {
    setFilter(value);
    if (value !== "all" && rows[value].length) inspect(rows[value][0]);
  }
  function toggleReview() {
    if (!canMark) return;
    const updated = new Set(marks);
    if (filter === "reviewed") updated.delete(currentId);
    else updated.add(currentId);
    setMarks(updated);
    try {
      writeReviewed(jobId, updated);
      setStorageError(false);
    } catch { setStorageError(true); }
    if (next !== undefined) inspect(next);
    else if (filter === "reviewed") setFilter("pending");
  }
  const current = useRef<HTMLButtonElement>(null);
  const results = useMemo(() => {
    const term = query.trim().toLowerCase();
    return cues.map((cue, index) => ({ cue, index, id: sourceId(cue) })).filter(({ cue, index, id }) => {
      if (filter !== "all") return items.has(id) && marks.has(id) === (filter === "reviewed");
      return !term || String(index + 1) === term || cueText(cue, "original").toLowerCase().includes(term)
        || (translated && cueText(cue, "translated").toLowerCase().includes(term));
    });
  }, [cues, query, translated, filter, items, marks]);

  useEffect(() => {
    if (!hidden) current.current?.scrollIntoView({ block: "nearest" });
  }, [selected, query, hidden, filter, marks]);

  return (
    <section className="se-lines" aria-label="Subtitle lines" hidden={hidden}>
      <div className="se-list-header">
        <div className="se-between">
          <p>{sourceLabel}{translated && ` · ${targetLabel}`}</p>
          <span>{filter === "all" && query && `${results.length} / `}{cues.length} lines</span>
        </div>
        {!!items.size && <div className="se-options se-review-filter" role="group" aria-label="Filter subtitle lines">
          <button aria-pressed={filter === "all"} onClick={() => choose("all")}>All</button>
          <button aria-pressed={filter === "pending"} onClick={() => choose("pending")}>
            Needs review <strong>{rows.pending.length}</strong>
          </button>
          {!!rows.reviewed.length && <button aria-pressed={filter === "reviewed"} onClick={() => choose("reviewed")}>
            Reviewed <strong>{rows.reviewed.length}</strong>
          </button>}
        </div>}
        {filter === "all" ? <label className="se-search">
          <Search size={15} />
          <input type="search" placeholder="Text or line number" aria-label="Search subtitles"
            value={query} onChange={(event) => setQuery(event.target.value)} />
        </label> : !!indices.length && <div className="se-review-actions">
          <button title="Previous issue" aria-label="Previous issue" disabled={previous === undefined}
            onClick={() => inspect(previous)}><ChevronLeft/></button>
          <button className="se-review-mark" disabled={!canMark} onClick={toggleReview}>
            {filter === "pending" ? <><Check/>{cues[selected]?.source_id ? "Review all parts" : "Mark reviewed"}</>
              : <><Undo2/>Reopen issue</>}
          </button>
          <button title="Next issue" aria-label="Next issue" disabled={next === undefined}
            onClick={() => inspect(next)}><ChevronRight/></button>
        </div>}
        {storageError && <p className="se-review-error" role="alert">Review marks could not be saved on this PC.</p>}
      </div>
      <div className="se-scroll">
        {!results.length && <p className="se-empty" role="status">
          {filter === "pending" ? "All flagged lines reviewed." : "No matching subtitles"}</p>}
        {results.map(({ cue, index, id }) => (
          <button key={cue.id} ref={selected === index ? current : null}
            className="se-row" aria-pressed={selected === index}
            onClick={() => filter === "all" ? jump(index) : inspect(index)}>
            <span className="se-row-meta">
              <span>#{index + 1} · {clock(cue.start, true)}</span>
              {changed.has(cue.id) && <span>Edited</span>}
              {items.has(id) && <span className={marks.has(id) ? "se-reviewed" : "se-flag"}>
                {marks.has(id) ? "Reviewed" : "Review"}
              </span>}
              {active === index && <strong>On screen</strong>}
            </span>
            <span className={translated ? "se-source" : "se-subtitle"} dir="auto">{cueText(cue, "original")}</span>
            {translated && <span className="se-subtitle" dir="auto">{cueText(cue, "translated")}</span>}
            {(filter !== "all" || selected === index) && items.get(id)?.map((issue, n) =>
              <span key={n} className={marks.has(id) ? "se-reviewed" : "se-flag"}>
                {translated && (issue.track === "original" ? sourceLabel + " · "
                  : issue.track === "translated" ? targetLabel + " · " : "")}{issue.reason}
              </span>)}
          </button>
        ))}
      </div>
    </section>
  );
});

export function SubtitleEditor({
  jobId, checks,
  filename, importedFormat, mediaUrl, audioSelection, cues, originalCues, assistant, translated, sourceLabel, targetLabel,
  onChange, onClose, onExport, notice, styles, onStyleChange, version, onVersion, trackChoice, onTrackChoice, onSplit, onUndo, undoIndex,
}: EditorProps) {
  const video = useRef<HTMLVideoElement>(null);
  const sound = useRef<HTMLAudioElement>(null);
  const [audioMode, setAudioMode] = useState<"pending" | "native" | "dialogue" | "wav-only">("pending");
  const [audioFailed, setAudioFailed] = useState(false);
  const dialogueUrl = mediaUrl + "/audio";
  const separateAudio = audioMode === "dialogue" && !audioFailed;
  const suppressOriginal = !!audioSelection && audioMode !== "native" && audioMode !== "wav-only";
  useEffect(() => {
    if (separateAudio && sound.current && video.current) {
      return syncPreviewAudio(video.current, sound.current, () => setAudioFailed(true));
    }
  }, [separateAudio, dialogueUrl]);
  const [panel, setPanel] = useState<"lines" | "style" | "assistant">("lines");
  const [assisting, setAssisting] = useState(false);
  const assistantTime = useCallback(() => video.current?.currentTime ?? 0, []);
  const [single, setSingle] = useState(false);
  const [ratio, setRatio] = useState<number>();
  const [wrap, setWrap] = useState("");
  const activeTrackChoice: TrackChoice = translated ? (trackChoice ?? version) : "original";
  const bilingual = translated && activeTrackChoice === "bilingual";
  const track = styles[version];
  const styled = useMemo(
    () => bilingual ? hasStyle(styles.translated) || hasStyle(styles.original) : hasStyle(track),
    [bilingual, styles.original, styles.translated, track],
  );
  const [chosenFormat, setFormat] = useState<Format | null>(null);
  const preferredFormat = usePreferences().format;
  const format = chosenFormat ?? (styled ? "ass" : importedFormat ?? preferredFormat);
  const [cursor, setCursor] = useState<{ id: number; offset: number } | null>(null);
  const [review, setReview] = useState<SplitProposal | null>(null);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [audioOnly, setAudioOnly] = useState(false);
  const [mediaFailed, setMediaFailed] = useState(false);
  const [playError, setPlayError] = useState("");
  const [loop, setLoop] = useState(false);
  // Never replace the text under the user's cursor when the video advances.
  const [pinned, setPinned] = useState<number | null>(null);
  const playhead = lineBefore(cues, time);
  const visible = cues[playhead];
  const selected = pinned ?? playhead;
  const line = cues[selected];
  const initial = originalCues[selected];
  const entry = line ? cueText(line, version) : "";
  const proposal = useMemo(() => line && cursor?.id === line.id
    ? splitProposal(entry, cursor.offset, line, version) : null, [line, cursor, version, entry]);
  const reviewing = review && proposal && review.before === proposal.before && review.after === proposal.after;
  const unavailable = !mediaUrl || mediaFailed;
  const ready = !unavailable && duration > 0;
  const active = ready && visible && time >= visible.start && time < visible.end ? playhead : -1;
  const preview = panel === "style" && !playing ? line : active === -1 ? null : visible;
  const loopStart = loop ? line?.start : undefined;
  const loopEnd = loop ? line?.end : undefined;
  const changes = useMemo(() => {
    const ids = new Set<number>();
    cues.forEach((cue, i) => {
      const base = originalCues[i];
      if (base && (cue.source_id !== undefined || cueText(cue, version) !== cueText(base, version))) ids.add(cue.id);
    });
    return ids;
  }, [cues, originalCues, version]);

  const seek = useCallback((seconds: number) => {
    const next = ready ? Math.min(duration, seconds) : seconds;
    if (video.current && ready) video.current.currentTime = next;
    setTime(next);
  }, [duration, ready]);

  const jump = useCallback((index: number) => {
    const cue = cues[index];
    if (!cue) return;
    setCursor(null);
    setReview(null);
    setPinned(loop || !ready || cue.start >= duration ? index : null);
    seek(cue.start);
  }, [cues, duration, loop, ready, seek]);
  const inspectChange = useCallback((index: number) => {
    video.current?.pause();
    jump(index);
  }, [jump]);

  // WebView2 can deliver timeupdate several hundred milliseconds apart.
  // Use the actual media clock for short lines and precise loops during playback.
  useEffect(() => {
    const player = video.current;
    if (!player || !playing) return;
    let frame: number;
    const update = () => {
      if (loopStart != null && loopEnd != null && !player.seeking && player.currentTime >= loopEnd) {
        player.currentTime = loopStart;
      }
      setTime(player.currentTime);
      frame = requestAnimationFrame(update);
    };
    frame = requestAnimationFrame(update);
    return () => cancelAnimationFrame(frame);
  }, [playing, loopStart, loopEnd]);

  function play() {
    setPlayError("");
    void video.current?.play().catch((error: Error) => {
      if (error.name !== "AbortError") setPlayError("Could not start playback. Try again or continue editing the text.");
    });
  }

  function togglePlayback() {
    if (playing) video.current?.pause();
    else {
      if (!loop) setPinned(null);
      play();
    }
  }

  function replay() {
    if (!line) return;
    jump(selected);
    play();
  }

  function toggleLoop() {
    setLoop(!loop);
    setPinned(loop ? null : selected);
    if (!loop && selected !== active) seek(line.start);
  }

  const windowStart = Math.max(0, Math.min(selected - 3, cues.length - 7));
  const canReplay = ready && line && line.start < duration && line.end > line.start;
  function pauseOnLine() {
    video.current?.pause();
    setPinned(selected);
    if (canReplay && selected !== active) seek(line.start);
  }
  function changeTrack(next: TrackChoice) {
    video.current?.pause();
    if (pinned !== null && line) seek(line.start);
    setPinned(null);
    setLoop(false);
    setCursor(null);
    setReview(null);
    setFormat(null);
    if (onTrackChoice) onTrackChoice(next);
    else onVersion(next === "bilingual" ? "translated" : next);
  }
  function switchBilingualEdit(next: Version) {
    if (next === version) return;
    video.current?.pause();
    setCursor(null);
    setReview(null);
    onVersion(next);
  }
  function finishCut(index: number, seconds: number) {
    setReview(null);
    setCursor(null);
    setPinned(index);
    seek(seconds);
  }
  function requestSplit() {
    if (!proposal) return;
    video.current?.pause();
    setPinned(selected);
    if (proposal.timing === "estimate" && !reviewing) {
      setReview(proposal);
      return;
    }
    const cut = reviewing ? review : proposal;
    if (onSplit(line, cut)) finishCut(selected + 1, cut.time);
  }
  function rememberCaret(input: HTMLTextAreaElement) {
    const offset = input.selectionStart === input.selectionEnd ? input.selectionStart : -1;
    setCursor({ id: line.id, offset });
    setReview(null);
  }
  return (
    <main className="subtitle-editor">
      <WindowBar className="se-header">
        <button className="se-back" onClick={onClose}><ArrowLeft /> {importedFormat ? "Back" : "Subtitle files"}</button>
        <h1 title={filename}>{filename}</h1>
        <div className="se-exports">
          {translated && (
            <select aria-label="Subtitle track" value={activeTrackChoice} disabled={assisting}
              onChange={event => changeTrack(event.target.value as TrackChoice)}>
              <option value="translated">{targetLabel}</option>
              <option value="bilingual">{targetLabel} + {sourceLabel}</option>
              <option value="original">{sourceLabel}</option>
            </select>
          )}
          <select aria-label="Subtitle format" value={format} onChange={event => setFormat(event.target.value as Format)}>
            <option value="srt">SRT</option>
            <option value="vtt">VTT</option>
            <option value="ass">ASS · Styled</option>
          </select>
          <button className="se-export" disabled={!cues.length} onClick={() => onExport(activeTrackChoice, format, ratio)}>
            <Download /> Export
          </button>
        </div>
      </WindowBar>

      <div className="se-workspace">
        <section className="se-studio" aria-label="Preview and edit">
          <div className="se-player">
            {separateAudio && <audio ref={sound} hidden muted={muted} src={dialogueUrl} preload="metadata" />}
            <button className="se-screen" onClick={togglePlayback} disabled={!ready}
              aria-label={playing ? "Pause playback" : "Start playback"}>
              <video ref={video} src={audioMode === "wav-only" ? dialogueUrl : mediaUrl || undefined}
                preload="metadata" playsInline muted={muted || suppressOriginal}
                onLoadedMetadata={event => {
                  const player = event.currentTarget;
                  if (audioSelection && audioMode === "pending") {
                    setAudioMode(selectNativeAudio(player, audioSelection) ? "native" : "dialogue");
                  }
                  setAudioOnly(player.videoWidth === 0);
                  if (player.videoWidth && player.videoHeight) setRatio(player.videoWidth / player.videoHeight);
                  setMediaFailed(false);
                  if (Number.isFinite(player.duration)) {
                    setDuration(player.duration);
                    // Ask for a frame even when the user hasn't pressed Play yet.
                    if (time > 0 || player.videoWidth > 0) player.currentTime = Math.min(time, player.duration);
                  }
                }}
                onDurationChange={event => {
                  const length = event.currentTarget.duration;
                  if (Number.isFinite(length)) setDuration(length);
                }}
                onError={() => {
                  setPlaying(false);
                  setLoop(false);
                  if (audioSelection && audioMode !== "wav-only" && !audioFailed) {
                    // A supported WAV still allows timed review of an unsupported video codec.
                    setDuration(0);
                    setAudioMode("wav-only");
                  } else setMediaFailed(true);
                }}
                onPlay={() => setPlaying(true)}
                onPause={event => { setPlaying(false); setTime(event.currentTarget.currentTime); }}
                onSeeked={event => setTime(event.currentTarget.currentTime)}
                onEnded={() => { if (loop && canReplay) replay(); }}
              />
              {(unavailable || audioOnly || !ready || playError) && (
                <span className="se-player-info">
                  {unavailable || playError ? <VideoOff /> : <AudioLines />}
                  {unavailable ? "Playback unavailable. You can still edit and export the subtitles."
                    : playError || (!ready ? "Loading media…" : "Audio preview")}
                </span>
              )}
              {preview && (bilingual
                ? <Caption
                    text={cueText(preview, "translated")}
                    style={styleFor(styles.translated, preview.id)}
                    secondaryText={cueText(preview, "original")}
                    secondaryStyle={styleFor(styles.original, preview.id)}
                    ratio={ratio}
                    onWrap={playing ? undefined : setWrap}
                  />
                : <Caption text={cueText(preview, version)} style={styleFor(track, preview.id)}
                    ratio={ratio} onWrap={playing ? undefined : setWrap}/>
              )}
            </button>
            <div className="se-controls">
              <input type="range" aria-label="Seek through media" min={0} max={duration || 1} step={0.01}
                disabled={!ready} value={ready ? Math.min(time, duration) : 0}
                style={{ backgroundSize: `${ready ? Math.min(100, time / duration * 100) : 0}% 100%` }}
                onChange={event => {
                  setLoop(false);
                  if (!reviewing) setPinned(null);
                  seek(event.target.valueAsNumber);
                }} />
              <div className="se-transport">
                <button title="Previous subtitle" aria-label="Previous subtitle" disabled={selected <= 0}
                  onClick={() => jump(selected - 1)}><SkipBack /></button>
                <button aria-label={playing ? "Pause" : "Play"} disabled={!ready} onClick={togglePlayback}>
                  {playing ? <Pause /> : <Play />}
                </button>
                <button title="Next subtitle" aria-label="Next subtitle" disabled={selected >= cues.length - 1}
                  onClick={() => jump(selected + 1)}><SkipForward /></button>
                <span className="se-clock">{clock(time)} / {ready ? clock(duration) : "--:--"}</span>
                <button className="se-volume" disabled={!ready || audioFailed}
                  aria-label={audioFailed ? "Selected audio unavailable" : muted ? "Unmute" : "Mute"}
                  title={audioSelection && audioSelection.position >= 0 ? "Audio track " + (audioSelection.position + 1) : undefined}
                  onClick={() => setMuted(!muted)}>
                  {muted || audioFailed ? <VolumeX /> : <Volume2 />}
                </button>
                <button disabled={!canReplay} title="Loop current subtitle" aria-label="Loop current subtitle" aria-pressed={loop} onClick={toggleLoop}>
                  <Repeat1 /> <span>Loop line</span>
                </button>
              </div>
            </div>
          </div>

          {line && initial ? (
            <>
              <nav className="se-clips" aria-label="Nearby subtitles">
                {cues.slice(windowStart, windowStart + 7).map((cue, offset) => (
                  <button key={cue.id} aria-pressed={selected === windowStart + offset}
                    title={cueText(cue, version)} onClick={() => jump(windowStart + offset)}>
                    {windowStart + offset + 1}
                  </button>
                ))}
              </nav>
              <div className="se-edit">
                <div className="se-between">
                  {bilingual ? (
                    <div className="se-bilingual-switch" role="group" aria-label="Edit bilingual line">
                      <button type="button" aria-pressed={version === "translated"} disabled={assisting}
                        onClick={() => switchBilingualEdit("translated")}>{targetLabel}</button>
                      <button type="button" aria-pressed={version === "original"} disabled={assisting}
                        onClick={() => switchBilingualEdit("original")}>{sourceLabel}</button>
                      <label htmlFor="se-entry">· #{selected + 1}</label>
                    </div>
                  ) : (
                    <label htmlFor="se-entry">{version === "translated" ? targetLabel : sourceLabel} · #{selected + 1}</label>
                  )}
                  <span className="se-clock">{clock(line.start, true)} – {clock(line.end, true)}</span>
                  <button className="se-restore" disabled={cueText(line, version) === cueText(initial, version)}
                    onClick={() => onChange(line.id, version, cueText(initial, version))}>
                    <History /> {line.source_id !== undefined ? "Restore line" : importedFormat ? "Restore text" : "Restore AI text"}
                  </button>
                </div>
                <textarea id="se-entry" dir="auto" rows={2} spellCheck={false} value={entry}
                  onFocus={() => {
                    setPinned(selected);
                    if (selected !== active && canReplay) seek(line.start);
                  }}
                  onSelect={event => rememberCaret(event.currentTarget)}
                  onKeyDown={event => {
                    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      requestSplit();
                    }
                  }}
                  onChange={event => {rememberCaret(event.currentTarget); onChange(line.id, version, event.target.value);}} />
                <div className="se-cut">
                  <button className="se-split" disabled={!proposal} onClick={requestSplit}
                    title="Place the cursor between words, then press Ctrl+Enter">
                    <Scissors/>{reviewing ? "Confirm split" : "Split at cursor"}
                  </button>
                  {reviewing
                    ? <button onClick={() => setReview(null)}>Cancel</button>
                    : <button disabled={undoIndex < 0} onClick={() => {
                        video.current?.pause();
                        onUndo();
                        finishCut(undoIndex, cues[undoIndex].start);
                      }}><Undo2/>Undo split</button>}
                  <span role="status">{reviewing ? "Estimated · " + clock(review.time, true)
                    : proposal ? (proposal.timing === "word" ? "Word starts at " : "Estimate · ") + clock(proposal.time, true)
                    : "Place the cursor between words"}</span>
                </div>
                {reviewing && <div className="se-cut-review">
                  <p dir="auto">{review.before} <b>│</b> {review.after}</p>
                  <div className="se-between">
                    <input type="range" aria-label="Adjust split time" min={Math.ceil(line.start * 1000 - 1e-6) + 60}
                      max={Math.floor(line.end * 1000 + 1e-6) - 60} step="1" value={Math.round(review.time * 1000)}
                      onChange={event => {
                        const seconds = event.target.valueAsNumber / 1000;
                        video.current?.pause();
                        setReview({ ...review, time: seconds }); seek(seconds);
                      }}/>
                    <button disabled={!ready || time < line.start + .06 || time > line.end - .06}
                      onClick={() => setReview({ ...review, time: Math.round(time * 1000) / 1000 })}>
                      Use playhead
                    </button>
                  </div>
                  <p>This split uses an estimate. Check the timing before you confirm.</p>
                </div>}
              </div>
            </>
          ) : <p className="se-empty">No subtitle lines to edit.</p>}
        </section>
        <aside className="se-sidebar">
          <nav aria-label="Editor panels" className="se-tabs">
            <button aria-pressed={panel === "lines"} onClick={() => setPanel("lines")}>Subtitle lines</button>
            <button aria-pressed={panel === "style"} onClick={() => { pauseOnLine(); setPanel("style"); }}>
              <span aria-hidden="true">Aa</span> Style
            </button>
            <button aria-pressed={panel === "assistant"} aria-busy={assisting}
              onClick={() => { pauseOnLine(); setPanel("assistant"); }}>
              <Sparkles aria-hidden="true"/> AI Assistant
            </button>
          </nav>
          <CueList key={jobId} jobId={jobId} checks={checks} inspect={inspectChange}
            hidden={panel !== "lines"} cues={cues} selected={selected} active={active} translated={translated}
            sourceLabel={sourceLabel} targetLabel={targetLabel} changed={changes} jump={jump} />
          {panel === "style" && line && <CaptionPanel track={track} id={line.id} number={selected + 1}
            single={single} label={version === "translated" ? targetLabel : sourceLabel}
            bilingualTracks={bilingual ? {
              active: version,
              sourceLabel,
              targetLabel,
              onSelect: switchBilingualEdit,
            } : undefined}
            onScope={value => { pauseOnLine(); setSingle(value); }}
            onChange={next => { pauseOnLine(); onStyleChange(version, next, ratio); setFormat(null); }}/>}
          <AssistantPanel key={version} {...assistant} hidden={panel !== "assistant"}
            cues={cues} version={version} language={version === "translated" ? targetLabel : sourceLabel}
            selected={selected} jump={inspectChange} busy={setAssisting} playhead={assistantTime}/>
        </aside>
      </div>
      <footer className="se-footer">
        <span role="status">{notice || (audioFailed && "Selected audio unavailable. Preview is muted.")
          || (preview && !playing && wrap)
          || (audioMode === "wav-only" && !mediaFailed && "Video unavailable. Playing the selected dialogue audio.")
          || (separateAudio && playing && "Playing the selected track’s extracted dialogue audio.") ||
          (styled && format !== "ass" ? "Choose ASS to keep your styling." : changes.size
          ? `${changes.size} edited ${changes.size === 1 ? "line" : "lines"}`
          : importedFormat ? "Imported " + importedFormat.toUpperCase() + " subtitles" : "AI-generated subtitles")}</span>
        {pinned !== null && pinned !== playhead && ready && (
          <button onClick={() => { setPinned(null); setLoop(false); }}>Follow playback</button>
        )}
        <button disabled={!canReplay} onClick={replay}><RotateCcw /> Replay line</button>
      </footer>
    </main>
  );
}

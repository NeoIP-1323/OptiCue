import { memo, useEffect, useMemo, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { ArrowDown, Play, Sparkles, Undo2 } from "lucide-react";
import {
  parseTime, requestEdits, selectLines, type Proposal, type Reply, type ReviewProgress, type ReviewResult, type Scope,
} from "./assistant";
import type { Draft, Version } from "./drafts";
import { formatTimestamp } from "./logic";
import type { CueItem } from "./types";

export interface AssistantEdits {
  draft: Draft;
  undo: Proposal[];
  commit: (changes: Proposal[], undo: boolean) => number;
}

interface Props extends AssistantEdits {
  hidden: boolean;
  cues: CueItem[];
  version: Version;
  language: string;
  selected: number;
  jump: (i: number) => void;
  busy: (active: boolean) => void;
  playhead: () => number;
}

function time(seconds: number) {
  return formatTimestamp(seconds).replace(",", ".").replace(/^00:/, "");
}
function count(n: number, singular: string) {
  return n + " " + singular + (n === 1 ? "" : "s");
}
function retryCount(n: number) {
  return n + (n === 1 ? " retry" : " retries");
}
function reviewNotice({ interruption, unchecked, skipped, retries }: ReviewResult) {
  const details = [];
  if (interruption) {
    details.push(/[.!?]$/.test(interruption) ? interruption : interruption + ".");
    details.push(count(unchecked, "line") + " unchecked.");
  }
  if (skipped.length) {
    const numbers = skipped.slice(0, 6).map(n => "#" + n).join(", ");
    details.push("Skipped " + count(skipped.length, "line") + " (" + numbers + (skipped.length > 6 ? ", …" : "") + ").");
  }
  if (retries) details.push(retryCount(retries) + " completed.");
  return details.join(" ");
}

export const AssistantPanel = memo(function AssistantPanel({
  hidden, cues, draft, version, language, selected, jump, busy, playhead, commit, undo,
}: Props) {
  const [instruction, setInstruction] = useState("");
  const [scope, setScope] = useState<Scope>("all");
  const [start, setStart] = useState("00:00.000");
  const [end, setEnd] = useState(() => time(cues[cues.length - 1]?.end ?? 0));
  const [protect, setProtect] = useState(true);
  const [automatic, setAutomatic] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [progress, setProgress] = useState<(ReviewProgress & { total: number }) | null>(null);
  const [stopping, setStopping] = useState(false);
  const run = useRef<AbortController | null>(null);
  const [review, setReview] = useState<Proposal[]>([]);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const selectedLine = scope === "selected" ? selected : 0;
  const selection = useMemo(() => selectLines(cues, draft, version, {
    scope, selected: selectedLine, start: parseTime(start), end: parseTime(end), protect,
  }), [cues, draft, version, scope, selectedLine, start, end, protect]);
  const valid = scope !== "range" || (Number.isFinite(parseTime(end)) && parseTime(end) > parseTime(start));
  const total = selection.indices.length;
  const reviewCount = review.length;

  useEffect(() => () => {
    run.current?.abort();
    run.current = null;
  }, []);

  function apply(changes: Proposal[], reverse = false) {
    const applied = commit(changes, reverse);
    const preserved = changes.length - applied;
    setError("");
    if (reverse) setNotice("");
    setMessage((reverse ? "Restored " : "Updated ") + count(applied, "line") + "."
      + (preserved ? " Kept newer edits on " + count(preserved, "line") + "." : ""));
    setReview([]);
    setAutomatic(false);
  }
  async function analyze() {
    if (run.current || !instruction.trim() || !total || !valid) return;
    const controller = new AbortController();
    run.current = controller;
    busy(true);
    setError("");
    setMessage("");
    setNotice("");
    setStopping(false);
    setProgress({ done: 0, total, changes: 0, skipped: 0, retries: 0 });
    try {
      const result = await requestEdits(
        cues, draft, version, selection.indices, instruction.trim(),
        batch => invoke<Reply>("assist_subtitles", { batch }), controller.signal,
        status => setProgress({ ...status, total }),
      );
      if (controller.signal.aborted) return;
      const { proposals, interruption, unchecked } = result;
      setNotice(reviewNotice(result));
      if (interruption) setAutomatic(false);
      if (!proposals.length) {
        setMessage(unchecked
          ? "Checked " + (total - unchecked) + " of " + count(total, "line") + ". No edits were applied."
          : "Checked " + count(total, "line") + ". No changes suggested.");
      } else if (automatic && !interruption) apply(proposals);
      else {
        setReview(proposals);
        setChecked(new Set(proposals.map(p => p.id)));
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(String(reason) + " No edits were applied.");
    } finally {
      if (run.current === controller) {
        run.current = null;
        if (controller.signal.aborted) setMessage("Cancelled. No edits were applied.");
        setProgress(null);
        busy(false);
      }
    }
  }
  return <section className="se-assistant" hidden={hidden} aria-label="AI Assistant">
    {progress ? <div className="se-assist-body">
      <div className="se-between"><strong>{stopping ? "Stopping…" : "Checking " + language}</strong>
        <span>{progress.done} / {progress.total}</span></div>
      <progress value={progress.done} max={progress.total} aria-label="Lines processed"/>
      <p role="status">{stopping
        ? "Waiting for the current batch to finish. No edits will be applied."
        : count(progress.changes, "change") + " found."
          + (progress.skipped ? " Skipped " + count(progress.skipped, "line") + "." : "")
          + (progress.retries ? " " + retryCount(progress.retries) + " completed." : "")
          + " The model may be using your GPU."}</p>
      <button className="se-assist-cancel" disabled={stopping} onClick={() => {
        run.current?.abort();
        setStopping(true);
      }}>Cancel</button>
    </div> : reviewCount > 0 ? <>
      <div className="se-between se-assist-top">
        <strong>{count(reviewCount, "suggestion")}</strong>
        <button onClick={() => setChecked(checked.size === reviewCount
          ? new Set() : new Set(review.map(p => p.id)))}>
          {checked.size === reviewCount ? "Clear selection" : "Select all"}
        </button>
      </div>
      <div className="se-assist-review">
        {notice && <p role="status">{notice}</p>}
        {review.map(p => <article key={p.id}>
          <div className="se-between">
            <label><input type="checkbox" checked={checked.has(p.id)}
              aria-label={"Apply change to line " + (p.index + 1)}
              onChange={event => {
                const next = new Set(checked);
                if (event.target.checked) next.add(p.id); else next.delete(p.id);
                setChecked(next);
              }}/>#{p.index + 1}</label>
            <button aria-label={"Jump to line " + (p.index + 1)} onClick={() => {
              const i = cues.findIndex(c => c.id === p.id);
              if (i >= 0) jump(i);
            }}><Play/>{time(p.start)}</button>
          </div>
          <div className="se-assist-before" dir="auto">{p.before}</div>
          <ArrowDown aria-hidden="true"/>
          <div className="se-assist-after" dir="auto">{p.text}</div>
          <p>{p.reason}</p>
        </article>)}
      </div>
      <div className="se-between se-assist-actions">
        <button onClick={() => setReview([])}>Discard</button>
        <button className="se-assist-main" disabled={!checked.size}
          onClick={() => apply(review.filter(p => checked.has(p.id)))}>Apply selected ({checked.size})</button>
      </div>
    </> : <div className="se-assist-body">
      <label htmlFor="se-assist-prompt">What would you like to change?</label>
      <textarea rows={4} spellCheck={false} maxLength={1200} id="se-assist-prompt" dir="auto"
        placeholder="Riku is a girl. Use 莉玖 for her name and correct her pronouns."
        value={instruction} onChange={e => { setInstruction(e.target.value); setError(""); setMessage(""); setNotice(""); }}/>
      {!instruction && <div className="se-assist-samples">
        <button onClick={() => setInstruction("Improve the wording while keeping the original meaning and tone.")}>Improve wording</button>
        <button onClick={() => setInstruction("Shorten wordy lines without changing their meaning.")}>Shorten lines</button>
      </div>}
      <label htmlFor="se-assist-scope">Apply to · {language}</label>
      <select id="se-assist-scope" value={scope} onChange={e => setScope(e.target.value as Scope)}>
        <option value="all">Entire subtitle</option>
        <option value="selected">Selected line · #{selected + 1}</option>
        <option value="range">Time range</option>
      </select>
      {scope === "range" && <>
        <div className="se-assist-times">
          {[{ label: "From", value: start, set: setStart }, { label: "To", value: end, set: setEnd }].map(field =>
            <div key={field.label}>
              <label>{field.label}<input type="text" value={field.value} onChange={e => field.set(e.target.value)}/></label>
              <button onClick={() => field.set(time(playhead()))}>Use playhead</button>
            </div>)}
        </div>
        <p>{valid ? "Includes every line overlapping this range." : "Use mm:ss or hh:mm:ss. End must be later than start."}</p>
      </>}
      <div className="se-assist-checks">
        <label><input type="checkbox" checked={protect} onChange={e => setProtect(e.target.checked)}/>Protect my edits and splits</label>
        <label><input type="checkbox" checked={automatic} onChange={e => setAutomatic(e.target.checked)}/>Apply automatically</label>
      </div>
      <p>{valid ? count(total, "line") + " to check" +
        (selection.protectedCount ? " · " + selection.protectedCount + " protected" : "") +
        (selection.skipped ? " · " + selection.skipped + " empty or too long" : "") : ""}</p>
      <button className="se-assist-main" disabled={!valid || !total || !instruction.trim()} onClick={analyze}>
        <Sparkles/>{automatic ? "Find and apply changes" : "Find improvements"}
      </button>
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {notice && <p role="status">{notice}</p>}
      {undo.length > 0 && <button className="se-assist-undo" onClick={() => apply(undo, true)}>
        <Undo2/>Undo last AI edit
      </button>}
    </div>}
  </section>;
});

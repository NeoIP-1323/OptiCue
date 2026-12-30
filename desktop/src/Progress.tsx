import { Check, Cpu, TriangleAlert, X } from "lucide-react";
import { preprocessingLabel, speechInfo, spokenLabel } from "./jobReport";
import { useReviewStatus } from "./reviewQueue";
import { buildStageSteps, formatElapsed, stageDisplayLabel } from "./logic";
import type { JobView } from "./types";

export interface PollTimes {
  received: number;
  moved: number;
  entered: number;
  stage: string;
  percent: number;
  detail?: string | null;
  work?: JobView["work_progress"];
}

export function observeJob(last: PollTimes | null, job: JobView, now: number): PollTimes {
  const changed = !last || last.stage !== job.stage;
  const work = job.work_progress;
  const workChanged = last?.work?.completed !== work?.completed || last?.work?.total !== work?.total
    || last?.work?.retries !== work?.retries;
  return {
    received: now,
    moved: changed || workChanged || last.percent !== job.percent || last.detail !== job.stage_detail ? now : last.moved,
    entered: changed ? now : last.entered,
    stage: job.stage,
    percent: job.percent,
    detail: job.stage_detail,
    work,
  };
}

const steps: Record<string, string> = {
  "reading-subtitles": "Read subtitles", extracting: "Extract audio",
  preprocessing: "Audio preprocessing", transcribing: "Transcribe", researching: "Research",
  translating: "Translate", "converting-script": "Convert script", "verifying-names": "Verify names",
  "double-checking": "Double-check",
};

interface Props {
  job: JobView | null;
  busy: boolean;
  selected: boolean;
  preview: string[];
  previewMode?: JobView["review_mode"];
  detailed: boolean;
  pollFailures: number;
  retryServices?: () => void;
  times: PollTimes | null;
  elapsed: number;
  startup: string;
}

export function Progress({job: lastJob, busy, selected, preview, previewMode, detailed, pollFailures, retryServices, times, elapsed, startup}: Props) {
  // Changing review after completion previews the next run without clearing the saved result.
  const nextRun = !busy && lastJob?.status === "done" && lastJob.review_mode != null
    && previewMode != null && lastJob.review_mode !== previewMode;
  const job = nextRun ? null : lastJob;
  const done = job?.status === "done";
  const failed = job?.status === "failed";
  const stopped = job?.status === "cancelled" && !busy;
  const queued = job?.status === "queued";
  const disconnected = busy && pollFailures > 0;
  const percent = Math.max(0, Math.min(100, job?.percent ?? 0));
  const plan = job ? buildStageSteps(job).filter(s => s.key in steps) :
    preview.map(key => ({ key, state: "upcoming" }));
  const active = plan.findIndex(s => s.state === "active");
  const now = Date.now();
  const seconds = (stamp: number) => Math.max(0, Math.floor((now - stamp) / 1000));
  const age = (stamp: number) => seconds(stamp) ? formatElapsed(seconds(stamp)) + " ago" : "Just now";
  const stalled = busy && !queued && times && seconds(times.moved) >= 300;
  const mode = job?.review_mode ?? previewMode;
  const review = mode === "focused" ? "Focused" : mode === "full" ? "Full" : mode === "off" ? "Off" : "Unknown";
  const reviewStep = mode === "focused" || mode === "full" ? review + " review" : steps["double-checking"];
  const speech = job ? speechInfo(job) : undefined;
  const work = job?.work_progress;
  const measured = work && work.total > 0 ? work : null;
  const remaining = measured && Math.max(0, measured.total - measured.completed);
  const message = [job?.stage_detail, detailed && remaining !== null && remaining + " remaining",
    detailed && work && work.retries > 0 && work.retries + (work.retries === 1 ? " retry" : " retries")]
    .filter(Boolean).join(" · ");
  const status = useReviewStatus(done ? job : null);
  const warning = done && status.attention;
  const readingTrack = (job?.stage === "uploaded" || job?.stage === "reading-subtitles")
    && job.subtitle_stream != null && !queued;
  const processor = readingTrack ? "Built-in subtitles"
    : job?.stage === "transcribing" ? speech?.model || "Speech recognition"
    : job?.stage === "extracting" ? "FFmpeg"
    : job?.stage === "converting-script" ? "OpenCC · Local conversion"
    : job?.stage === "preprocessing" ? "Speech detection"
    : job?.stage === "finalizing" ? "Timing and export"
    : job?.stage === "researching" || job?.stage === "verifying-names" ? "Research and lookup"
    : job?.stage === "translating" || job?.stage === "double-checking" ? job.language_model || "Language model" : "Waiting";
  let heading = "Generation progress";
  let detail = startup || (selected ? "Ready to start" : "Waiting for a file");
  if (nextRun) {
    heading = "Next generation";
    detail = "Previous subtitles are still available below.";
  } else if (done) {
    heading = warning ? "Subtitles ready for review" : "Subtitles ready";
    detail = `${formatElapsed(elapsed)} elapsed`;
    if (job.translation_skip_reason && job.target_language !== "none") detail += " · Translation skipped (" + job.translation_skip_reason + ")";
  } else if (stopped) {
    heading = "Generation stopped";
    detail = job.can_retry ? "Completed work is saved. An unfinished step may run again."
      : "Choose your settings and generate again.";
  } else if (failed) {
    heading = "Generation failed";
    detail = (readingTrack ? "Reading built-in subtitles" : stageDisplayLabel(job.failed_stage || job.stage))
      + " · " + formatElapsed(elapsed) + " elapsed";
  } else if (busy) {
    heading = disconnected ? "Reconnecting to the subtitle service" :
      queued ? "Waiting in queue" : job?.stage === "finalizing" ? "Saving subtitles" :
      readingTrack ? "Reading built-in subtitles" :
      !job || active < 0 ? "Starting generation" : stageDisplayLabel(job.stage);
    const stage = active >= 0 ? `Stage ${active + 1} of ${plan.length} · ` : "";
    detail = (disconnected ? "Last reported · " : "") + stage + formatElapsed(elapsed) + " elapsed";
    if (job && spokenLabel(job)) detail += " · " + spokenLabel(job);
  }
  const hint = disconnected ? `Retrying automatically (attempt ${pollFailures}). The job may still be running.` :
    stalled ? "The API is responding, but progress hasn't changed for at least 5 minutes. A model may still be processing." :
    queued ? "Your file will start when the current job finishes." :
    "Local processing can slow down other apps using your GPU.";
  return <section className={`generation${done ? " done" : failed ? " failed" : ""}`} aria-label="Generation progress">
    <div className="progress-body">
      <div className="progress-head">
        <div><h2 role="status" className={warning ? "review-note" : ""}>
          {warning && <TriangleAlert aria-hidden="true"/>}{heading}</h2><div className="progress-status">{detail}</div></div>
        <strong>{Number(percent.toFixed(1))}%</strong>
      </div>
      {busy && message && <p className="progress-message">{message}</p>}
      {done && detailed && job?.research_enabled && job.research_summary &&
        <p className="progress-message">{job.research_summary}</p>}
      <div className="progress-track" role="progressbar" aria-label="Overall generation progress"
        aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
        <div style={{width: percent + "%"}}/>
      </div>
      {!stopped && <ol className="generation-steps">
        {plan.map((step, index) => <li key={step.key} className={step.state}
          aria-current={step.state === "active" ? "step" : undefined}>
          <span>{step.state === "completed" ? <Check/> : step.state === "failed" ? <X/> : index+1}</span>
          {step.key === "double-checking" ? reviewStep : steps[step.key]}
        </li>)}
      </ol>}
    </div>
    {busy && times && detailed && <details className="processing-details">
      <summary>Processing details</summary>
      <dl className="poll-info poll-options">
        <div><dt>Current task</dt><dd>{processor}</dd></div>
        <div><dt>Audio preprocessing</dt><dd>{job ? preprocessingLabel(job) : "Waiting"}</dd></div>
        <div><dt>Research</dt><dd>{job?.research_enabled === false ? "Off" : "On"}</dd></div>
        <div><dt>AI double-check</dt><dd>{review}</dd></div>
      </dl>
      <dl className="poll-info">
      {work && measured && <>
        <div><dt>Completed</dt><dd>{measured.completed + " of " + measured.total + " " + measured.unit}</dd></div>
        <div><dt>Remaining in this step</dt><dd>{remaining}</dd></div>
        <div><dt>Retries this job</dt><dd>{work.retries}</dd></div>
      </>}
      <div><dt>Last job response</dt><dd>{age(times.received)}</dd></div>
      <div><dt>Last progress change</dt><dd>{age(times.moved)}</dd></div>
      <div><dt>{disconnected ? "Time in stage at last update" : queued ? "Time queued" : "Time in this stage"}</dt>
        <dd>{formatElapsed(Math.max(0, Math.floor(((disconnected ? times.received : now)-times.entered)/1000)))}</dd></div>
      {speech?.model && <div><dt>Speech model</dt><dd>{speech.model}</dd></div>}
      {speech?.aligner && <div><dt>Word alignment</dt><dd>{speech.aligner}</dd></div>}
      {speech?.chunks !== undefined && <div><dt>Audio chunks</dt><dd>{speech.chunks}
        {speech.reused_chunks !== undefined && " · " + speech.reused_chunks + " reused"}</dd></div>}
      </dl>
    </details>}
    {!done && !failed && !stopped && <div className={`resource-note ${disconnected || stalled ? "attention" : ""}`}>
      <Cpu/><span>{hint}</span>
      {disconnected && retryServices && <button type="button" className="app-button" onClick={retryServices}>
        Retry services
      </button>}
    </div>}
  </section>;
}

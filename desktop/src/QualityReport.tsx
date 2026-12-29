import { useMemo, useState } from "react";
import { checkSummary, preprocessingLabel, speechInfo, spokenLabel } from "./jobReport";
import { useReviewStatus } from "./reviewQueue";
import { formatElapsed, formatTimestamp, stageDisplayLabel } from "./logic";
import type { CueItem, JobView } from "./types";

interface Props {
  job: JobView;
  source: string;
  target: string;
  cues?: CueItem[];
}

export function QualityReport({ job, source, target, cues }: Props) {
  const [limit, setLimit] = useState(10);
  const byId = useMemo(() => new Map(cues?.map(cue => [cue.id, cue])), [cues]);
  const speech = speechInfo(job);
  const report = job.quality;
  const checks = report?.checks ?? [];
  const { items, attention, marks, pending } = useReviewStatus(job);
  const issues = [...items.values()].flat().filter(issue => !marks.has(issue.cue_id))
    .sort((a, b) => a.cue_id - b.cue_id);
  const final = checks.find(check => check.check === "final_coverage");
  const corrected = final?.corrected_ids?.filter(id => !items.has(id)).length ?? 0;
  const total = report?.cue_count ?? cues?.length;
  const stages = Object.entries(report?.stage_seconds ?? {});
  const showDiagnostics = speech.model || speech.aligner || job.language_model || speech.chunks || stages.length
    || report?.checkpoints_reused !== undefined || report?.checkpoint_storage_ok !== undefined;
  return <section className="job-report">
    <h3>{attention ? "Review recommended" : report ? "Generation checks" : "Subtitle details"}</h3>
    <p>{spokenLabel(job, source)}{job.translation_made ? " → " + target : " · Original only"}
      {job.review_mode && " · AI double-check " + job.review_mode}</p>
    <dl>
      {total !== undefined && final && <div>
        <dt>Generated lines</dt>
        <dd>{Math.max(0, total - items.size - corrected)} without warnings · {corrected} auto-corrected
          {items.size > pending && ` · ${items.size - pending} reviewed`}
          {pending > 0 && <strong className="review-note"> · {pending} to review</strong>}
        </dd>
      </div>}
      {checks.map((check, i) => {
        const row = checkSummary(check);
        const ids = row?.ids.filter(id => !marks.has(id)) ?? [];
        return row && <div key={i} className={row.warning && (row.ids.length ? ids.length : attention) ? "review-note" : ""}>
          <dt>{row.label}</dt>
          <dd>{row.value}
            {!!ids.length && <details>
              <summary>Unresolved lines ({ids.length})</summary>
              {ids.map(id => "#" + id).join(", ")}
            </details>}
          </dd>
        </div>;
      })}
    </dl>
    {!!speech.warnings?.length && <details className="review-note">
      <summary>Speech warnings ({speech.warnings.length})</summary>
      {speech.warnings.map((message, i) => <p key={i}>{message}</p>)}
    </details>}
    {showDiagnostics ? <details>
      <summary>Models, checkpoints and processing times</summary>
      <dl>
        {report?.subtitle_track && <div><dt>Built-in subtitles</dt>
          <dd>{[report.subtitle_track.title, report.subtitle_track.codec.toUpperCase()].filter(Boolean).join(" · ")}</dd></div>}
        {job.audio_preprocessing != null && <div><dt>Audio preprocessing</dt><dd>{preprocessingLabel(job)}</dd></div>}
        {report?.retries !== undefined && <div><dt>Processing retries</dt><dd>{report.retries}</dd></div>}
        {speech.model && <div><dt>Speech model</dt><dd>{speech.model}</dd></div>}
        {speech.aligner && <div><dt>Word alignment</dt><dd>{speech.aligner}</dd></div>}
        {job.language_model && <div><dt>Configured language model</dt><dd>{job.language_model}</dd></div>}
        {speech.chunks !== undefined && <div><dt>Audio chunks</dt><dd>{speech.chunks}
          {speech.reused_chunks !== undefined && " · " + speech.reused_chunks + " reused"}</dd></div>}
        {report?.checkpoints_reused !== undefined &&
          <div><dt>Checkpoints reused</dt><dd>{report.checkpoints_reused}</dd></div>}
        {stages.map(([stage, seconds]) => <div key={stage}><dt>{stageDisplayLabel(stage)}</dt>
          <dd>{seconds < 1 ? "<1s" : formatElapsed(seconds)}</dd></div>)}
      </dl>
    </details> : null}
    {report?.checkpoint_storage_ok === false &&
      <p className="review-note">Checkpoint storage was unavailable. A retry may repeat earlier work.</p>}
    {!!issues.length && <>
      <h4>Warnings on generated subtitles ({issues.length})</h4>
      <p>In Preview &amp; Edit, choose Needs review to jump between flagged lines. Splits can change line numbers.</p>
      {issues.slice(0, limit).map((issue, i) => {
        const cue = byId.get(issue.cue_id);
        const start = issue.start ?? cue?.start;
        const end = issue.end ?? cue?.end;
        const track = issue.track === "translated" ? "Translation" : issue.track === "original" || !job.translation_made
          ? "Original" : issue.track === "both" ? "Both tracks" : "Review";
        const heading = <><strong>#{issue.cue_id}</strong>
          {start !== undefined && end !== undefined && <time>{formatTimestamp(start)} – {formatTimestamp(end)}</time>}
          {track} · {issue.reason}</>;
        return cue ? <details className="line-warning" key={i}>
          <summary>{heading}</summary>
          <p dir="auto">{cue.corrected_text || cue.original_text}</p>
          {cue.translated_text && <p dir="auto">{cue.translated_text}</p>}
        </details> : <p key={i}>{heading}</p>;
      })}
      {issues.length > limit && <button className="app-button" onClick={() => setLimit(limit + 20)}>
        Show more warnings ({issues.length - limit} remaining)
      </button>}
    </>}
  </section>;
}

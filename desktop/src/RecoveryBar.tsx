import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { History, PauseCircle, RotateCcw, X } from "lucide-react";
import { dismissJob, isProcessing, readLastJob, type LastJob } from "./recovery";
import type { JobView, PollJobResponse } from "./types";
import "./recovery.css";

interface Props {
  ready: boolean;
  busy?: boolean;
  interrupted?: JobView;
  currentPath?: string;
  reconnect: (item: LastJob, retry: boolean) => Promise<void>;
  startOver: (item: LastJob) => void;
}

// Only running jobs reconnect automatically. A stopped job always waits for a choice.
export function RecoveryBar({ ready, busy, interrupted, currentPath, reconnect, startOver }: Props) {
  const [last, setLast] = useState(readLastJob);
  const [previous, setPrevious] = useState<JobView>();
  const [hidden, setHidden] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const onReconnect = useRef(reconnect);
  onReconnect.current = reconnect;

  useEffect(() => {
    if (!ready || !last || interrupted || hidden) return;
    let active = true;
    void invoke<PollJobResponse>("poll_subtitle_job", { jobId: last.id }).then(result => {
      if (!active) return;
      if (result.http_status === 404) {
        dismissJob(last.id);
        setLast(null);
      } else if (result.http_status === 200 && result.job?.job_id === last.id) {
        setPrevious(result.job);
        setUnavailable(false);
        if (isProcessing(result.job)) void onReconnect.current(last, false);
      } else setUnavailable(true);
    }).catch(() => { if (active) setUnavailable(true); });
    return () => { active = false; };
  }, [last, ready, interrupted, hidden]);

  const job = interrupted ?? previous;
  const item = interrupted && currentPath ? {id: interrupted.job_id, path: currentPath} : last;
  if (!item || hidden || (!job && !unavailable) || (job && item.id !== job.job_id)) return null;
  const stopped = job?.status === "cancelled";
  const retry = stopped || job?.status === "failed";
  const active = job && isProcessing(job);
  const name = job?.original_filename || item.path.split(/[\\/]/).pop();
  const label = busy ? "Please wait…" : stopped ? "Resume from saved work"
    : retry ? "Retry from saved work" : active ? "Reconnect" : unavailable ? "Try again" : "Reopen";
  return <aside className={stopped ? "recovery-bar saved" : "recovery-bar"} aria-label="Previous subtitle job">
    {stopped ? <PauseCircle aria-hidden="true"/> : retry ? <RotateCcw aria-hidden="true"/> : <History aria-hidden="true"/>}
    <div role="status">
      <strong>{stopped ? `Stopped at ${Number(job.percent.toFixed(1))}%` : retry ? "Generation failed" : active ? "Generating subtitles" :
        unavailable ? "Previous job unavailable" : "Last result"}</strong>
      <span title={name}>{name}</span>
      {stopped ? <small>{job.can_retry
        ? "Resume uses the original settings. Start over to change them."
        : "This job cannot be resumed. Start over to choose your settings."}</small>
        : retry && <small>{job.error || "The previous attempt failed."}
        {job.can_retry && " Retry keeps the original settings."}</small>}
    </div>
    {stopped && <button type="button" className="app-button start-over" disabled={busy || !ready}
      onClick={() => startOver(item)}>Start over</button>}
    {(!retry || job.can_retry) && <button type="button" className="app-button"
      disabled={!ready || busy} onClick={() => void reconnect(item, retry)}>{label}</button>}
    {!(stopped && interrupted) && <button type="button" disabled={busy} className="icon-button" aria-label="Dismiss this reminder"
      onClick={() => { if (!interrupted && !active) dismissJob(item.id); setHidden(true); }}>
      <X aria-hidden="true"/>
    </button>}
  </aside>;
}

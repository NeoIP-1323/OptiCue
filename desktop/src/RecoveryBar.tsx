import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { History, RotateCcw, X } from "lucide-react";
import { dismissJob, isProcessing, readLastJob, type LastJob } from "./recovery";
import type { JobView, PollJobResponse } from "./types";
import "./recovery.css";

interface Props {
  ready: boolean;
  busy?: boolean;
  failed?: JobView;
  currentPath?: string;
  reconnect: (item: LastJob, retry: boolean) => Promise<void>;
}

// One unobtrusive row on startup, or a retry action for the current failure.
// Never open old results or restart failed work without an explicit request.
export function RecoveryBar({ ready, busy, failed, currentPath, reconnect }: Props) {
  const [last, setLast] = useState(readLastJob);
  const [previous, setPrevious] = useState<JobView>();
  const [hidden, setHidden] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const onReconnect = useRef(reconnect);
  onReconnect.current = reconnect;

  useEffect(() => {
    if (!ready || !last || failed || hidden) return;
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
  }, [last, ready, failed, hidden]);

  const job = failed ?? previous;
  const item = failed && currentPath ? {id: failed.job_id, path: currentPath} : last;
  if (!item || hidden || (!job && !unavailable) || (job && item.id !== job.job_id)) return null;
  const retry = job?.status === "failed";
  const active = job && isProcessing(job);
  const name = job?.original_filename || item.path.split(/[\\/]/).pop();
  const label = busy ? (retry ? "Retrying…" : "Reconnecting…")
    : retry ? "Retry from saved work" : active ? "Reconnect" : unavailable ? "Try again" : "Reopen";
  return <aside className="recovery-bar" aria-label="Previous subtitle job">
    {retry ? <RotateCcw aria-hidden="true"/> : <History aria-hidden="true"/>}
    <div role="status">
      <strong>{retry ? "Generation stopped" : active ? "Generating subtitles" :
        unavailable ? "Previous job unavailable" : "Last result"}</strong>
      <span title={name}>{name}</span>
      {retry && <small>{job.error || "The previous attempt failed."}
        {job.can_retry && " Retry keeps the original settings."}</small>}
    </div>
    {(!retry || job.can_retry) && <button type="button" className="app-button"
      disabled={!ready || busy} onClick={() => void reconnect(item, retry)}>{label}</button>}
    <button type="button" disabled={busy} className="icon-button" aria-label="Dismiss this reminder"
      onClick={() => { if (!failed && !active) dismissJob(item.id); setHidden(true); }}>
      <X aria-hidden="true"/>
    </button>
  </aside>;
}

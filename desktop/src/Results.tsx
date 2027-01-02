import { useEffect, useMemo, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { BookOpen, Download, SquarePen, TriangleAlert, X } from "lucide-react";
import { needsReview } from "./jobReport";
import { useReviewStatus } from "./reviewQueue";
import { QualityReport } from "./QualityReport";
import { hasStyle, readStyles, styleKey } from "./captionStyles";
import { applyDraft, cueText, draftKey, formatSubtitles, readDraft, type Draft, type TrackChoice, type Version } from "./drafts";
import { formatTimestamp } from "./logic";
import { usePreferences } from "./preferences";
import { languageLabel, saveSubtitles, type Format } from "./subtitleFiles";
import type { JobInsights, JobView, LanguageOption, MediaFileInfo } from "./types";

interface Props {
  job: JobView;
  media: MediaFileInfo;
  languages: LanguageOption[];
}

export function Results({ job, media, languages }: Props) {
  const jobId = job.job_id;
  const [draft, setDraft] = useState(() => readDraft(jobId));
  const [version, setVersion] = useState<TrackChoice>(job.translation_made ? "translated" : "original");
  const [styles, setStyles] = useState(() => readStyles(jobId));
  const [chosenFormat, setFormat] = useState<Format | null>(null);
  const timelineVersion: Version = version === "bilingual" ? "translated" : version;
  const styled = version === "bilingual"
    ? hasStyle(styles.translated) || hasStyle(styles.original)
    : hasStyle(styles[version]);
  const preferredFormat = usePreferences().format;
  const format = chosenFormat ?? (styled ? "ass" : preferredFormat);
  const [info, setInfo] = useState<JobInsights | null>(null);
  const [message, setMessage] = useState("");
  const [opening, setOpening] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    let current = true;
    invoke<JobInsights>("fetch_job_insights", {jobId}).then(result => {
      if (current) setInfo(result);
    }).catch(reason => {
      if (current) setMessage(String(reason));
    });
    function reload(event: StorageEvent | FocusEvent) {
      const key = event instanceof StorageEvent ? event.key : null;
      if (!key || key === draftKey(jobId)) setDraft(readDraft(jobId));
      if (!key || key === styleKey(jobId)) {
        setStyles(readStyles(jobId));
        if (key) {
          setFormat(null);
          setMessage("");
        }
      }
    }
    window.addEventListener("storage", reload);
    window.addEventListener("focus", reload);
    return () => {
      current = false;
      window.removeEventListener("storage", reload);
      window.removeEventListener("focus", reload);
    };
  }, [jobId]);

  const openEditor = async () => {
    setOpening(true);
    setMessage("");
    try {
      await invoke("open_subtitle_editor", { jobId, localPath: media.path });
    } catch (reason) {
      setMessage(String(reason));
    } finally {
      setOpening(false);
    }
  };
  const download = async () => {
    try {
      const path = await saveSubtitles(job, media, version, format, info?.cues ?? [], readDraft(jobId));
      if (path) setMessage("Saved to " + path);
    } catch (reason) {
      setMessage(String(reason));
    }
  };

  const cues = useMemo(() => applyDraft(info?.cues ?? [], draft, timelineVersion), [info, draft, timelineVersion]);
  const edits = cues.filter(cue => cue.source_id !== undefined
    || (version === "bilingual"
      ? draft[cue.id]?.translated !== undefined || draft[cue.id]?.original !== undefined
      : draft[cue.id]?.[version] !== undefined)).length;
  const source = languageLabel(job.spoken_language || job.requested_spoken_language, languages);
  const target = languageLabel(job.target_language, languages);
  const { attention: warning, pending } = useReviewStatus(job);

  return <section className="results">
    <div className="results-toolbar">
      <div className="result-title">
        <h2>Subtitle files</h2>
        <span>{cues.length ? `${cues.length} subtitle${cues.length === 1 ? "" : "s"}` : media.name}{edits ? ` · ${edits} edited` : ""}</span>
      </div>
      <select value={version} aria-label="Export language" onChange={e => {
        setVersion(e.target.value as TrackChoice); setFormat(null); setMessage("");
      }}>
        {job.translation_made && <option value="translated">{target}</option>}
        {job.translation_made && <option value="bilingual">{target} + {source}</option>}
        <option value="original">{source}</option>
      </select>
      <select value={format} aria-label="Export format" onChange={e => {setFormat(e.target.value as Format); setMessage("");}}>
        <option value="srt">SRT</option><option value="vtt">VTT</option>
        <option value="ass">ASS · Styled</option>
      </select>
      <button className="app-button primary" onClick={download}><Download/>Export</button>
      <button className="app-button edit-button" onClick={openEditor} disabled={!media.path || opening}
        title={media.path ? undefined : "Reconnect the original video to preview and edit"}>
        <SquarePen/>{opening ? "Opening…" : "Preview & Edit"}
      </button>
    </div>
    <div className="results-footer">
      <button className={warning ? "text-button review-note" : "text-button"}
        onClick={() => {setVisible(true);dialog.current?.showModal();}}>
        {warning ? <><TriangleAlert/>{pending ? `${pending} ${pending === 1 ? "line" : "lines"} to review · Details`
          : "Review warnings & subtitle details"}</> : <><BookOpen/>Subtitle details &amp; research</>}
      </button>
      <span role="status">{message || (styled && format !== "ass" ? "Choose ASS to keep your styling." : "")}</span>
    </div>
    <dialog ref={dialog} className="details-popup" aria-label="Subtitle details" onClose={() => setVisible(false)}>
      <div className="details-header"><h2>{media.name}</h2><button className="icon-button" aria-label="Close details"
        onClick={() => dialog.current?.close()}><X/></button></div>
      {visible && <Details job={job} draft={draft} info={info} source={source} target={target} initial={version}/>}
    </dialog>
  </section>;
}

function Details({job, draft, info, source, target, initial}: {
  job: JobView; draft: Draft; info: JobInsights | null; source: string; target: string; initial: TrackChoice;
}) {
  const [tab, setTab] = useState(needsReview(job) ? "Research & quality" : "SRT preview");
  const [version, setVersion] = useState<TrackChoice>(initial);
  const timelineVersion: Version = version === "bilingual" ? "translated" : version;
  const cues = useMemo(() => applyDraft(info?.cues ?? [], draft, timelineVersion), [info, draft, timelineVersion]);
  const [search, setSearch] = useState("");
  const [copied, setCopied] = useState("");
  const background = info?.background;
  const notes = info?.corrections;
  const srt = useMemo(() => formatSubtitles(cues, version, "srt"), [cues, version]);
  const query = search.trim().toLowerCase();
  const matches = (text: string) => text.toLowerCase().includes(query);
  const lines = cues.map((cue, i) => ({ cue, number: i + 1 })).filter(({cue, number}) =>
    !query || matches(String(number)) || matches(cueText(cue, "original")) || matches(cueText(cue, "translated"))
  );
  const report = tab === "Research & quality";
  const preview = tab === "SRT preview";

  return <>
    <div className="details-nav">
      {["SRT preview", "Timed cues", "Research & quality"].map(name =>
        <button key={name} className="app-button" aria-pressed={tab === name} onClick={() => setTab(name)}>{name}</button>)}
    </div>
    {!report && <div className="details-nav">
      {job.translation_made && <select value={version} aria-label="Preview language" onChange={e => {
        setVersion(e.target.value as TrackChoice);setCopied("");
      }}>
        <option value="translated">{target}</option>
        <option value="bilingual">{target} + {source}</option>
        <option value="original">{source}</option>
      </select>}
      <input type="search" placeholder="Search subtitles" aria-label="Search subtitles" value={search} onChange={e => setSearch(e.target.value)}/>
      {preview && <button disabled={!srt} className="app-button" onClick={async () => {
        try {await navigator.clipboard.writeText(srt);setCopied("Copied");}
        catch {setCopied("Copy failed");}
      }}>{copied || "Copy full SRT"}</button>}
    </div>}
    <div className="details-body" key={tab}>
      {report ? <>
        <QualityReport job={job} source={source} target={target} cues={info?.cues}/>
        <h3>Research</h3>
        {job.research_summary && <p>{job.research_summary}</p>}
        {!info ? "Waiting for research details…" : background?.status === "saved" ? <>
          <strong>{background.title ?? job.title}</strong>
          <p>{background.lore || background.world}</p>
          {(["characters","places","terms"] as const).map(group => background[group]?.length ?
            <p key={group}><strong>{group[0].toUpperCase()+group.slice(1)}</strong> · {background[group]?.join(", ")}</p> : null)}
          <p>{background.source}</p>
        </> : <p>{background?.skip_reason || "No background information for this job."}</p>}
        {!!(notes?.grammar_flags?.length || notes?.translation_flags?.length || notes?.grammar_changes?.length) &&
        <details><summary>Generation history</summary>
        <p>These are earlier checks, including issues that were fixed before export.</p>
        {[
          { title: "Grammar flags", items: notes?.grammar_flags },
          { title: "Translation flags", items: notes?.translation_flags },
          { title: "Automatic corrections", items: notes?.grammar_changes },
        ].map(({title, items}) => items?.length ? <section key={title}>
          <h4>{title} ({items.length})</h4>
          {items.map((item, i) => <p key={i}>#{item.cue_id ?? "?"} · {item.original}
            {item.corrected && " → " + item.corrected} {item.reason}</p>)}
        </section> : null)}
        </details>}
      </> : !info ? "Waiting for subtitle details…" : !cues.length ? "No subtitle lines available." : preview ?
        <pre>{(query ? srt.split("\n\n").filter(matches).join("\n\n") : srt) || "No matching subtitles"}</pre> :
        <table><thead><tr><th>#</th><th>Time</th><th>{source}</th>{job.translation_made && <th>{target}</th>}</tr></thead>
          <tbody>{lines.map(({ cue: c, number }) => <tr key={c.id}><td>{number}</td>
            <td>{formatTimestamp(c.start)} → {formatTimestamp(c.end)}</td>
            <td>{cueText(c,"original")}</td>{job.translation_made && <td>{cueText(c,"translated")}</td>}</tr>)}</tbody>
        </table>}
    </div>
  </>;
}

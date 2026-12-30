import React, { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { open } from "@tauri-apps/plugin-dialog";
import { WindowBar } from "./WindowBar";
import {
  ALLOWED_EXTENSIONS,
  formatFileSize,
  pollRetryDelayMs,
} from "./logic";
import type {
  JobView,
  LanguageOption,
  MediaFileInfo,
  PollJobResponse,
  SubtitleTracks,
  ServiceHealth,
  StartupProgressEvent,
} from "./types";

import { ArrowRight, AudioLines, Captions, ChevronDown, FolderOpen, RefreshCw, Square, SquarePen, X } from "lucide-react";
import { EditFiles, editDrop, type EditPair } from "./EditFiles";
import { Progress, observeJob, type PollTimes } from "./Progress";
import { Results } from "./Results";
import { RecoveryBar } from "./RecoveryBar";
import { dismissJob, elapsedForJob, isProcessing, offlineMedia, rememberJob, type LastJob } from "./recovery";
import { ReviewMode, Settings } from "./Settings";
import { useSubtitleSource } from "./SubtitleSource";
import { canRetryServices, serviceStatus } from "./serviceStatus";
import { AudioOptions, audioHint, hintMessage } from "./AudioSource";
import { readPreferences, usePreferences } from "./preferences";
import {
  generationOptions, languageSelection, notificationEvent, previewSteps, rememberSelection,
} from "./generationOptions";

function notifyJob(job: Pick<JobView, "status" | "needs_review">) {
  const prefs = readPreferences();
  const event = notificationEvent(job, prefs);
  if (event) void invoke("notify_generation", { event, sound: prefs.sound }).catch(() => {
    // System notifications can be unavailable. The job result stays visible in the app.
  });
}

const artwork = new URL("./media.svg", import.meta.url).href;

interface BannerNotice {
  kind: "info" | "success" | "warning" | "error";
  text: string;
}

export function App(): React.JSX.Element {
  const prefs = usePreferences();
  // Backend services & languages
  const [health, setHealth] = useState<ServiceHealth | null>(null);
  const [bootingServices, setBootingServices] = useState<boolean>(true);
  const [startupMsg, setStartupMsg] = useState<string>("Starting local AI services...");
  const [languages, setLanguages] = useState<LanguageOption[]>([]);
  const [hints, setHints] = useState<string[] | null>(null);
  const [spokenCode, setSpokenCode] = useState<string>("auto");
  const [targetCode, setTargetCode] = useState<string>("zh-Hant");
  const [titleInput, setTitleInput] = useState<string>("");

  // Selected video & active/completed job video (kept separate so Save never uses wrong name)
  const [video, setVideo] = useState<MediaFileInfo | null>(null);
  const [jobVideo, setJobVideo] = useState<MediaFileInfo | null>(null);

  // Job execution state
  const [launch, setLaunch] = useState<"new" | "restore" | null>(null);
  const starting = launch !== null;
  const [stopping, setStopping] = useState(false);
  const stopRequested = useRef(false);
  const stopSequence = useRef(0);
  const [polling, setPolling] = useState<boolean>(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  const [times, setTimes] = useState<PollTimes | null>(null);
  const [pollFailures, setPollFailures] = useState<number>(0);
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  const timerStart = useRef(0);

  // UI feedback states
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const [notice, setNotice] = useState<BannerNotice | null>(null);
  const [closingApp, setClosingApp] = useState<boolean>(false);
  const [pair, setPair] = useState<EditPair | null>(null);
  const [pairError, setPairError] = useState("");
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);

  const isBusy = starting || polling;
  const languagesLoaded = languages.length > 0;
  const source = useSubtitleSource(video, Boolean(health?.api_ready), spokenCode, languages, hints);
  const sourceCode = source.track ? source.language : source.audio
    ? source.hint ?? audioHint(source.audio, languages) : spokenCode;
  const hintNote = !source.track && hintMessage(sourceCode, hints, languages);
  const options = generationOptions(prefs, !!source.track);
  const preview = previewSteps(hintNote ? "auto" : sourceCode, targetCode, prefs, !!source.track);
  const status = serviceStatus(health, polling && job ? job.planned_stages : preview, languagesLoaded);
  const retryAllowed = canRetryServices(bootingServices, starting, polling, pollFailures);
  const disconnected = polling && pollFailures > 0;
  const canStart = !isBusy && !opening && !pair && !source.blocked && !status.problem;

  useEffect(() => {
    if (languagesLoaded) rememberSelection(prefs.rememberLanguages, spokenCode, targetCode);
  }, [languagesLoaded, prefs.rememberLanguages, spokenCode, targetCode]);

  // Refs to avoid stale closures in OS drag-drop and async polling callbacks
  const busyRef = useRef<boolean>(isBusy);
  busyRef.current = isBusy;
  const activeJobIdRef = useRef<string | null>(jobId);
  activeJobIdRef.current = jobId;
  const loadLanguages = useCallback(async (): Promise<boolean> => {
    try {
      const data = await invoke<{ languages?: LanguageOption[]; speech_hints?: string[] | null }>("fetch_languages");
      const list = data?.languages ?? [];
      if (!list.length) return false;
      setLanguages(list);
      setHints(data.speech_hints ?? null);
      if (!languagesLoadedRef.current) {
        const selection = languageSelection(list, readPreferences().rememberLanguages);
        setSpokenCode(selection.source);
        setTargetCode(selection.target);
      }
      return true;
    } catch {
      return false;
    }
  }, []);

  const serviceRequest = useRef(false);
  const bootServices = useCallback(async () => {
    // Reuse healthy listeners and start only missing ones. Keep polling the
    // original job throughout recovery. Never submit a second generation.
    if (serviceRequest.current) return;
    serviceRequest.current = true;
    setBootingServices(true);
    setStartupMsg("Checking the language model, speech server and subtitle API…");
    try {
      const h = await invoke<ServiceHealth>("ensure_backend_services");
      setHealth(h);
      await loadLanguages();
      setNotice((prev) => (prev?.kind === "error" ? null : prev));
    } catch (err) {
      const msg = String(err);
      setNotice({ kind: "error", text: msg });

      try {
        const current = await invoke<ServiceHealth>("get_service_health");
        setHealth(current);
      } catch {
        // ignore secondary check failure
      }
    } finally {
      serviceRequest.current = false;
      setBootingServices(false);
    }
  }, [loadLanguages]);

  const languagesLoadedRef = useRef<boolean>(languagesLoaded);
  languagesLoadedRef.current = languagesLoaded;
  const bootedOnceRef = useRef<boolean>(false);

  // Initial service startup + periodic health/language refresh (runs once on mount)
  useEffect(() => {
    let mounted = true;
    if (!bootedOnceRef.current) {
      bootedOnceRef.current = true;
      void bootServices();
    }

    const unlistenStartupPromise = listen<StartupProgressEvent>("service-startup", (ev) => {
      if (!mounted) return;
      setStartupMsg(ev.payload.message);
    });

    const unlistenClosingPromise = listen<boolean>("app-closing", () => {
      if (!mounted) return;
      setClosingApp(true);
      setPolling(false);
    });

    const interval = window.setInterval(async () => {
      if (!mounted) return;
      try {
        const h = await invoke<ServiceHealth>("get_service_health");
        if (!mounted) return;
        setHealth(h);
        if (h.api_ready && !languagesLoadedRef.current) {
          await loadLanguages();
        }
      } catch {
        // ignore background ping errors
      }
    }, 4000);

    return () => {
      mounted = false;
      window.clearInterval(interval);
      void unlistenStartupPromise.then((fn) => fn());
      void unlistenClosingPromise.then((fn) => fn());
    };
  }, [bootServices, loadLanguages]);

  const latestSelection = useRef(0);
  const openFiles = useCallback(async (files: EditPair) => {
    if (openingRef.current || busyRef.current) return;
    ++latestSelection.current;
    openingRef.current = true;
    setOpening(true);
    setPairError("");
    try {
      await invoke("open_import_editor", { localPath: files.media, subtitlePath: files.subtitle });
      setPair(null);
      setNotice(null);
    } catch (err) {
      setPair(files);
      setPairError(String(err));
    } finally {
      openingRef.current = false;
      setOpening(false);
    }
  }, []);

  // A dropped pair goes straight to its own editor. Keep the generator's
  // current file, result and processing options intact.
  const handleCandidatePaths = useCallback(
    async (paths: string[]) => {
      if (!paths.length || openingRef.current) return;
      if (busyRef.current) {
        setNotice({
          kind: "warning",
          text: "Stop generation or wait for it to finish before choosing another video.",
        });
        return;
      }
      try {
        const files = editDrop(paths, pair, video?.path ?? "");
        if (files) {
          setPairError("");
          if (!pair && files.media && files.subtitle) await openFiles(files);
          else setPair(files);
          return;
        }
      } catch (err) {
        if (pair) setPairError(String(err));
        else setNotice({ kind: "warning", text: String(err) });
        return;
      }
      const firstPath = paths[0];
      const selection = ++latestSelection.current;
      try {
        const info = await invoke<MediaFileInfo>("inspect_media_file", { path: firstPath });
        if (busyRef.current || selection !== latestSelection.current) return;
        activeJobIdRef.current = null;
        setJobId(null);
        setJobVideo(null);
        setJob(null);
        setTimes(null);
        setPollFailures(0);
        setElapsedSec(0);
        if (video && video.path !== info.path) setTitleInput("");
        setVideo(info);
        if (paths.length > 1) {
          const ignored = paths.length - 1;
          setNotice({
            kind: "info",
            text: `Only one file can be processed at a time. Selected "${info.name}" and ignored ${ignored} other dropped file(s).`,
          });
        } else {
          setNotice(null);
        }
      } catch (err) {
        if (selection === latestSelection.current) setNotice({ kind: "error", text: String(err) });
      }
    },
    [video, pair, openFiles],
  );

  const handleCandidatePathsRef = useRef(handleCandidatePaths);
  handleCandidatePathsRef.current = handleCandidatePaths;

  // Native OS file drag-and-drop (WebView2 / Tauri 2 delivers real local Windows paths)
  useEffect(() => {
    let active = true;
    const unlistenPromise = getCurrentWebview().onDragDropEvent((event) => {
      if (!active) return;
      const payload = event.payload;
      if (payload.type === "enter" || payload.type === "over") {
        setIsDragging(true);
      } else if (payload.type === "leave") {
        setIsDragging(false);
      } else if (payload.type === "drop") {
        setIsDragging(false);
        void handleCandidatePathsRef.current(payload.paths ?? []);
      }
    });
    return () => {
      active = false;
      void unlistenPromise.then((fn) => fn());
    };
  }, []);

  // Elapsed timer while a job is running
  useEffect(() => {
    if (!isBusy) return;
    const timer = window.setInterval(() => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - timerStart.current) / 1000)));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [isBusy]);

  // Browse dialog (strictly filtered to supported video/audio formats — no "All files")
  const handleChooseFile = async () => {
    if (isBusy) {
      setNotice({
        kind: "warning",
        text: "Stop generation or wait for it to finish before choosing another video.",
      });
      return;
    }
    try {
      const picked = await open({
        title: "Choose a video or audio file",
        multiple: false,
        directory: false,
        filters: [
          {
            name: "Video and audio",
            extensions: [...ALLOWED_EXTENSIONS],
          },
        ],
      });
      if (!picked) return;
      const path = Array.isArray(picked) ? picked[0] : picked;
      if (path) {
        await handleCandidatePaths([path]);
      }
    } catch (err) {
      setNotice({ kind: "error", text: `Could not open file picker: ${String(err)}` });
    }
  };

  const resetStop = useCallback(() => {
    ++stopSequence.current;
    stopRequested.current = false;
    setStopping(false);
  }, []);

  const finishStop = useCallback((stopped: JobView) => {
    ++latestSelection.current;
    activeJobIdRef.current = null;
    setPolling(false);
    setJobId(null);
    setJob(stopped);
    setPollFailures(0);
    setTimes(null);
    resetStop();
    setNotice(null);
  }, [resetStop]);

  const sendStop = async (id: string) => {
    // A resumed attempt reuses the same job ID. Ignore replies from its old attempt.
    const sequence = stopSequence.current;
    try {
      const stopped = await invoke<JobView>("cancel_subtitle_job", { jobId: id });
      if (sequence !== stopSequence.current || activeJobIdRef.current !== id) return;
      if (stopped?.job_id !== id || stopped.status !== "cancelled") {
        throw new Error("The service did not confirm the stop request.");
      }
      finishStop(stopped);
    } catch (err) {
      if (sequence !== stopSequence.current || activeJobIdRef.current !== id) return;
      resetStop();
      setNotice({ kind: "warning", text: "Couldn't confirm the stop request. " + String(err) });
    }
  };

  const stop = () => {
    if (stopRequested.current || (!polling && launch !== "new")) return;
    stopRequested.current = true;
    setStopping(true);
    // If creation is in flight, handleStart forwards the request once it
    // knows the new ID. Never stop the last completed or restored job.
    if (polling && jobId) void sendStop(jobId);
  };

  const prepareFreshRun = () => {
    setJob(null);
    setJobId(null);
    setJobVideo(null);
    setElapsedSec(0);
    setTimes(null);
    setNotice({ kind: "info", text: "Check your track, languages and settings, then choose Generate subtitles." });
  };

  const reconnect = async (item: LastJob, retry: boolean, fresh = false) => {
    if (busyRef.current || !health?.api_ready || opening || pair) return;
    busyRef.current = true;
    const selection = ++latestSelection.current;
    let attached = false;
    timerStart.current = Date.now();
    setLaunch("restore");
    setNotice(null);
    try {
      const state = await invoke<{job: JobView; media_ok: boolean; problem?: string}>(
        "recover_subtitle_job", { jobId: item.id, localPath: item.path, retry },
      );
      const restored = state.job;
      if (restored.job_id !== item.id) throw new Error("The saved job could not be verified.");
      // Only reattach a matching file. Offline drives must never prevent export.
      let media = offlineMedia(restored);
      if (isProcessing(restored)) {
        // A resumed job can already be running while the track scan is in flight.
        // Start polling immediately so Stop is available throughout that scan.
        const now = Date.now();
        const elapsed = elapsedForJob(restored, now);
        timerStart.current = now - elapsed * 1000;
        setElapsedSec(elapsed);
        setTimes(observeJob(null, restored, now));
        setPollFailures(0);
        activeJobIdRef.current = item.id;
        setJobId(item.id);
        setJob(restored);
        setJobVideo(state.media_ok && video?.path === item.path ? video : media);
        setPolling(true);
        setLaunch(null);
        attached = true;
      }
      let report: SubtitleTracks | null = null;
      if (state.media_ok) {
        try {
          media = await invoke<MediaFileInfo>("inspect_media_file", {path: item.path});
          report = await invoke<SubtitleTracks>("inspect_subtitle_tracks", {localPath: item.path});
        } catch { /* Track scanning can fail independently of an existing job. */ }
      }
      if (selection !== latestSelection.current) return;
      if (fresh && !attached && (!media.path || !report)) {
        throw new Error(state.problem || "Choose the original file again to check its tracks.");
      }
      if (report && media.path) {
        source.restore(media, restored, report);
        setVideo(media);
      } else {
        setVideo(null);
        setNotice({kind: "warning", text: state.problem ||
          "Couldn’t check the original tracks. Choose the file again for a new generation."});
      }
      setJobVideo(media);
      setTitleInput(restored.title || "");
      setTargetCode(restored.target_language);
      const language = restored.requested_spoken_language;
      setSpokenCode(language && languages.some(l => l.code === language) ? language : "auto");
      if (attached) return;
      if (fresh && restored.status === "cancelled") {
        prepareFreshRun();
        return;
      }
      if (restored.status === "cancelled") {
        finishStop(restored);
        return;
      }
      setElapsedSec(elapsedForJob(restored, Date.now()));
      setTimes(null);
      setPollFailures(0);
      setJob(restored);
    } catch (err) {
      if (selection === latestSelection.current) setNotice({ kind: "error", text: String(err) });
    } finally {
      if (!attached) setLaunch(null);
    }
  };

  // Start subtitle job using local_path
  const handleStart = async () => {
    if (!canStart) return;
    if (!video) {
      setNotice({ kind: "info", text: "Choose or drop a video file first." });
      return;
    }
    if (busyRef.current) return;
    ++latestSelection.current;
    busyRef.current = true;
    timerStart.current = Date.now();
    resetStop();
    setLaunch("new");
    setElapsedSec(0);
    let verified: MediaFileInfo;
    try {
      verified = await invoke<MediaFileInfo>("inspect_media_file", { path: video.path });
    } catch (err) {
      busyRef.current = false;
      setLaunch(null);
      resetStop();
      setNotice({ kind: "error", text: String(err) });
      return;
    }

    if (stopRequested.current) {
      resetStop();
      setLaunch(null);
      setNotice({ kind: "info", text: "Generation stopped before processing started." });
      return;
    }
    setNotice(null);
    setTimes(null);
    setJobVideo(verified);
    setJobId(null);
    activeJobIdRef.current = null;
    setJob(null);

    setPollFailures(0);

    try {
      const created = await invoke<{ job_id: string }>("create_subtitle_job", {
        localPath: verified.path,
        title: titleInput.trim(),
        targetLanguage: targetCode,
        spokenLanguage: source.track && !languages.some(l => l.code === sourceCode) ? "auto" : sourceCode,
        ...source.fields,
        ...options,
      });
      const newId = created.job_id;
      rememberJob({id: newId, path: verified.path});
      activeJobIdRef.current = newId;
      setJobId(newId);
      setLaunch(null);
      setPolling(true);
      if (stopRequested.current) void sendStop(newId);
    } catch (err) {
      resetStop();
      setLaunch(null);
      setPolling(false);
      const msg = String(err);

      setNotice({ kind: "error", text: msg });
    }
  };

  // Resilient job progress polling (never stops or re-enables Start on transient failures)
  useEffect(() => {
    if (!polling || !jobId) return;
    let cancelled = false;
    let timerId: number | undefined;
    let consecutiveFailures = 0;

    const tick = async () => {
      if (cancelled || activeJobIdRef.current !== jobId) return;
      try {
        const res = await invoke<PollJobResponse>("poll_subtitle_job", { jobId });
        if (cancelled || activeJobIdRef.current !== jobId) return;

        if (res.http_status === 404) {
          resetStop();
          setJobId(null);
          activeJobIdRef.current = null;
          dismissJob(jobId);
          notifyJob({ status: "failed" });
          setPolling(false);
          setJob(null);
          const msg = res.error || "Job not found on the subtitle service.";
          setNotice({ kind: "error", text: msg });
          return;
        }

        if (res.http_status !== 200 || res.job?.job_id !== jobId) {
          consecutiveFailures += 1;
          setPollFailures(consecutiveFailures);
          timerId = window.setTimeout(tick, pollRetryDelayMs(consecutiveFailures));
          return;
        }

        consecutiveFailures = 0;
        setPollFailures(0);
        const currentJob = res.job;
        setJob(currentJob);
        const received = Date.now();
        setTimes(prev => observeJob(prev, currentJob, received));

        if (currentJob.status === "cancelled") {
          finishStop(currentJob);
          return;
        }

        if (currentJob.status === "done" || currentJob.status === "failed") {
          if (stopRequested.current) setNotice(null);
          resetStop();
          setJobId(null);
          activeJobIdRef.current = null;
          notifyJob(currentJob);
          setPolling(false);
          return;
        }

        timerId = window.setTimeout(tick, 1000);
      } catch {
        if (cancelled || activeJobIdRef.current !== jobId) return;
        consecutiveFailures += 1;
        setPollFailures(consecutiveFailures);
        timerId = window.setTimeout(tick, pollRetryDelayMs(consecutiveFailures));
      }
    };

    void tick();

    return () => {
      cancelled = true;
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
  }, [jobId, polling, finishStop, resetStop]);

  const ready = !status.hint && !disconnected;
  const services = [
    ["Speech recognition", !status.speech ? "Not needed" : health?.speech_ready ? "Ready" : "Unavailable"],
    ["Language model", status.usesModel ? status.model : "Not needed"],
    ["Subtitle API", disconnected ? "Reconnecting" : health?.api_ready ? "Ready" : "Unavailable"],
  ] as const;

  return <main className="generator">
    <WindowBar className="app-header">
      <h1><svg viewBox="0 0 36 36" aria-hidden="true">
        <path d="M8 16v3m5-8v10m5-14v13m5-8v6m5-4v3M9 26h10m5 0h3"/>
      </svg>OptiCue</h1>
      <div className="header-actions" data-tauri-drag-region="false">
      <details className="services" onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
      }} onKeyDown={event => { if (event.key === "Escape") event.currentTarget.open = false; }}>
        <summary><span className={ready ? "online" : "offline"}/>
          {bootingServices ? "Starting local services" : ready ? "Local services ready" : "Check local services"}
          <ChevronDown size={16}/>
        </summary>
        <div className="service-detail">
          {services.map(([name, value]) => <div key={name}>{name}<b className={
            value === "Ready" || value === "Not needed" || value === "Configured" ? "available" : ""
          }>
            {bootingServices && (value === "Unavailable" || value === "Unknown") ? "Starting" : value}
          </b></div>)}
          {!bootingServices && status.hint && !disconnected && <p>{status.hint}</p>}
          {!ready && !bootingServices && <button className="app-button" onClick={bootServices} disabled={!retryAllowed}>
            <RefreshCw/>Retry services
          </button>}
        </div>
      </details>
      <Settings health={health} busy={isBusy} embedded={!!source.track}/>
      </div>
    </WindowBar>
    <div className="generator-content">
    {((!video && !job) || job?.status === "failed" || job?.status === "cancelled") && <RecoveryBar
      ready={!!health?.api_ready && languagesLoaded} busy={isBusy || opening || !!pair} reconnect={reconnect}
      startOver={item => {
        if (video?.path === item.path) prepareFreshRun();
        else void reconnect(item, false, true);
      }}
      interrupted={job ?? undefined} currentPath={jobVideo?.path}/>}
    {notice && <div className={`notice ${notice.kind}`} role="status">
      <span>{notice.text}</span>
      {!ready && retryAllowed && <button className="app-button" onClick={bootServices}>Retry services</button>}
      <button className="icon-button" aria-label="Dismiss" onClick={() => setNotice(null)}><X/></button>
    </div>}
    <section className="setup" aria-label="Video and subtitle settings">
      <div className="media">
        <button type="button" className={`media-drop${isDragging ? " dragging" : ""}`}
          disabled={isBusy || opening} onClick={handleChooseFile} title={video?.path}>
          <img src={artwork} alt="" draggable={false}/>
          <strong>{isDragging && !isBusy ? "Release to select this file" : video?.name ?? "Drop your video here"}</strong>
          <span>{video ? `${formatFileSize(video.size_bytes)} · Local file` : <>MP4, MKV, MOV and more<br/>Audio files also supported</>}</span>
          <span className="choose"><FolderOpen/>{video ? "Change file" : "Choose file"}</span>
        </button>
        {!isBusy && <button className="edit-existing" disabled={opening} aria-haspopup="dialog"
          title="Open a video with an SRT, VTT or ASS file. You can also drop both files together."
          onClick={() => { setPairError(""); setPair({ media: video?.path ?? "", subtitle: "" }); }}>
          <SquarePen/>{opening ? "Opening editor…" : "Edit existing subtitles"}
        </button>}
      </div>
      <form className="settings" onSubmit={event => {
        event.preventDefault();
        if (!video) void handleChooseFile();
        else void handleStart();
      }}>
        <div className="generation-heading">
          <div className="generation-title">
            <h2>Generate subtitles</h2>
            {source.controls(isBusy)}
          </div>
          <ReviewMode mode={polling && job?.review_mode ? job.review_mode : options.reviewMode} busy={isBusy}/>
        </div>
        {video && status.problem && !source.blocked && !isBusy && !bootingServices && <div className="source-status">
          <span role="status">{status.problem}</span>
          <button type="button" onClick={bootServices}>Retry services</button>
        </div>}
        <div className="language-pair">
          {source.multiple && !source.track
          ? <AudioOptions tracks={source.audioTracks} selected={source.audio} open={source.openAudio}
              disabled={isBusy || !languagesLoaded} language={sourceCode} languages={languages}/>
          : <label>{source.track ? "Subtitle language" : "Spoken language"}
            <select disabled={isBusy || !languagesLoaded || !!source.track?.language} value={sourceCode}
              onChange={e => source.track ? source.setLanguage(e.target.value) : setSpokenCode(e.target.value)}>
              <option value="auto">Auto-detect</option>
              {source.track?.language && !languages.some(l => l.code === sourceCode) &&
                <option value={sourceCode}>{source.track.language_name || sourceCode}</option>}
              {languages.filter(l => l.code !== "none").map(l => <option key={l.code} value={l.code}>{l.name}</option>)}
            </select>
          </label>}
          <ArrowRight aria-hidden="true"/>
          <label>Translate to
            <select disabled={isBusy || !languagesLoaded} value={targetCode} onChange={e => setTargetCode(e.target.value)}>
              {!languagesLoaded && <option value="zh-Hant">Traditional Chinese</option>}
              {languages.map(l => <option key={l.code} value={l.code}>{l.name}</option>)}
            </select>
          </label>
        </div>
        {hintNote && <p className="hint-notice" role="status"><span aria-hidden="true">ⓘ</span>{hintNote}</p>}
        <label>Movie or series title <span>· Optional</span>
          <input value={titleInput} disabled={isBusy} placeholder="Use the file name" aria-describedby="title-help"
            onChange={e => setTitleInput(e.target.value)}/>
        </label>
        <p id="title-help">{prefs.research
          ? "The AI uses this title or the file name to look up names and terms on Wikipedia and Wikidata."
          : "Online research is off. This title stays with the job."}</p>
        <div className="generate-actions">
          <button className="app-button primary generate" type="submit" disabled={!canStart}>
            {source.track ? <Captions/> : <AudioLines/>}
            {stopping ? "Stopping…" : launch === "restore" ? "Reconnecting…" :
              isBusy ? "Generating subtitles…" : "Generate subtitles"}
          </button>
          {(polling || launch === "new") && <button type="button" className="stop-generation"
            title="Stop generation" aria-label="Stop generation" disabled={stopping} onClick={stop}>
            <Square fill="currentColor" aria-hidden="true"/>
          </button>}
        </div>
      </form>
    </section>

    <Progress job={job} busy={isBusy} selected={!!video} preview={preview} previewMode={options.reviewMode}
      detailed={prefs.detailedProgress}
      pollFailures={pollFailures} times={times} elapsed={elapsedSec}
      retryServices={retryAllowed && disconnected ? bootServices : undefined}
      startup={bootingServices ? startupMsg : !languagesLoaded ? "Waiting for language options…"
        : source.pending ? "Checking for built-in subtitles…" : source.blocked ? "Choose a subtitle source"
        : video && status.problem ? "Waiting for required services…" : status.problem}/>
    {job?.status === "done" && jobVideo && <Results key={job.job_id} media={jobVideo} job={job} languages={languages}/>}
    </div>
    {!closingApp && (pair ? <EditFiles pair={pair} opening={opening} error={pairError}
      update={files => { setPair(files); setPairError(""); }} show={openFiles}/> : source.dialog)}
    {closingApp && <div className="closing" role="status">
      <div><h2>Closing OptiCue</h2><p>Stopping the local speech, subtitle and model services…</p></div>
    </div>}
  </main>;
}

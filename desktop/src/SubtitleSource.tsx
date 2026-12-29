import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { AudioLines, Captions, ChevronDown, X } from "lucide-react";
import type { AudioTrack, JobView, LanguageOption, MediaFileInfo, SubtitleTrack, SubtitleTracks } from "./types";
import { AudioPicker, recommendedAudio } from "./AudioSource";

interface Selection {
  media: MediaFileInfo;
  report?: SubtitleTracks;
  error?: string;
  open: boolean;
  track: SubtitleTrack | null;
  audio?: AudioTrack;
  hints?: Record<number, string>;
  chooseAudio?: boolean;
  language: string;
}

// The stream index is absolute in the container. The number in the picker
// is its position among subtitles, including image-based tracks.
export function preferredTrack(tracks: SubtitleTrack[], current: SubtitleTrack | null) {
  const usable = tracks.filter(t => t.supported);
  return usable.find(t => t.index === current?.index)
    ?? usable.find(t => t.default && !t.forced)
    ?? usable.find(t => !t.forced)
    ?? usable[0];
}

function trackLabel(track: SubtitleTrack, position: number, showUnknown = true) {
  return [track.language_name || track.language || (showUnknown && "Unknown language"), "Track " + (position + 1),
    track.forced && "Forced", track.hearing_impaired && "SDH"].filter(Boolean).join(" · ");
}

function formatLabel(codec: string) {
  switch (codec) {
    case "subrip": return "SRT";
    case "mov_text": return "Timed text";
    case "hdmv_pgs_subtitle": return "PGS images";
    case "dvd_subtitle": return "DVD images";
    case "dvb_subtitle": return "DVB images";
    default: return codec.toUpperCase();
  }
}

export function useSubtitleSource(media: MediaFileInfo | null, ready: boolean, spoken: string,
  languages: LanguageOption[], hints: string[] | null) {
  const [selection, setSelection] = useState<Selection | null>(null);
  // Object identity also distinguishes a new selection of the same path.
  const current = selection?.media === media ? selection : null;
  useEffect(() => {
    if (!media || !ready || current) return;
    let cancelled = false;
    const base = { media, track: null, language: "auto" };
    void invoke<SubtitleTracks>("inspect_subtitle_tracks", { localPath: media.path })
      .then(report => {
        if (cancelled) return;
        const multi = (report?.audio_tracks?.length ?? 0) > 1;
        if (!Array.isArray(report?.tracks) || ((report.tracks.length || multi) && !report.fingerprint))
          throw new Error("The service returned an incomplete track list.");
        setSelection({ ...base, report, open: report.tracks.length > 0,
          chooseAudio: !report.tracks.length && multi });
      })
      .catch(err => {
        if (!cancelled) setSelection({ ...base, error: String(err), open: true });
      });
    return () => { cancelled = true; };
  }, [media, ready, current]);

  const pending = !!media && !current;
  const track = current?.track;
  const report = current?.report;
  const audioTracks = report?.audio_tracks ?? [];
  const multiple = audioTracks.length > 1;
  const initialAudio = multiple && recommendedAudio(audioTracks, spoken);
  const audio = !track && current?.audio;
  const chooseAudio = (chosen: AudioTrack, hints: Record<number, string>) => current && setSelection({ ...current, hints,
    chooseAudio: false, open: false, track: null, audio: chosen });
  const useTrack = (choice: SubtitleTrack | null) => current && setSelection({
    ...current, track: choice, open: false, chooseAudio: !choice && multiple,
    language: choice?.language || (choice === current.track ? current.language : "auto")
  });
  return {
    pending,
    blocked: pending || !!current?.open || !!current?.chooseAudio || (!!current && multiple && !track && !audio),
    track,
    audio, audioTracks, multiple, hint: audio ? current?.hints?.[audio.index] : undefined,
    openAudio: () => current && setSelection({ ...current, chooseAudio: true }),
    restore: (media: MediaFileInfo, job: JobView, report: SubtitleTracks) => {
      const selected = report.tracks.find(t => t.index === job.subtitle_stream) ?? null;
      const chosen = report.audio_tracks?.find(t => t.index === job.audio_stream);
      setSelection({ media, report, open: false, track: selected, audio: chosen,
        language: selected?.language ?? job.requested_spoken_language ?? "auto",
        hints: chosen ? { [chosen.index]: job.requested_spoken_language ?? "auto" } : {} });
    },
    language: current?.language ?? "auto",
    setLanguage: (language: string) => current && setSelection({ ...current, language }),
    fields: track && report ? { subtitleStream: track.index, subtitleFingerprint: report.fingerprint }
      : audio && report ? { audioStream: audio.index, audioFingerprint: report.fingerprint } : {},
    controls: (busy: boolean) => {
      if (!media) return null;
      if (!current) return <p className="source-status" role="status">
        {ready ? "Checking for built-in subtitles…" : "Waiting for the subtitle service…"}
      </p>;
      if (current.error) return <div className="source-status">
        <span role="status">{current.open ? "Couldn’t check for built-in subtitles. " + current.error : "Using audio"}</span>
        {current.open && <button type="button" onClick={() => setSelection({ ...current, open: false })}>Use audio</button>}
        <button type="button" disabled={busy} onClick={() => setSelection(null)}>Retry scan</button>
      </div>;
      if (!report?.tracks.length) return null;
      const tracks = report.tracks;
      const label = track ? "Built-in subtitles · " + trackLabel(track, tracks.indexOf(track), false)
        : "Transcribe audio · " + tracks.length + " built-in " + (tracks.length === 1 ? "track" : "tracks");
      return <button type="button" className="source-choice" aria-haspopup="dialog"
        aria-label={"Change source, " + label} title="Change source" disabled={busy}
        onClick={() => setSelection({ ...current, open: true })}>
        {track ? <Captions aria-hidden="true"/> : <AudioLines aria-hidden="true"/>}
        <span>{label}</span><ChevronDown aria-hidden="true"/>
      </button>;
    },
    dialog: current?.chooseAudio && initialAudio ? <AudioPicker tracks={audioTracks}
      initial={current.audio || initialAudio} choose={chooseAudio} saved={current.hints}
      languages={languages} hints={hints}
      dismiss={() => setSelection({ ...current, chooseAudio: false,
        open: !current.audio && !!report?.tracks.length })}/>
      : current?.open && report && <TrackPicker tracks={report.tracks} current={current.track}
        dismiss={() => setSelection({ ...current, open: false, chooseAudio: multiple && !track && !audio })}
        choose={useTrack}/>,
  };
}

interface PickerProps {
  tracks: SubtitleTrack[];
  current: SubtitleTrack | null;
  choose: (choice: SubtitleTrack | null) => void;
  dismiss: () => void;
}

export function TrackPicker({ tracks, current, choose, dismiss }: PickerProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [track, setTrack] = useState(() => preferredTrack(tracks, current));
  const multiple = tracks.length > 1;
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    element.querySelector<HTMLElement>("input:checked, button.primary")?.focus();
    return () => element.close();
  }, []);

  return <dialog className="track-picker" ref={dialog} aria-labelledby="track-heading" aria-describedby="track-help"
    onCancel={event => { event.preventDefault(); dismiss(); }}>
    <header><Captions aria-hidden="true"/>
      <h2 id="track-heading">{!track ? "Built-in subtitles found" : multiple
        ? "Choose a subtitle track" : "Use the built-in subtitles?"}</h2>
      <button type="button" className="icon-button" onClick={dismiss} aria-label="Close"><X/></button>
    </header>
    <p id="track-help">{track
      ? "Use the text and timing from this video to skip audio extraction and transcription."
      : "These subtitles can’t be read as text. You can transcribe the audio instead."}</p>
    <div className="track-list" role={multiple && track ? "radiogroup" : undefined} aria-label="Built-in subtitles">
      {tracks.map((option, index) => <label key={option.index} className={option.supported ? "" : "unsupported"}>
        {multiple && track && <input type="radio" name="subtitle-source" checked={track === option}
          disabled={!option.supported} onChange={() => setTrack(option)}/>}
        <span>
          <strong>{trackLabel(option, index)}</strong>
          <small>{[option.title?.toLowerCase() !== option.language_name?.toLowerCase() && option.title,
            formatLabel(option.codec), option.default && "Default",
            !option.supported && "Unsupported format"].filter(Boolean).join(" · ")}</small>
        </span>
      </label>)}
    </div>
    {track?.forced && <p role="status">Forced subtitles may cover only signs or parts of the dialogue.</p>}
    <footer>
      <button type="button" className={track ? "app-button" : "app-button primary"} onClick={() => choose(null)}>
        <AudioLines aria-hidden="true"/>Transcribe audio
      </button>
      {track && <button type="button" className="app-button primary" onClick={() => choose(track)}>
        <Captions aria-hidden="true"/>{multiple ? "Use selected track" : "Use subtitles"}
      </button>}
    </footer>
  </dialog>;
}

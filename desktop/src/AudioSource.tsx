import { useEffect, useRef, useState } from "react";
import { AudioLines, Check, ChevronDown, Languages, X } from "lucide-react";
import type { AudioTrack, LanguageOption } from "./types";

export function recommendedAudio(tracks: AudioTrack[], spoken: string) {
  const dialogue = tracks.filter(t => !t.commentary);
  const pool = dialogue.length ? dialogue : tracks;
  const matching = pool.filter(t => t.language === spoken && spoken !== "auto");
  const choices = matching.length ? matching : pool;
  return choices.find(t => t.default) ?? choices[0];
}

export function audioTitle(track: AudioTrack, position: number) {
  const name = track.language_name || track.language?.toUpperCase() || "Unlabelled";
  const note = track.title?.trim();
  return [name, "Track " + (position + 1), note && note.toLowerCase() !== name.toLowerCase() && note,
    track.commentary && !/commentary/i.test(note ?? "") && "Commentary"].filter(Boolean).join(" · ");
}

export function audioHint(track: AudioTrack, languages: LanguageOption[]) {
  return languages.some(l => l.code === track.language) || track.language === "zh" ? track.language! : "auto";
}

export function hintMessage(code: string, hints: string[] | null, languages: LanguageOption[]) {
  if (!hints || code === "auto" || hints.includes(code)) return "";
  const name = languages.find(l => l.code === code)?.name || code;
  return "This speech model can’t use " + name + " as a hint. It will listen without a language hint.";
}

export function choiceLanguage(track: AudioTrack, languages: LanguageOption[], overrides: Record<number, string>) {
  return overrides[track.index] ?? audioHint(track, languages);
}

function labelFor(code: string, languages: LanguageOption[]) {
  if (code === "auto") return "Auto-detect";
  if (code === "zh") return "Chinese";
  return languages.find(l => l.code === code)?.name || code;
}

export function AudioPicker({ tracks, initial, languages, hints, saved, choose, dismiss }: {
  tracks: AudioTrack[]; initial: AudioTrack; languages: LanguageOption[]; hints: string[] | null;
  saved?: Record<number, string>; choose: (choice: AudioTrack, overrides: Record<number, string>) => void;
  dismiss: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [selected, setSelected] = useState(initial);
  const [overrides, setOverrides] = useState(saved ?? {});
  const code = choiceLanguage(selected, languages, overrides);
  const suggested = audioHint(selected, languages);
  const message = hintMessage(code, hints, languages);
  const choices = [{code: "auto", name: "Auto-detect"},
    ...(suggested === "auto" ? [] : [{code: suggested, name: labelFor(suggested, languages)}]),
    ...languages.filter(l => l.code !== "none" && l.code !== suggested)];
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    el.querySelector<HTMLInputElement>("input:checked")?.focus();
    return () => el.close();
  }, []);
  useEffect(() => {
    dialog.current?.querySelector<HTMLInputElement>(".audio-languages input:checked")?.closest("label")
      ?.scrollIntoView({ block: "nearest" });
  }, [selected, code]);
  return <dialog ref={dialog} className="track-picker audio-picker" aria-labelledby="audio-heading"
    aria-describedby="audio-help" onCancel={e => { e.preventDefault(); dismiss(); }}>
    <header><AudioLines aria-hidden="true"/><h2 id="audio-heading">Choose an audio track</h2>
      <button type="button" className="icon-button" aria-label="Close" onClick={dismiss}><X/></button>
    </header>
    <p id="audio-help">Choose the dialogue to transcribe. You can correct the suggested language or use Auto-detect.</p>
    <div className="audio-columns">
      <section>
        <h3 id="audio-list-label">Audio tracks <span>{tracks.length}</span></h3>
        <div className="track-list" role="radiogroup" aria-labelledby="audio-list-label">
          {tracks.map((t, i) => <label key={t.index}>
            <input type="radio" name="audio-source" checked={selected === t} onChange={() => setSelected(t)}/>
            <span><strong>{audioTitle(t, i)}</strong>
              <small>{[t.codec?.toUpperCase(), t.channel_layout || (t.channels && t.channels + " ch"),
                t.default && "Default"].filter(Boolean).join(" · ")}</small>
            </span>
          </label>)}
        </div>
      </section>
      <section>
        <h3 id="language-list-label"><Languages aria-hidden="true"/>Spoken language</h3>
        <div className="track-list audio-languages" role="radiogroup" aria-labelledby="language-list-label">
          {choices.map(l => <label key={l.code}>
            <input type="radio" name="audio-language" checked={code === l.code}
              onChange={() => setOverrides({ ...overrides, [selected.index]: l.code })}/>
            <span>{l.name}</span>
            {l.code === suggested && <small>{l.code === "auto" ? "No label" : "Track label"}</small>}
          </label>)}
        </div>
      </section>
    </div>
    {message && <p className="hint-notice" role="status"><span aria-hidden="true">ⓘ</span>{message}</p>}
    <footer>
      <span aria-live="polite">Track {tracks.indexOf(selected) + 1} · {labelFor(code, languages)}</span>
      <button type="button" className="app-button" onClick={dismiss}>Cancel</button>
      <button type="button" className="app-button primary" onClick={() => choose(selected, overrides)}>
        <Check aria-hidden="true"/>Use selected track
      </button>
    </footer>
  </dialog>;
}

export function AudioOptions({ tracks, selected, language, languages, disabled, open }: {
  tracks: AudioTrack[]; selected?: AudioTrack | false; language: string;
  languages: LanguageOption[]; disabled: boolean; open: () => void;
}) {
  const position = selected ? tracks.indexOf(selected) : -1;
  const description = selected ? audioTitle(selected, position) : "Choose an audio track";
  return <div className="soundtrack">
    <span>Spoken language</span>
    <button type="button" aria-haspopup="dialog" disabled={disabled} title={description}
      aria-label={"Spoken language and audio track, " + description + ", " + labelFor(language, languages)}
      onClick={open}>
      <span>{selected ? labelFor(language, languages) : "Choose track"}</span>
      <small aria-label={selected ? "Track " + (position + 1) + " of " + tracks.length : tracks.length + " tracks"}>
        {selected && <b>Track </b>}{selected ? (position + 1) + " / " + tracks.length : tracks.length}
      </small>
      <ChevronDown aria-hidden="true"/>
    </button>
  </div>;
}

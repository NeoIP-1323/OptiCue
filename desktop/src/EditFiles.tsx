import { useEffect, useRef, useState } from "react";
import { open } from "@tauri-apps/plugin-dialog";
import { Captions, ChevronRight, Film, SquarePen, X } from "lucide-react";
import { ALLOWED_EXTENSIONS } from "./logic";

const formats = ["srt", "vtt", "ass"];
export interface EditPair { media: string; subtitle: string }

// A pair can arrive in either order. Never silently attach the first match
// from a multi-file selection to an unrelated video.
export function editDrop(paths: string[], current: EditPair | null, selected: string): EditPair | null {
  const extension = (path: string) => /\.([^.\\/]+)$/.exec(path)?.[1].toLowerCase() ?? "";
  const subs = paths.filter(p => formats.includes(extension(p)));
  if (!subs.length && !current) return null;
  const videos = paths.filter(p => ALLOWED_EXTENSIONS.some(ext => extension(p) === ext));
  if (videos.length > 1 || subs.length > 1 || videos.length + subs.length !== paths.length) {
    throw new Error("Choose one video and one SRT, VTT or ASS file for Preview & Edit.");
  }
  return { media: videos[0] ?? current?.media ?? selected, subtitle: subs[0] ?? current?.subtitle ?? "" };
}

interface Props {
  pair: EditPair;
  update: (files: EditPair | null) => void;
  show: (files: EditPair) => Promise<void>;
  opening: boolean;
  error: string;
}

export function EditFiles({ pair, update, show, opening, error }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [pickerError, setPickerError] = useState("");
  useEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);
  async function choose(key: keyof EditPair) {
    setPickerError("");
    try {
      const media = key === "media";
      const file = await open({
        title: media ? "Choose a video or audio file" : "Choose a subtitle file",
        directory: false, multiple: false,
        filters: [media ? { name: "Video and audio", extensions: [...ALLOWED_EXTENSIONS] }
          : { name: "Subtitles", extensions: formats }],
      });
      if (typeof file === "string" && file) update({ ...pair, [key]: file });
    } catch (reason) { setPickerError(String(reason)); }
  }
  return <dialog ref={dialog} className="track-picker edit-files" aria-labelledby="edit-files-title"
    onCancel={e => { e.preventDefault(); if (!opening) update(null); }}>
    <header>
      <SquarePen/><h2 id="edit-files-title">Edit existing subtitles</h2>
      <button className="icon-button" aria-label="Close" disabled={opening} onClick={() => update(null)}><X/></button>
    </header>
    <p>Choose both files or drop them here together. You can edit and export without generating subtitles again.</p>
    {(["media", "subtitle"] as const).map(key =>
      <button key={key} className="pair-file" type="button" title={pair[key] || undefined}
        disabled={opening} onClick={() => void choose(key)}>
        {key === "media" ? <Film/> : <Captions/>}
        <span><small>{key === "media" ? "Video or audio" : "Subtitle file · SRT, VTT, ASS"}</small>
          <strong>{pair[key].split(/[\\/]/).pop() || (key === "media" ? "Choose video" : "Choose subtitles")}</strong>
        </span><ChevronRight/>
      </button>)}
    {(pickerError || error) && <p role="alert">{pickerError || error}</p>}
    <footer>
      <button className="app-button" disabled={opening} onClick={() => update(null)}>Cancel</button>
      <button className="app-button primary" disabled={!pair.media || !pair.subtitle || opening}
        onClick={() => void show(pair)}>{opening ? "Opening…" : "Preview & Edit"}</button>
    </footer>
  </dialog>;
}

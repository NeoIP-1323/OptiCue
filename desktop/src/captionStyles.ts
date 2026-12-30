import type { Version } from "./drafts";

export interface CaptionStyle {
  font: string;
  size: number;
  colour: string;
  bold: boolean;
  outline: boolean;
  backing: boolean;
  position: "bottom" | "centre" | "top";
}

export interface TrackStyles {
  base: CaptionStyle;
  // Only store properties that differ from the track. A gold line still follows global size changes.
  lines: Record<string, Partial<CaptionStyle>>;
}

export type JobStyles = Record<Version, TrackStyles> & { aspectRatio?: number };

export const fonts = [
  "Segoe UI", "Arial", "Georgia", "Verdana", "Trebuchet MS", "Times New Roman", "Courier New",
  "Microsoft JhengHei", "Microsoft YaHei", "Yu Gothic UI", "Meiryo", "Malgun Gothic",
];
export const defaultCaption: CaptionStyle = {
  font: "Segoe UI", size: 40, colour: "#ffffff", bold: true,
  outline: true, backing: false, position: "bottom",
};

export function styleFor(track: TrackStyles, id: number): CaptionStyle {
  return track.lines[id] ? { ...track.base, ...track.lines[id] } : track.base;
}

function differences(style: Partial<CaptionStyle>, base: CaptionStyle): Partial<CaptionStyle> {
  const result = { ...style };
  for (const key of Object.keys(result) as (keyof CaptionStyle)[]) {
    if (result[key] === base[key]) delete result[key];
  }
  return result;
}

export function hasStyle(track: TrackStyles): boolean {
  return Object.keys(track.lines).length > 0 || Object.keys(differences(track.base, defaultCaption)).length > 0;
}

// null scope means every subtitle in this language. A null change restores the chosen scope.
export function changeStyle(track: TrackStyles, id: number | null, patch: Partial<CaptionStyle> | null): TrackStyles {
  if (id !== null) {
    const lines = { ...track.lines };
    const edit = patch && differences({ ...lines[id], ...patch }, track.base);
    if (edit && Object.keys(edit).length) lines[id] = edit;
    else delete lines[id];
    return { base: track.base, lines };
  }
  if (!patch) return { base: defaultCaption, lines: {} };
  const base = { ...track.base, ...patch };
  const lines: TrackStyles["lines"] = {};
  for (const [key, old] of Object.entries(track.lines)) {
    const next = differences({ ...old, ...patch }, base);
    if (Object.keys(next).length) lines[key] = next;
  }
  return { base, lines };
}

export function styleKey(jobId: string) {
  return `subtitle:styles:v1:${jobId}`;
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function parseStyle(value: unknown): Partial<CaptionStyle> {
  const style: Partial<CaptionStyle> = {};
  if (!record(value)) return style;
  if (typeof value.font === "string" && fonts.includes(value.font)) style.font = value.font;
  if (typeof value.size === "number" && Number.isInteger(value.size) && value.size >= 24 && value.size <= 64) {
    style.size = value.size;
  }
  if (typeof value.colour === "string" && /^#[0-9a-f]{6}$/i.test(value.colour)) style.colour = value.colour.toLowerCase();
  for (const key of ["bold", "outline", "backing"] as const) {
    if (typeof value[key] === "boolean") style[key] = value[key];
  }
  if (value.position === "top" || value.position === "centre" || value.position === "bottom") {
    style.position = value.position;
  }
  return style;
}

export function parseTrack(value: unknown): TrackStyles {
  const track: TrackStyles = { base: defaultCaption, lines: {} };
  if (!record(value)) return track;
  track.base = { ...defaultCaption, ...parseStyle(value.base) };
  if (record(value.lines)) {
    for (const [id, raw] of Object.entries(value.lines)) {
      if (!/^[1-9]\d*$/.test(id) || !Number.isSafeInteger(Number(id))) continue;
      const edit = differences(parseStyle(raw), track.base);
      if (Object.keys(edit).length) track.lines[id] = edit;
    }
  }
  return track;
}

export function readStyles(jobId: string, imported?: JobStyles): JobStyles {
  let data: Record<string, unknown> = {};
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(styleKey(jobId)) ?? "null");
    if (record(saved)) data = saved;
    else if (imported) return imported;
  } catch {
    // Existing text drafts and the player work even if a style record can't be opened.
    if (imported) return imported;
  }
  const result: JobStyles = { original: parseTrack(data.original), translated: parseTrack(data.translated) };
  const ratio = data.aspectRatio;
  if (typeof ratio === "number" && Number.isFinite(ratio) && ratio > 0) result.aspectRatio = ratio;
  return result;
}

export function writeStyles(jobId: string, styles: JobStyles, imported?: JobStyles) {
  // A reset to the application default is itself an edit to a styled import.
  if (imported || hasStyle(styles.original) || hasStyle(styles.translated)) {
    localStorage.setItem(styleKey(jobId), JSON.stringify(styles));
  } else {
    localStorage.removeItem(styleKey(jobId));
  }
}

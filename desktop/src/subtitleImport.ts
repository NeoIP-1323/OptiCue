import { fonts, parseTrack, type JobStyles } from "./captionStyles";
import type { Format } from "./subtitleFiles";
import type { CueItem } from "./types";

export interface SubtitleFile { name: string; format: Format; text: string }
export interface ImportedTrack {
  name: string;
  format: Format;
  cues: CueItem[];
  styles?: JobStyles;
  warning?: string;
}

interface Row { start: number; end: number; text: string; style?: string }

function timestamp(value: string, line: number) {
  const match = /^(?:(\d+):)?([0-5]?\d):([0-5]\d)[,.](\d{1,3})$/.exec(value.trim());
  if (match) {
    const ms = ((Number(match[1] || 0) * 60 + Number(match[2])) * 60 + Number(match[3])) * 1000
      + Number(match[4].padEnd(3, "0"));
    if (Number.isSafeInteger(ms)) return ms / 1000;
  }
  throw new Error("Check the timestamp on line " + line + " in the subtitle file.");
}

function readBlocks(lines: string[], vtt: boolean): Row[] {
  const rows: Row[] = [];
  let i = 0;
  const atText = () => i < lines.length && lines[i].trim() !== "";
  if (vtt && /^WEBVTT(?:\s|$)/.test(lines[0])) {
    while (atText() && !lines[i].includes("-->")) i++;
  }
  while (i < lines.length) {
    if (!atText()) { i++; continue; }
    if (vtt && /^(?:NOTE(?:\s|$)|STYLE$|REGION$)/.test(lines[i].trim())) {
      while (atText()) i++;
      continue;
    }
    // Both formats allow a separate cue identifier. The editor assigns its
    // own numeric IDs even for alphanumeric or repeated source identifiers.
    if (!lines[i].includes("-->")) i++;
    const time = /^\s*(\S+)\s*-->\s*(\S+)(?:\s+.*)?$/.exec(lines[i] ?? "");
    if (!time) throw new Error("Expected subtitle timing on line " + (i + 1) + ".");
    const start = timestamp(time[1], i + 1), end = timestamp(time[2], i + 1);
    const first = ++i;
    while (atText()) {
      if (/^\s*\d[\d:.,]*\s*-->/.test(lines[i])) {
        throw new Error("Add a blank line between subtitles near line " + (i + 1) + ".");
      }
      i++;
    }
    rows.push({ start, end, text: lines.slice(first, i).join("\n") });
  }
  return rows;
}

function readAss(lines: string[]) {
  let section = "", width = 0, height = 0, limited = false;
  let fields: string[] = [];
  const styles = new Map<string, Record<string, string>>();
  const rows: Row[] = [];
  for (const [i, line] of lines.entries()) {
    if (/^\s*\[.*\]\s*$/.test(line)) {
      section = line.trim().toLowerCase();
      fields = [];
      continue;
    }
    const head = /^\s*(\w+):\s*/.exec(line);
    if (!head) continue;
    const key = head[1].toLowerCase(), value = line.slice(head[0].length);
    if (section === "[script info]") {
      if (key === "playresx") width = Number(value);
      if (key === "playresy") height = Number(value);
    } else if (key === "format") {
      fields = value.toLowerCase().split(",").map(f => f.trim());
    } else if (section === "[v4+ styles]" && key === "style") {
      const values = value.split(",");
      const style = Object.fromEntries(fields.map((field, j) => [field, values[j]?.trim()]));
      if (style.name) styles.set(style.name, style);
      else limited = true;
    } else if (section === "[events]" && key === "dialogue") {
      // In ASS, Text is the final field and may itself contain commas.
      if (!fields.length) fields = "layer,start,end,style,name,marginl,marginr,marginv,effect,text".split(",");
      const values = value.split(",");
      if (fields[fields.length - 1] !== "text" || values.length < fields.length
        || !fields.includes("start") || !fields.includes("end")) {
        throw new Error("Check the ASS dialogue fields on line " + (i + 1) + ".");
      }
      const start = timestamp(values[fields.indexOf("start")], i + 1);
      const end = timestamp(values[fields.indexOf("end")], i + 1);
      const style = values[fields.indexOf("style")]?.trim() || "Default";
      // Decode OptiCue's escaped braces and word joiner in one pass so literal
      // ASS commands in a subtitle cannot become live formatting instructions.
      const text = values.slice(fields.length - 1).join(",")
        .replace(/\\([{}])|\{\\[^}]*\}|\\([Nnh])|\\\u2060(?=[Nnh])/g, (raw, brace, control) => {
          if (brace) return brace;
          if (control) return control === "h" ? "\u00a0" : "\n";
          if (raw.startsWith("\\")) return "\\";
          limited = true;
          return "";
        });
      rows.push({ start, end, text, style });
    }
  }
  const presets = new Map<string, object>();
  for (const [name, s] of styles) {
    const colour = /^&H(?:[0-9a-f]{2})?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})&?$/i.exec(s.primarycolour);
    const size = Math.round(Number(s.fontsize) * 720 / (height || 720));
    const border = Number(s.borderstyle);
    if (!fonts.includes(s.fontname) || !colour || !(size >= 24 && size <= 64)
      || !["2", "5", "8"].includes(s.alignment) || +s.italic || +s.underline || +s.strikeout) limited = true;
    presets.set(name, {
      font: s.fontname, size: Math.max(24, Math.min(64, size)),
      colour: colour && "#" + colour[3] + colour[2] + colour[1],
      bold: Number(s.bold) !== 0, outline: border !== 3 && Number(s.outline) > 0,
      backing: border === 3 || border === 4,
      position: +s.alignment >= 7 ? "top" : +s.alignment >= 4 ? "centre" : "bottom",
    });
  }
  return { rows, presets, limited, aspectRatio: width > 0 && height > 0 ? width / height : undefined };
}

export function parseSubtitleFile({ name, format, text }: SubtitleFile): ImportedTrack {
  const lines = text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n").split("\n");
  const ass = format === "ass" ? readAss(lines) : undefined;
  const rows = ass?.rows ?? readBlocks(lines, format === "vtt");
  if (!rows.length) throw new Error("No subtitle lines found. Choose an SRT, VTT or ASS file with timed dialogue.");
  const overrides: Record<number, object> = {};
  // Selecting and splitting a line assumes one active cue at a time. Never
  // shorten or merge simultaneous dialogue behind the user's back.
  rows.sort((a, b) => a.start - b.start);
  const cues = rows.map((row, i) => {
    const id = i + 1;
    if (row.end <= row.start) throw new Error("Subtitle #" + id + " must end after it starts.");
    if (i && row.start < rows[i - 1].end) {
      throw new Error("Subtitles #" + i + " and #" + id + " overlap. Choose a single track without overlapping lines.");
    }
    if (row.text.split("\n").some(line => !line.trim())) throw new Error("Subtitle #" + id + " has an empty line.");
    if (ass && row.style) {
      const style = ass.presets.get(row.style);
      if (!style) ass.limited = true;
      else if (row.style !== "Default") overrides[id] = style;
    }
    return { id, start: row.start, end: row.end, original_text: row.text };
  });
  const result: ImportedTrack = { name, format, cues };
  if (ass) {
    result.styles = {
      original: parseTrack({ base: ass.presets.get("Default"), lines: overrides }),
      translated: parseTrack(null), aspectRatio: ass.aspectRatio,
    };
    if (ass.limited) result.warning = "Only supported ASS styles will be kept. Export a new copy to preserve the source.";
  }
  return result;
}

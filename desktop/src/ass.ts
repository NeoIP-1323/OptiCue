import { styleFor, type CaptionStyle, type TrackStyles } from "./captionStyles";
import { cueText, type TrackChoice } from "./drafts";
import type { CueItem } from "./types";

const HEIGHT = 720;
const ALIGNMENT = { bottom: 2, centre: 5, top: 8 };
export const BILINGUAL_SECONDARY_SCALE = 0.72;

function centiseconds(seconds: number): number {
  // Keep half-way millisecond values such as 1.005 on the right side of rounding.
  return Math.round((seconds + seconds * Number.EPSILON) * 100);
}

function timestamp(cs: number): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return Math.floor(cs / 360000) + ":" + two(Math.floor(cs / 6000) % 60) + ":"
    + two(Math.floor(cs / 100) % 60) + "." + two(cs % 100);
}

function assText(text: string): string {
  // Keep literal \N, \n and \h in paths or spoken text from becoming ASS
  // controls. A zero-width word joiner separates the slash from the letter.
  return text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "")
    .replace(/\\(?=[Nnh])/g, "\\\u2060")
    .replace(/[{}]/g, "\\$&")
    .replace(/\r\n?|\n|\u2028|\u2029/g, "\\N");
}

function styleFields(s: CaptionStyle, width: number): string {
  // ASS style colours use inverted alpha, then blue, green, red.
  const colour = "&H00" + (s.colour.slice(5, 7) + s.colour.slice(3, 5) + s.colour.slice(1, 3)).toUpperCase();
  const font = s.font.replace(/[,\u0000-\u001F\u2028\u2029]/g, " ").trim() || "Segoe UI";
  const horizontal = Math.round(width * 0.04);
  const box = "&H33251410";
  // Standard box mode uses OutlineColour for the entire rectangle. libass's
  // mode 4 keeps the outline and draws a separate box using BackColour.
  const border = !s.backing ? 1 : s.outline ? 4 : 3;
  const stroke = s.outline ? s.size / 20 : s.backing ? s.size / 10 : 0;
  return [
    font, s.size, colour, colour, border === 3 ? box : "&H00000000", box,
    s.bold ? -1 : 0, 0, 0, 0, 100, 100, 0, 0, border, stroke, border === 4 ? s.size / 10 : 0,
    ALIGNMENT[s.position], horizontal, horizontal, Math.round(HEIGHT * 0.07), 1,
  ].join(",");
}

export function formatAss(
  cues: CueItem[], version: TrackChoice, styles: TrackStyles,
  aspectRatio?: number, duration?: number, secondaryStyles?: TrackStyles,
): string {
  const scaled = Math.round((aspectRatio ?? 16 / 9) * HEIGHT);
  const width = Number.isSafeInteger(scaled) && scaled > 0 && scaled <= 2147483647 ? scaled : 1280;
  const bilingual = version === "bilingual";
  const secondaryTrack = secondaryStyles ?? styles;
  const names = new Map<string, string>();
  function nameFor(style: CaptionStyle, preferred?: string): string {
    const fields = styleFields(style, width);
    const known = names.get(fields);
    if (known) return known;
    const taken = new Set(names.values());
    let name: string;
    if (names.size === 0) {
      name = "Default";
    } else if (preferred && !taken.has(preferred)) {
      name = preferred;
    } else {
      let n = names.size;
      while (taken.has("LineStyle" + n)) n++;
      name = "LineStyle" + n;
    }
    names.set(fields, name);
    return name;
  }
  nameFor(styles.base);
  if (bilingual) {
    nameFor({
      ...secondaryTrack.base,
      size: Math.max(18, Math.round(secondaryTrack.base.size * BILINGUAL_SECONDARY_SCALE)),
      position: styles.base.position,
    }, "Secondary");
  }
  const lastTick = duration === undefined ? Infinity : Math.floor((duration + duration * Number.EPSILON) * 100);
  let previousEnd = 0;
  const events = cues.map((cue, index) => {
    const start = centiseconds(cue.start);
    if (!Number.isSafeInteger(start) || cue.start < 0 || !Number.isSafeInteger(centiseconds(cue.end))
      || cue.end <= cue.start || (index > 0 && cue.start < cues[index - 1].end)
      || (duration !== undefined && cue.end > duration + .000001)) {
      throw new Error("Check the timing of subtitle #" + (index + 1) + " before exporting.");
    }
    // A short line may take one full tick only if that tick is free.
    const end = Math.min(lastTick, Math.max(start + 1, centiseconds(cue.end)));
    if (start < previousEnd || !Number.isSafeInteger(end) || end <= start) {
      throw new Error("ASS needs 10 ms per subtitle. Check subtitle #" + (start < previousEnd ? index : index + 1)
        + " or export as SRT or VTT to keep millisecond timing.");
    }
    previousEnd = end;
    const primaryStyle = styleFor(styles, cue.id);
    const style = nameFor(primaryStyle);
    let text: string;
    if (bilingual) {
      const primary = assText(cueText(cue, "translated"));
      const secondary = assText(cueText(cue, "original"));
      if (primary.split("\\N").some(line => !line.trim()) || secondary.split("\\N").some(line => !line.trim())) {
        throw new Error("Remove the empty line in subtitle #" + (index + 1) + " before exporting.");
      }
      const secBase = styleFor(secondaryTrack, cue.id);
      const secStyle = nameFor({
        ...secBase,
        size: Math.max(18, Math.round(secBase.size * BILINGUAL_SECONDARY_SCALE)),
        position: primaryStyle.position,
      }, "Secondary");
      text = primary + "\\N{\\r" + secStyle + "}" + secondary;
    } else {
      text = assText(cueText(cue, version));
      if (text.split("\\N").some(line => !line.trim())) {
        throw new Error("Remove the empty line in subtitle #" + (index + 1) + " before exporting.");
      }
    }
    return "Dialogue: 0," + timestamp(start) + "," + timestamp(end) + "," + style
      + ",,0,0,0,," + text;
  });
  return [
    "\uFEFF[Script Info]",
    "ScriptType: v4.00+",
    "PlayResX: " + width,
    "PlayResY: " + HEIGHT,
    "ScaledBorderAndShadow: yes",
    "WrapStyle: 1",
    "",
    "[V4+ Styles]",
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
    ...Array.from(names, ([fields, name]) => "Style: " + name + "," + fields),
    "",
    "[Events]",
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ...events,
    "",
  ].join("\r\n");
}

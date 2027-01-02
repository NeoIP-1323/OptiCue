import { formatTimestamp } from "./logic";
import type { SplitProposal } from "./splitTiming";
import type { CueItem } from "./types";

export type Version = "original" | "translated";
export type TrackChoice = Version | "bilingual";
// Each track can have its own cuts. The generated cue and the other language
// stay intact. Start times are absolute and adjacent parts share a boundary.
interface Part { id: number; start: number; text: string; join: string }
type Edit = Partial<Record<Version, string>> & {
  parts?: Partial<Record<Version, Part[]>>;
  // The editor can revisit AI changes while protecting manual text on later passes.
  assistant?: Partial<Record<Version, true>>;
};
export type Draft = Record<string, Edit>;

export function draftKey(jobId: string): string {
  return `subtitle:draft:v1:${jobId}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validParts(value: unknown, id: number): value is Part[] {
  if (!Array.isArray(value) || value.length < 2) return false;
  const seen = new Set<number>();
  let previous = -1;
  for (const part of value) {
    if (!isRecord(part) || typeof part.id !== "number" || !Number.isSafeInteger(part.id)
      || part.id <= 0 || seen.has(part.id) || typeof part.start !== "number" || !Number.isFinite(part.start)
      || part.start < 0 || previous >= part.start || typeof part.text !== "string"
      || typeof part.join !== "string" || /\S/.test(part.join)) return false;
    previous = part.start;
    seen.add(part.id);
  }
  return value[0].id === id;
}

export function readDraft(jobId: string): Draft {
  const draft: Draft = {};
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(draftKey(jobId)) ?? "{}");
    if (!isRecord(saved)) return draft;
    for (const [key, value] of Object.entries(saved)) {
      if (!/^[1-9]\d*$/.test(key) || !Number.isSafeInteger(Number(key)) || !isRecord(value)) continue;
      const edit: Draft[string] = {};
      if (typeof value.original === "string") edit.original = value.original;
      if (typeof value.translated === "string") edit.translated = value.translated;
      if (isRecord(value.assistant)) {
        for (const version of ["original", "translated"] as const) {
          if (edit[version] !== undefined && value.assistant[version] === true) {
            (edit.assistant ??= {})[version] = true;
          }
        }
      }
      if (isRecord(value.parts)) {
        for (const version of ["original", "translated"] as const) {
          const parts = value.parts[version];
          if (validParts(parts, Number(key))) (edit.parts ??= {})[version] = parts;
        }
      }
      if (Object.keys(edit).length) draft[key] = edit;
    }
  } catch {
    // Corrupt or inaccessible local data must not prevent opening the generated subtitles.
  }
  return draft;
}

export function writeDraft(jobId: string, draft: Draft): void {
  // Let the editor surface write failures, including quota errors.
  const key = draftKey(jobId);
  if (Object.keys(draft).length) localStorage.setItem(key, JSON.stringify(draft));
  else localStorage.removeItem(key);
}

export function cueText(cue: CueItem, version: Version): string {
  return version === "original" ? cue.corrected_text ?? cue.original_text : cue.translated_text ?? "";
}

export function bilingualText(cue: CueItem): string {
  const primary = cueText(cue, "translated");
  const secondary = cueText(cue, "original");
  if (primary.trim() && secondary.trim()) return `${primary}\n${secondary}`;
  return primary.trim() ? primary : secondary;
}

export function setDraftTexts(draft: Draft, version: Version, updates: {
  base: CueItem; text: string; assistant?: boolean;
}[]): Draft {
  const next = { ...draft };
  for (const { base, text, assistant } of updates) {
    removeText(next, base.id, version);
    if (text === cueText(base, version)) continue;
    const edit = next[base.id] ??= {};
    edit[version] = text;
    if (assistant) edit.assistant = { ...edit.assistant, [version]: true };
  }
  return next;
}

export function setDraftText(draft: Draft, base: CueItem, version: Version, text: string): Draft {
  return setDraftTexts(draft, version, [{ base, text }]);
}

export function hasEdits(draft: Draft, version: TrackChoice): boolean {
  if (version === "bilingual") return hasEdits(draft, "translated") || hasEdits(draft, "original");
  return Object.values(draft).some(edit => edit[version] !== undefined || edit.parts?.[version]);
}

// Use the active track's timeline. The second language is only context for the
// matching interval, never duplicated in that language's own export.
export function applyDraft(cues: CueItem[], draft: Draft, version: Version = "original", edits = true): CueItem[] {
  const output: CueItem[] = [];
  const other = version === "original" ? "translated" : "original";
  for (const cue of cues) {
    const item = draft[cue.id];
    if (!item) { output.push(cue); continue; }
    const valid = (parts?: Part[]) => parts && parts[0].start === cue.start
      && parts[parts.length - 1].start < cue.end ? parts : undefined;
    const parts = valid(item.parts?.[version]);
    const context = valid(item.parts?.[other]);
    if (!parts && !context) {
      if (!edits) { output.push(cue); continue; }
      const result = { ...cue };
      if (item.original !== undefined) result.corrected_text = item.original;
      if (item.translated !== undefined) result.translated_text = item.translated;
      output.push(result);
      continue;
    }
    const rows = parts ?? [{ id: cue.id, start: cue.start, text: cueText(cue, version) }];
    rows.forEach((row, index) => {
      const end = rows[index + 1]?.start ?? cue.end;
      const text = (edits ? draft[row.id]?.[version] : undefined) ?? row.text;
      const reference = context
        ? context.filter((p, i) => p.start < end && (context[i + 1]?.start ?? cue.end) > row.start)
          .map((p, i) => (i ? p.join : "") + ((edits ? draft[p.id]?.[other] : undefined) ?? p.text)).join("")
        : (edits ? item[other] : undefined) ?? cueText(cue, other);
      output.push({
        ...cue, id: row.id, source_id: parts ? cue.id : undefined, start: row.start, end,
        corrected_text: version === "original" ? text : reference,
        translated_text: version === "translated" ? text : reference,
        words: parts ? cue.words?.filter(w => (index === 0 || w.start >= row.start)
          && (index === rows.length - 1 || w.start < end)) : cue.words,
      });
    });
  }
  return output;
}

function nextId(cues: CueItem[], draft: Draft): number {
  let last = cues.reduce((max, c) => Math.max(max, c.id), 0);
  for (const edit of Object.values(draft)) {
    for (const parts of Object.values(edit.parts ?? {})) {
      for (const part of parts) last = Math.max(last, part.id);
    }
  }
  return last + 1;
}

function removeText(draft: Draft, id: number, version: Version) {
  const edit = { ...draft[id] };
  delete edit[version];
  if (edit.assistant?.[version]) {
    edit.assistant = { ...edit.assistant };
    delete edit.assistant[version];
    if (!Object.keys(edit.assistant).length) delete edit.assistant;
  }
  if (Object.keys(edit).length) draft[id] = edit;
  else delete draft[id];
}

export function splitLine(cues: CueItem[], draft: Draft, line: CueItem, version: Version, split: SplitProposal) {
  const source = line.source_id ?? line.id;
  const id = nextId(cues, draft);
  const full = cueText(line, version);
  const raw = full.trim();
  const join = raw.slice(split.before.length, raw.length - split.after.length);
  const rows = [...(draft[source]?.parts?.[version] ?? [{ id: source, start: line.start, text: raw, join: "" }])];
  const i = rows.findIndex(p => p.id === line.id);
  if (i < 0 || !split.before || !split.after || raw !== split.before + join + split.after || /\S/.test(join)
    || !(split.time > line.start && split.time < line.end)) throw new Error("Select a valid split inside this line.");
  rows.splice(i, 1, { ...rows[i], text: full.slice(0, full.length - full.trimStart().length) + split.before },
    { id, start: split.time, text: split.after + full.slice(full.trimEnd().length), join });
  const next = { ...draft };
  removeText(next, line.id, version);
  next[source] = { ...next[source], parts: { ...next[source]?.parts, [version]: rows } };
  return { draft: next, id };
}

// IDs of inserted parts increase monotonically. Merge the last cut in the track
// using the current text so undo never discards edits made after splitting.
export function lastSplit(draft: Draft, version: Version) {
  let last: { source: number; id: number; left: number } | undefined;
  for (const entry of Object.values(draft)) {
    const rows = entry.parts?.[version];
    if (!rows) continue;
    for (let i = 1; i < rows.length; i++) {
      if (!last || rows[i].id > last.id) last = { source: rows[0].id, id: rows[i].id, left: rows[i-1].id };
    }
  }
  return last;
}

export function undoSplit(cues: CueItem[], draft: Draft, version: Version) {
  const last = lastSplit(draft, version);
  if (!last) return draft;
  const base = cues.find(c => c.id === last.source);
  if (!base) return draft;
  const rows = [...draft[last.source].parts![version]!];
  const i = rows.findIndex(p => p.id === last.id);
  const [left, right] = rows.slice(i - 1, i + 1);
  const merged = (draft[left.id]?.[version] ?? left.text) + right.join + (draft[right.id]?.[version] ?? right.text);
  const next = { ...draft };
  removeText(next, right.id, version);
  removeText(next, left.id, version);
  const parts = { ...next[last.source].parts };
  if (rows.length === 2) {
    delete parts[version];
    next[last.source] = { ...next[last.source], parts };
    if (!Object.keys(parts).length) delete next[last.source].parts;
    return setDraftText(next, base, version, merged);
  }
  rows.splice(i - 1, 2, { ...left, text: merged });
  next[last.source] = { ...next[last.source], parts: { ...parts, [version]: rows } };
  return next;
}

export function formatSubtitles(cues: CueItem[], version: TrackChoice, format: "srt" | "vtt"): string {
  const vtt = format === "vtt";
  const stamp = (seconds: number) => formatTimestamp(seconds).replace(",", vtt ? "." : ",");
  const blocks = cues.map((cue, i) => {
    const index = vtt ? "" : `${i + 1}\n`;
    const raw = version === "bilingual" ? bilingualText(cue) : cueText(cue, version);
    const text = raw.replace(/\r\n?/g, "\n");
    return `${index}${stamp(cue.start)} --> ${stamp(cue.end)}\n${text}\n`;
  });
  return (vtt ? "WEBVTT\n\n" : "") + blocks.join("\n");
}

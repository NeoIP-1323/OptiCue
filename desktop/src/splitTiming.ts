/// <reference lib="es2022.intl" />
import type { Version } from "./drafts";
import type { CueItem } from "./types";

export interface SplitProposal {
  before: string;
  after: string;
  time: number;
  timing: "word" | "estimate";
}

const grapheme = new Intl.Segmenter(undefined, { granularity: "grapheme" });
const word = new Intl.Segmenter(undefined, { granularity: "word" });
const cjk = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
const content = /[\p{L}\p{N}\p{S}]/u;
const minimumMs = 60;

// DOM carets use UTF-16 offsets. Segmenter returns the same offsets without
// allowing cuts inside a combining sequence, a surrogate pair or a joined emoji.
function boundaries(text: string) {
  const letters = Array.from(grapheme.segment(text));
  const starts = new Set(Array.from(word.segment(text), part => part.index));
  const total = letters.filter(part => content.test(part.segment)).length;
  const cuts: { index: number; fraction: number }[] = [];
  let left = 0;
  for (let i = 1; i < letters.length; i++) {
    const prev = letters[i - 1].segment;
    const { index, segment: next } = letters[i];
    if (content.test(prev)) left++;
    if (!left || left === total) continue;
    // A CJK word can span several independently timed characters.
    if (!starts.has(index) && !cjk.test(prev + next) && !/^\s+$/u.test(prev + next)) continue;
    if (/^[\p{Ps}\p{Pi}¿¡]/u.test(prev) || /^[\p{Pe}\p{Pf},.!?:;，。！？：；、…]/u.test(next)) continue;
    if (/^[-‐‑]$/u.test(next) || /^[-‐‑]$/u.test(prev)) continue;
    cuts.push({ index, fraction: left / total });
  }
  return cuts;
}

export function suggestCaret(text: string, fraction: number): number | null {
  if (!Number.isFinite(fraction)) return null;
  let distance = Infinity;
  let index: number | null = null;
  for (const cut of boundaries(text)) {
    const delta = Math.abs(cut.fraction - fraction);
    // Prefer the beginning of the next word over the end of the previous one.
    if (delta <= distance) {
      distance = delta;
      index = cut.index;
    }
  }
  return index;
}

function normal(text: string): string {
  return text.normalize("NFKC").toLowerCase().replace(/[\s\p{P}\p{Cf}]/gu, "");
}

// Check the whole spoken sequence, not just the next token. This disambiguates
// repeated words and avoids claiming ASR precision after a wording change.
function wordStart(cue: CueItem, before: string, after: string): number | undefined {
  if (!Array.isArray(cue.words)) return;
  const prefix = normal(before);
  let transcript = "";
  let previous = -Infinity;
  let start: number | undefined;
  for (const token of cue.words) {
    if (typeof token?.text !== "string") return;
    const text = normal(token.text);
    if (!text) continue;
    if ((token.timing !== undefined && token.timing !== "measured")
      || !Number.isFinite(token.start) || !Number.isFinite(token.end)
      || token.start < cue.start - .001 || token.end > cue.end + .001
      || token.start <= previous || token.end <= token.start) return;
    if (transcript === prefix) start = token.start;
    transcript += text;
    previous = token.start;
  }
  return transcript === prefix + normal(after) ? start : undefined;
}

export function splitProposal(text: string, caret: number, cue: CueItem, version: Version): SplitProposal | null {
  if (!Number.isFinite(cue.start) || !Number.isFinite(cue.end) || cue.start < 0) return null;
  const earliest = Math.ceil(cue.start * 1000 - 1e-6) + minimumMs;
  const latest = Math.floor(cue.end * 1000 + 1e-6) - minimumMs;
  if (latest < earliest) return null;
  const cut = boundaries(text).find(candidate => candidate.index === caret);
  if (!cut) return null;
  const before = text.slice(0, caret).trim();
  const after = text.slice(caret).trim();
  const start = version === "original" ? wordStart(cue, before, after) : undefined;
  if (start !== undefined && start >= earliest / 1000 && start <= latest / 1000) {
    return { before, after, time: Math.round(start * 1000) / 1000, timing: "word" };
  }
  const estimate = Math.round((cue.start + cut.fraction * (cue.end - cue.start)) * 1000);
  return { before, after, time: Math.max(earliest, Math.min(latest, estimate)) / 1000, timing: "estimate" };
}

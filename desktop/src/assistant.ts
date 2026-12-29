import { applyDraft, cueText, setDraftTexts, type Draft, type Version } from "./drafts";
import type { CueItem } from "./types";

export type Scope = "all" | "selected" | "range";
interface Selection {
  scope: Scope;
  selected: number;
  start: number;
  end: number;
  protect: boolean;
}
interface Line {
  id: number;
  text: string;
  source: string;
  editable: boolean;
}
export interface Batch { version: Version; instruction: string; lines: Line[] }
interface Answer { id: number; text: string; reason: string }
export type Reply = { changes: Answer[] };
export interface Proposal extends Answer {
  index: number;
  start: number;
  end: number;
  before: string;
  source: string;
  wasAI: boolean;
}

export function parseTime(value: string): number {
  const stamp = value.trim().replace(",", ".");
  if (!/^(?:(?:\d+:)?\d+:)?\d+(?:\.\d{1,3})?$/.test(stamp)) return NaN;
  const parts = stamp.split(":").map(Number);
  if (parts.slice(1).some(n => n >= 60)) return NaN;
  return parts.reduce((n, p) => n * 60 + p, 0);
}

export function selectLines(cues: CueItem[], draft: Draft, version: Version, selection: Selection) {
  let protectedCount = 0, skipped = 0;
  const indices: number[] = [];
  const { scope, selected, start, end, protect } = selection;
  const first = scope === "selected" ? selected : 0;
  const stop = scope === "selected" ? selected + 1 : cues.length;
  for (let i = first; i < stop; i++) {
    const cue = cues[i];
    if (!cue || (scope === "range" && !(cue.start < end && cue.end > start))) continue;
    const edit = draft[cue.id];
    if (protect && (cue.source_id != null || (edit?.[version] !== undefined && !edit.assistant?.[version]))) {
      protectedCount++;
    } else if (!cueText(cue, version).trim() || cueText(cue, version).length > 768) {
      skipped++;
    } else indices.push(i);
  }
  return { indices, protectedCount, skipped };
}

// Each request uses a contiguous portion of the same snapshot. Include protected
// lines and two adjacent lines as read-only context, never as edit targets.
function* batches(cues: CueItem[], indices: number[], version: Version) {
  for (let offset = 0; offset < indices.length;) {
    const first = indices[offset];
    const targets = new Map<number, number>();
    while (offset < indices.length && indices[offset] < first + 8) {
      const i = indices[offset++];
      targets.set(cues[i].id, i);
    }
    const lines: Line[] = [];
    for (let i = Math.max(0, first - 2); i <= Math.min(cues.length - 1, indices[offset - 1] + 2); i++) {
      const row = cues[i];
      lines.push({
        id: row.id,
        text: cueText(row, version).slice(0, 768),
        source: cueText(row, "original").slice(0, 768),
        editable: targets.has(row.id),
      });
    }
    yield { lines, targets };
  }
}

export async function requestEdits(
  cues: CueItem[], draft: Draft, version: Version, indices: number[], instruction: string,
  send: (batch: Batch) => Promise<Reply>, signal: AbortSignal,
  progress: (done: number, changes: number) => void,
): Promise<Proposal[]> {
  const proposals: Proposal[] = [];
  let done = 0;
  for (const { lines, targets } of batches(cues, indices, version)) {
    if (signal.aborted) return [];
    const reply = await send({ version, instruction, lines });
    if (signal.aborted) return [];
    done += targets.size;
    for (const change of reply.changes) {
      const index = targets.get(change.id);
      if (index === undefined || !change.text.trim()) throw new Error("Invalid assistant edit. Try again.");
      targets.delete(change.id);
      const row = cues[index];
      const before = cueText(row, version);
      if (before.trim() === change.text.trim()) continue;
      proposals.push({
        ...change, before, index, start: row.start, end: row.end,
        source: cueText(row, "original"), wasAI: !!draft[row.id]?.assistant?.[version],
      });
    }
    progress(done, proposals.length);
  }
  return proposals.sort((a, b) => a.index - b.index);
}

// Re-check the live draft immediately before one atomic write. Keep later edits,
// newly split lines, timings, styles and the other language intact even on undo.
export function commitEdits(
  generated: CueItem[], draft: Draft, version: Version, changes: Proposal[], undo = false,
) {
  const current = applyDraft(generated, draft, version);
  const base = applyDraft(generated, draft, version, false);
  const byId = new Map(current.map((row, i) => [row.id, i]));
  const applied: Proposal[] = [];
  const updates = [];
  for (const change of changes) {
    const i = byId.get(change.id);
    if (i == null) continue;
    const row = current[i];
    if (change.start !== row.start || change.end !== row.end) continue;
    if (cueText(row, version) !== (undo ? change.text : change.before)) continue;
    if (!undo && (cueText(row, "original") !== change.source
      || !!draft[change.id]?.assistant?.[version] !== change.wasAI)) continue;
    if (undo && draft[change.id]?.[version] !== undefined && !draft[change.id]?.assistant?.[version]) continue;
    applied.push(change);
    updates.push({ base: base[i], text: undo ? change.before : change.text, assistant: !undo || change.wasAI });
  }
  return { applied, draft: setDraftTexts(draft, version, updates) };
}

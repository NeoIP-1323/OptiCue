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
export interface Reply {
  changes: Answer[];
  skipped_ids?: number[];
  retry_count?: number;
  interrupted?: boolean;
}
export interface ReviewProgress {
  done: number;
  changes: number;
  skipped: number;
  retries: number;
}
export interface ReviewResult {
  proposals: Proposal[];
  skipped: number[]; // Display positions in the snapshot, not database IDs.
  retries: number;
  unchecked: number;
  interruption?: string;
}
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

// Discard both copies of a duplicate. An unexpected ID cannot authorize an
// edit to a neighbour or invalidate a valid edit to another line.
function readChanges(reply: Reply, targets: Map<number, number>) {
  const answers = new Map<number, Answer>();
  const failed = new Set(Array.isArray(reply?.skipped_ids) ? reply.skipped_ids : []);
  let unknown = !Array.isArray(reply?.changes);
  for (const change of unknown ? [] : reply.changes) {
    if (!targets.has(change?.id)) {
      unknown = true;
      continue;
    }
    const { id } = change;
    const text = typeof change.text === "string" ? change.text.replace(/\r\n/g, "\n").trim() : "";
    const reason = typeof change.reason === "string" ? change.reason.trim() : "";
    if (answers.has(id) || !text || !reason || [...text].length > 768 || [...reason].length > 512
      || /-->|\d{2}:\d{2}[.,]\d{3}|[\x00-\x08\x0b-\x1f]|\n[ \t]*\n/.test(text)) {
      failed.add(id);
    } else answers.set(id, { id, text, reason });
  }
  // An omitted line normally means "unchanged". With a malformed or
  // unidentifiable edit we cannot assume that for the unresolved lines.
  if (unknown) for (const id of targets.keys()) if (!answers.has(id)) failed.add(id);
  return { answers, failed };
}

export async function requestEdits(
  cues: CueItem[], draft: Draft, version: Version, indices: number[], instruction: string,
  send: (batch: Batch) => Promise<Reply>, signal: AbortSignal,
  progress: (status: ReviewProgress) => void,
): Promise<ReviewResult> {
  const proposals: Proposal[] = [];
  const skipped: number[] = [];
  let done = 0, retries = 0;
  let interruption: string | undefined;

  async function check(lines: Line[], targets: Map<number, number>, isolated = false) {
    let reply: Reply;
    try {
      reply = await send({ version, instruction, lines });
    } catch (error) {
      if (signal.aborted) return;
      const message = (error instanceof Error ? error.message : String(error)).trim();
      if (!/\bHTTP 502\b|\b502 Bad Gateway\b|Couldn't validate the proposed edits/i.test(message)) {
        interruption = message || "The subtitle service stopped responding.";
        return;
      }
      // Older services can reject the entire group. Only on that path,
      // give each target one isolated attempt with read-only neighbours.
      if (!isolated) {
        for (const index of targets.values()) {
          if (signal.aborted || interruption) break;
          const [single] = batches(cues, [index], version);
          retries++;
          await check(single.lines, single.targets, true);
        }
        return;
      }
      reply = { changes: [], skipped_ids: [...targets.keys()] };
    }
    if (signal.aborted) return;
    const extra = reply?.retry_count ?? 0;
    if (Number.isSafeInteger(extra) && extra > 0) retries += extra;
    const { answers, failed } = readChanges(reply, targets);
    for (const [id, index] of targets) {
      if (failed.has(id)) {
        skipped.push(index + 1);
        continue;
      }
      const change = answers.get(id);
      if (!change) continue;
      const row = cues[index];
      const before = cueText(row, version);
      if (before.trim() === change.text) continue;
      proposals.push({
        ...change, before, index, start: row.start, end: row.end,
        source: cueText(row, "original"), wasAI: !!draft[row.id]?.assistant?.[version],
      });
    }
    done += targets.size;
    progress({ done, changes: proposals.length, skipped: skipped.length, retries });
    if (reply?.interrupted) interruption = "The language model became unavailable.";
  }

  for (const { lines, targets } of batches(cues, indices, version)) {
    if (signal.aborted || interruption) break;
    await check(lines, targets);
  }
  if (signal.aborted) return { proposals: [], skipped: [], retries: 0, unchecked: indices.length };
  return { proposals, skipped, retries, unchecked: indices.length - done + skipped.length, interruption };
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

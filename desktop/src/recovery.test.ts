import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { RecoveryBar } from "./RecoveryBar";
import { dismissJob, elapsedForJob, isProcessing, offlineMedia, readLastJob, rememberJob } from "./recovery";
import { readDraft, draftKey } from "./drafts";
import type { JobView } from "./types";

const item = {id: "job_8901", path: "D:\\Movies\\旅.mkv"};
const job: JobView = {job_id: item.id, status: "failed", original_filename: "旅.mkv",
  can_retry: true, stage: "transcribing", percent: 30, target_language: "en", planned_stages: [],
  created_at: "2025-01-01T00:00:00+00:00", attempt_at: "2025-01-01T00:01:00+00:00",
  updated_at: "2025-01-01T00:02:00+00:00"};

beforeEach(() => {
  const data = new Map<string,string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
    removeItem: (key: string) => data.delete(key),
  });
});
afterEach(() => vi.unstubAllGlobals());

describe("last desktop job", () => {
  it("recalls the same job ID and leaves drafts alone when the reminder is dismissed", () => {
    rememberJob(item);
    localStorage.setItem(draftKey(item.id), JSON.stringify({"1": {original: "Edited"}}));
    expect(readLastJob()).toEqual(item);
    dismissJob("job_older");
    expect(readLastJob()).toEqual(item);
    dismissJob(item.id);
    expect(readLastJob()).toBeNull();
    expect(readDraft(item.id)["1"].original).toBe("Edited");
  });
  it("ignores invalid IDs and unavailable storage", () => {
    rememberJob({...item, id: "job_../oops"});
    expect(readLastJob()).toBeNull();
    vi.stubGlobal("localStorage", null);
    expect(() => rememberJob(item)).not.toThrow();
    expect(readLastJob()).toBeNull();
  });
  it("reconnects active work and stops time on terminal results", () => {
    const now = Date.parse("2025-01-01T00:10:00Z");
    expect(isProcessing(job)).toBe(false);
    expect(elapsedForJob(job, now)).toBe(60);
    for (const status of ["queued", "running"]) {
      expect(isProcessing({...job, status})).toBe(true);
      expect(elapsedForJob({...job, status}, now)).toBe(540);
    }
    expect(elapsedForJob({...job, updated_at: "malformed"}, now)).toBe(0);
  });
  it("does not send offline paths to the editor or video-folder export", () => {
    expect(offlineMedia({...job, original_filename: item.path})).toMatchObject({
      name: "旅.mkv", path: "", stem: "旅", extension: ".mkv",
    });
  });
  it("offers retry solely for verifiable failures on the correct job", () => {
    const render = (failed: JobView) => renderToStaticMarkup(createElement(RecoveryBar, {
      ready: true, interrupted: failed, currentPath: item.path, reconnect: vi.fn(), startOver: vi.fn(),
    }));
    const html = render({...job, error: "Model unavailable"});
    expect(html).toContain("Retry from saved work");
    expect(html).toContain("Model unavailable");
    expect(html).not.toContain("D:\\Movies");
    expect(render({...job,can_retry:false})).not.toContain("Retry from saved work");
  });
  it("keeps deliberately stopped jobs idle and offers separate choices", () => {
    const stopped = {...job, status: "cancelled"};
    expect(isProcessing(stopped)).toBe(false);
    const render = (can_retry: boolean) => renderToStaticMarkup(createElement(RecoveryBar, {
      ready: true, interrupted: {...stopped, can_retry}, currentPath: item.path,
      reconnect: vi.fn(), startOver: vi.fn(),
    }));
    const html = render(true);
    expect(html).toContain("Stopped at 30%");
    expect(html).toContain("Resume from saved work");
    expect(html).toContain("Start over");
    expect(html).not.toContain("Retry from saved work");
    expect(render(false)).not.toContain("Resume from saved work");
    expect(render(false)).toContain("Start over");
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { save } from "@tauri-apps/plugin-dialog";
import { observeJob } from "./Progress";
import { saveSubtitles } from "./subtitleFiles";
import type { JobView } from "./types";

vi.mock("@tauri-apps/api/core", () => ({invoke: vi.fn()}));
vi.mock("@tauri-apps/plugin-dialog", () => ({save: vi.fn()}));

const job: JobView = {
  job_id: "job_42", status: "running", stage: "transcribing", percent: 23.5,
  target_language: "zh-Hant", planned_stages: ["extracting","transcribing","translating","double-checking"],
  downloads: {translated_srt: "/translated.srt", original_vtt: "/original.vtt"},
};
const media = {name:"episode.mp4",stem:"episode",extension:".mp4",path:"episode.mp4",size_bytes:1024};
const lines = [{id:7, start:2, end:4, original_text:"ひかり", translated_text:"光"}];
const draft = {7:{translated:"光號"}};

describe("job response, stage and progress clocks", () => {
  it("keeps a responsive API separate from forward progress", () => {
    const start = observeJob(null, job, 1000);
    const waiting = observeJob(start, job, 50000);
    expect(waiting).toMatchObject({received:50000, moved:1000, entered:1000});
    const step = observeJob(waiting, {...job, percent:23.6}, 51000);
    expect(step).toMatchObject({moved:51000, entered:1000});
    const stage = observeJob(step, {...job, percent:23.6, stage:"translating"}, 52000);
    expect(stage).toMatchObject({moved:52000, entered:52000});
  });
});

describe("export from either window", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(save).mockResolvedValue("episode.srt");
  });
  it("writes the edited text with original timing", async () => {
    await saveSubtitles(job,media,"translated","srt",lines,draft);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "episode.srt", text: "1\n00:00:02,000 --> 00:00:04,000\n光號\n",
    });
  });
  it("uses the original download for an untouched track", async () => {
    vi.mocked(save).mockResolvedValue("episode.vtt");
    await saveSubtitles(job,media,"original","vtt",lines,draft);
    expect(invoke).toHaveBeenCalledWith("save_subtitle_file", {
      destinationPath:"episode.vtt",downloadPath:"/original.vtt",
    });
  });
  it("uses embedded media dimensions for styled export without speech metadata", async () => {
    vi.mocked(save).mockResolvedValue("portrait.ass");
    await saveSubtitles({ ...job, subtitle_stream: 2, speech_info: null,
      quality: { media: { width: 1080, height: 1920, duration: 4 } } }, media, "original", "ass", lines, {});
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath:"portrait.ass", text: expect.stringContaining("PlayResX: 405"),
    });
  });
  it("does not silently lose edits or write blank subtitle blocks", async () => {
    await expect(saveSubtitles(job,media,"translated","srt",[],draft)).rejects.toThrow("edited line");
    await expect(saveSubtitles(job,media,"translated","srt",lines,{7:{translated:" "}})).rejects.toThrow("#7");
    expect(save).not.toHaveBeenCalled();
  });
  it("does not write on cancellation", async () => {
    vi.mocked(save).mockResolvedValue(null);
    expect(await saveSubtitles(job,media,"translated","srt",lines,draft)).toBeNull();
    expect(invoke).not.toHaveBeenCalled();
  });
  it("synthesizes bilingual SRT and styled ASS exports including edits on either track", async () => {
    await saveSubtitles(job, media, "bilingual", "srt", lines, draft);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "episode.srt",
      text: "1\n00:00:02,000 --> 00:00:04,000\n光號\nひかり\n",
    });
    vi.mocked(save).mockResolvedValue("episode.ass");
    await saveSubtitles(job, media, "bilingual", "ass", lines, draft);
    expect(invoke).toHaveBeenCalledWith("save_edited_subtitle", {
      destinationPath: "episode.ass",
      text: expect.stringContaining("光號\\N{\\rSecondary}ひかり"),
    });
  });
});

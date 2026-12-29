import { describe, expect, it, vi } from "vitest";
import { selectNativeAudio, syncPreviewAudio } from "./previewAudio";

class Media extends EventTarget {
  currentTime = 0;
  playbackRate = 1;
  paused = true;
  seeking = false;
  ended = false;
  duration = 60;
  readyState = 4;
  play = vi.fn(async () => { this.paused = false; });
  pause = vi.fn(() => { this.paused = true; });
  emit(type: string) { this.dispatchEvent(new Event(type)); }
}

describe("selected soundtrack preview", () => {
  it("uses only the chosen native track, rejecting unreadable or partial tracks", () => {
    const tracks = [{enabled:true}, {enabled:false}];
    const video = {audioTracks:tracks} as unknown as HTMLVideoElement;
    expect(selectNativeAudio(video, {position:1, count:2})).toBe(true);
    expect(tracks.map(t => t.enabled)).toEqual([false, true]);
    expect(selectNativeAudio(video, {position:0, count:3})).toBe(false);
    expect(selectNativeAudio(video, {position:2, count:2})).toBe(false);
    Object.freeze(tracks[1]);
    expect(selectNativeAudio(video, {position:0, count:2})).toBe(false);
    expect(selectNativeAudio({} as HTMLVideoElement, {position:0, count:1})).toBe(false);
  });

  it("syncs the selected dialogue during play, buffering, loops, scrubbing and pause", () => {
    const video = new Media();
    const audio = new Media();
    const error = vi.fn();
    const cleanup = syncPreviewAudio(video as unknown as HTMLVideoElement, audio as unknown as HTMLAudioElement, error);
    video.currentTime = 12;
    video.paused = false;
    video.emit("playing");
    expect(audio.currentTime).toBe(12);
    expect(audio.paused).toBe(false);
    video.emit("waiting");
    video.currentTime = 13;
    video.emit("timeupdate");
    expect(audio.paused).toBe(true);
    video.emit("playing");
    expect(audio.currentTime).toBe(13);
    video.seeking = true;
    video.emit("seeking");
    expect(audio.paused).toBe(true);
    video.currentTime = 9;
    video.seeking = false;
    video.emit("seeked");
    expect(audio.currentTime).toBe(9);
    expect(audio.paused).toBe(false);
    video.paused = true;
    video.emit("pause");
    video.currentTime = 43;
    video.emit("seeked");
    expect(audio.currentTime).toBe(43);
    expect(audio.paused).toBe(true);
    cleanup();
    video.paused = false;
    video.emit("playing");
    expect(audio.paused).toBe(true);
    expect(error).not.toHaveBeenCalled();
  });

  it("reports an unavailable soundtrack once and stops retrying silent playback", () => {
    const video = new Media();
    const audio = new Media();
    const error = vi.fn();
    const cleanup = syncPreviewAudio(video as unknown as HTMLVideoElement, audio as unknown as HTMLAudioElement, error);
    audio.emit("error");
    audio.emit("error");
    video.paused = false;
    video.emit("playing");
    expect(error).toHaveBeenCalledOnce();
    expect(audio.play).not.toHaveBeenCalled();
    cleanup();
  });
});

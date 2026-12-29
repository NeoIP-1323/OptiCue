// Some WebView2 builds omit audioTracks, or expose only decodable tracks.
// An ordinal is safe only when every track in the container is present.
interface AudioTracks {
  length: number;
  [index: number]: { enabled: boolean };
}

export interface AudioSelection {
  position: number;
  count: number;
}

export function selectNativeAudio(video: HTMLVideoElement, { position, count }: AudioSelection): boolean {
  try {
    const tracks = (video as HTMLVideoElement & { audioTracks?: AudioTracks }).audioTracks;
    if (!tracks || count !== tracks.length || !Number.isInteger(position)
      || position < 0 || position >= count) return false;
    for (let i = 0; i < count; i++) if (i !== position) tracks[i].enabled = false;
    tracks[position].enabled = true;
    for (let i = 0; i < count; i++) if (tracks[i].enabled !== (i === position)) return false;
    return true;
  } catch {
    return false;
  }
}

// Video is the only clock. Every cue jump, seek and line loop uses the same
// seeking/seeked events. While video buffers, never let the dialogue run ahead.
export function syncPreviewAudio(video: HTMLVideoElement, sound: HTMLAudioElement, onError: () => void) {
  let disposed = false;
  let failed = false;
  let waiting = false;
  const pause = () => sound.pause();
  const fail = () => {
    if (disposed || failed) return;
    failed = true;
    pause();
    onError();
  };
  const update = () => {
    if (disposed || failed || !sound.readyState || video.seeking || waiting) return;
    try {
      const end = Number.isFinite(sound.duration) ? sound.duration : Infinity;
      if (video.ended || video.currentTime >= end) {
        pause();
        return;
      }
      if (sound.playbackRate !== video.playbackRate) sound.playbackRate = video.playbackRate;
      if (Math.abs(sound.currentTime - video.currentTime) > 0.08) sound.currentTime = video.currentTime;
      if (!video.paused && video.readyState >= 2 && sound.paused) {
        void sound.play().catch((error: Error) => {
          if (error.name !== "AbortError" && !video.paused) fail();
        });
      }
    } catch { fail(); }
  };
  const suspend = () => { waiting = true; pause(); };
  const resume = () => { waiting = false; update(); };
  const ended = () => { if (video.ended) pause(); };
  const events: [string, () => void][] = [
    ["playing", resume], ["waiting", suspend], ["pause", pause], ["error", pause], ["ended", ended],
    ["seeking", suspend], ["seeked", resume], ["ratechange", update], ["timeupdate", update],
  ];
  for (const [name, fn] of events) video.addEventListener(name, fn);
  sound.addEventListener("loadedmetadata", update);
  sound.addEventListener("error", fail);
  if (sound.error) fail();
  else update();
  return () => {
    disposed = true;
    for (const [name, fn] of events) video.removeEventListener(name, fn);
    sound.removeEventListener("loadedmetadata", update);
    sound.removeEventListener("error", fail);
    pause();
  };
}

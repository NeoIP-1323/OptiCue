import { describe, expect, it } from "vitest";
import { editDrop } from "./EditFiles";

describe("Preview & Edit file drops", () => {
  const media = "C:\\clips\\Scene 1.MKV";
  const subtitle = "C:\\subs\\Scene 1.zh-Hant.SRT";
  const pair = { media, subtitle };

  it("keeps media-only drops in the generator unless the file picker is open", () => {
    expect(editDrop([media], null, "")).toBeNull();
    expect(editDrop(["second.mp4"], pair, "")).toEqual({ ...pair, media: "second.mp4" });
  });

  it("recognises the pair in either order, overriding any prior selection", () => {
    expect(editDrop([subtitle, media], null, "other.mp4")).toEqual(pair);
    expect(editDrop([media, subtitle], null, "")).toEqual(pair);
  });

  it("accepts the selected media or asks for the missing file", () => {
    expect(editDrop([subtitle], null, media)).toEqual(pair);
    expect(editDrop([subtitle], null, "")).toEqual({ media: "", subtitle });
    expect(editDrop(["new.VTT"], pair, "other.mp4")).toEqual({ media, subtitle: "new.VTT" });
    expect(editDrop(["a.ass", "b.wav"], null, "")).toEqual({ media: "b.wav", subtitle: "a.ass" });
  });

  it("never silently chooses between ambiguous files or ignores unsupported files", () => {
    for (const files of [[subtitle, "new.ass"], [media, subtitle, "b.mp4"],
                         [subtitle, "a.txt"], [media, "srt"], ["mp4", subtitle]]) {
      expect(() => editDrop(files, pair, "")).toThrow(/one video/);
    }
  });
});

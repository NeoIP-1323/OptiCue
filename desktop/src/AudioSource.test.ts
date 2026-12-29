import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { AudioOptions, AudioPicker, audioTitle, choiceLanguage, hintMessage, recommendedAudio } from "./AudioSource";
import type { AudioTrack } from "./types";

const english: AudioTrack = {index: 0, language: "en", language_name: "English", title: "Dub",
  commentary: false, default: true, channel_layout: "5.1", channels: 6, codec: "aac"};
const japanese = {...english, index: 4, default: false, language: "ja", language_name: "Japanese", title: "Original"};
const unknown = {...english, index: 8, default: false, language: null, language_name: null, title: null};
const tracks = [english, japanese, unknown];
const languages = [{code: "none", name: "No translation"}, {code: "ja", name: "Japanese"},
  {code: "en", name: "English"}, {code: "yue", name: "Cantonese"}];

describe("audio tracks and spoken language", () => {
  it("prefers a matching non-commentary track and distinguishes absolute indexes from track numbers", () => {
    expect(recommendedAudio(tracks, "ja")).toBe(japanese);
    expect(recommendedAudio([{...english, commentary: true}, japanese], "en")).toBe(japanese);
    expect(recommendedAudio(tracks, "auto")).toBe(english);
    expect(audioTitle(unknown, 2)).toBe("Unlabelled · Track 3");
  });
  it("uses each track's own language unless the user explicitly corrected that track", () => {
    const overrides = { 4: "en", 0: "auto" };
    expect(choiceLanguage(english, languages, {})).toBe("en");
    expect(choiceLanguage(japanese, languages, {})).toBe("ja");
    expect(choiceLanguage(unknown, languages, {})).toBe("auto");
    expect(choiceLanguage(japanese, languages, overrides)).toBe("en");
    expect(choiceLanguage(english, languages, overrides)).toBe("auto");
    expect(choiceLanguage(unknown, languages, overrides)).toBe("auto");
  });
  it("shows both choices, with one selected in each group, and a compact way to change them", () => {
    const view = renderToStaticMarkup(createElement(AudioPicker, { tracks, initial: japanese,
      languages, hints: ["en", "ja"], choose() {}, dismiss() {} }));
    expect(view.match(/role="radiogroup"/g)).toHaveLength(2);
    expect(view.match(/checked=""/g)).toHaveLength(2);
    expect(view).toContain("Japanese · Track 2 · Original");
    expect(view).not.toContain("No translation");
    const button = renderToStaticMarkup(createElement(AudioOptions, {tracks, selected: japanese, language: "en",
      languages, disabled: false, open() {}}));
    expect(button).toContain("Track 2 of 3");
    expect(button).toContain("English");
    expect(button).toContain('aria-haspopup="dialog"');
  });
  it("warns only for a hint the connected service cannot accept", () => {
    expect(hintMessage("auto", ["ja"], languages)).toBe("");
    expect(hintMessage("ja", ["ja"], languages)).toBe("");
    expect(hintMessage("yue", null, languages)).toBe("");
    expect(hintMessage("yue", ["ja"], languages)).toContain("Cantonese");
  });
});

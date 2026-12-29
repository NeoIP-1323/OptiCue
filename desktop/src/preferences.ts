import { useSyncExternalStore } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { Format } from "./subtitleFiles";

// Filled controls and text on neutral surfaces need different contrast in each mode.
export const accents = {
  Tangerine: { light: "#cb440e", lightText: "#9d340d", tint: "#ffdbc1", dark: "#ff8954", darkText: "#ffa477" },
  Sky:       { light: "#1766bd", lightText: "#124f94", tint: "#c4e8ff", dark: "#83bdff", darkText: "#96caff" },
  Mint:      { light: "#047660", lightText: "#025c4a", tint: "#afeeda", dark: "#62d9b0", darkText: "#7ae6c2" },
  Lavender:  { light: "#7047c5", lightText: "#563299", tint: "#ddceff", dark: "#b8a4ff", darkText: "#ccbbff" },
  Rose:      { light: "#be2859", lightText: "#971842", tint: "#ffcddd", dark: "#ff90ae", darkText: "#ffaacc" },
} as const;

export interface Preferences {
  audioPreprocessing: boolean;
  research: boolean;
  review: boolean;
  depth: "focused" | "full";
  rememberLanguages: boolean;
  detailedProgress: boolean;
  releaseModels: boolean;
  format: Format;
  folder: "ask" | "video" | "custom";
  customFolder: string;
  openFolder: boolean;
  notifyDone: boolean;
  notifyReview: boolean;
  notifyFailed: boolean;
  sound: boolean;
  theme: "system" | "light" | "dark";
  color: keyof typeof accents;
  textSize: "small" | "default" | "large";
  animations: boolean;
}

export const defaultPreferences: Readonly<Preferences> = Object.freeze({
  audioPreprocessing: true, research: true, review: true, depth: "focused",
  rememberLanguages: true, detailedProgress: true, releaseModels: true,
  format: "srt", folder: "ask", customFolder: "", openFolder: true,
  notifyDone: true, notifyReview: true, notifyFailed: true, sound: true,
  theme: "system", color: "Tangerine", textSize: "default", animations: true,
});

const key = "ai-subtitle.preferences.v1";
const listeners = new Set<() => void>();
let snapshot: Preferences | undefined;
let unsaved = false;

const choices = {
  depth: ["focused", "full"],
  format: ["srt", "vtt", "ass"],
  folder: ["ask", "video", "custom"],
  theme: ["system", "light", "dark"],
  color: Object.keys(accents),
  textSize: ["small", "default", "large"],
};

/** Accept older partial records without trusting arbitrary paths or style values. */
export function parsePreferences(input: unknown): Preferences {
  const prefs = { ...defaultPreferences };
  if (!input || typeof input !== "object" || Array.isArray(input)) return prefs;
  const values = input as Record<string, unknown>;
  for (const name of Object.keys(prefs) as (keyof Preferences)[]) {
    if (!Object.prototype.hasOwnProperty.call(values, name)) continue;
    const value = values[name];
    if (name === "customFolder") {
      // The desktop folder picker returns a drive path or a UNC path.
      if (typeof value === "string" && /^(?:[a-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+)/i.test(value)
        && !/[\u0000-\u001f]/.test(value)) prefs.customFolder = value;
    } else if (typeof prefs[name] === "boolean" ? typeof value === "boolean"
      : typeof value === "string" && choices[name as keyof typeof choices].includes(value)) {
      Object.assign(prefs, { [name]: value });
    }
  }
  if (prefs.folder === "custom" && !prefs.customFolder) prefs.folder = "ask";
  return prefs;
}

export function readPreferences(): Preferences {
  if (!snapshot) {
    try {
      snapshot = parsePreferences(JSON.parse(localStorage.getItem(key) ?? "{}"));
    } catch {
      snapshot = { ...defaultPreferences };
    }
  }
  return snapshot;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function usePreferences(): Preferences {
  return useSyncExternalStore(subscribe, readPreferences);
}

export function preferencesUnsaved(): boolean {
  return unsaved;
}

export function updatePreferences(patch: Partial<Preferences>): void {
  snapshot = parsePreferences({ ...readPreferences(), ...patch });
  try {
    localStorage.setItem(key, JSON.stringify(snapshot));
    unsaved = false;
  } catch {
    // Keep changes usable in this window even when WebView storage is full.
    unsaved = true;
  }
  listeners.forEach(listener => listener());
}

// Keep the existing settings format so earlier choices survive the switch to one control.
export function setReviewMode(mode: Preferences["depth"] | "off") {
  updatePreferences(mode === "off" ? { review: false } : { review: true, depth: mode });
}

export function applyAppearance(prefs: Preferences): void {
  const root = document.documentElement;
  const accent = accents[prefs.color];
  const scheme = prefs.theme === "system" ? "light dark" : prefs.theme;
  if (root.style.colorScheme !== scheme) {
    root.style.colorScheme = scheme;
    // Keep the native window theme in sync with the WebView and its title bar.
    if ("__TAURI_INTERNALS__" in window) {
      void getCurrentWindow().setTheme(prefs.theme === "system" ? null : prefs.theme)
        .catch(() => { /* Keep the WebView theme on unsupported window managers. */ });
    }
  }
  root.style.setProperty("--accent-light", accent.light);
  root.style.setProperty("--accent-dark", accent.dark);
  root.style.setProperty("--tint", accent.tint);
  root.style.setProperty("--active", `light-dark(${accent.lightText}, ${accent.darkText})`);
  root.dataset.uiSize = prefs.textSize;
  root.dataset.motion = prefs.animations ? "system" : "off";
}

/** Called once before React mounts in both the generator and editor WebViews. */
export function installAppearance(): () => void {
  const refresh = () => applyAppearance(readPreferences());
  const stop = subscribe(refresh);
  const onStorage = (event: StorageEvent) => {
    if (event.key !== null && event.key !== key) return;
    snapshot = undefined;
    unsaved = false;
    listeners.forEach(listener => listener());
  };
  window.addEventListener("storage", onStorage);
  refresh();
  return () => {
    window.removeEventListener("storage", onStorage);
    stop();
  };
}

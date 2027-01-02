import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { getVersion } from "@tauri-apps/api/app";
import { invoke } from "@tauri-apps/api/core";
import { open } from "@tauri-apps/plugin-dialog";
import {
  Activity, AudioLines, Bell, Bot, Check, ChevronRight, ClipboardCopy, Cpu, FileDown, FolderOpen, Globe,
  Palette, RefreshCw, Settings as Gear, SlidersHorizontal, X, type LucideIcon,
} from "lucide-react";
import {
  accents, applyAppearance, parsePreferences, preferencesUnsaved, readPreferences,
  setReviewMode, updatePreferences, usePreferences, type Preferences,
} from "./preferences";
import type { ServiceHealth } from "./types";
import { ModelsPanel, useModels } from "./Models";
import { modelState } from "./serviceStatus";
import { version as buildVersion } from "../package.json";

type Props = { health: ServiceHealth | null; busy: boolean; embedded: boolean };
type PanelProps = { draft: Preferences; change: (patch: Partial<Preferences>) => void };

function Switch({ label, detail, icon: Icon, checked, onChange, disabled }: {
  label: string; detail?: string; icon?: LucideIcon; checked: boolean;
  onChange: (value: boolean) => void; disabled?: boolean;
}) {
  return <label className="pref-switch">
    {Icon && <Icon aria-hidden="true" />}
    <span>{label}{detail && <small>{detail}</small>}</span>
    <input type="checkbox" role="switch" aria-label={label} checked={checked}
      disabled={disabled} onChange={event => onChange(event.target.checked)} />
  </label>;
}

function Appearance({ draft, change }: PanelProps) {
  return <>
    <fieldset>
      <legend>Theme</legend>
      <div className="pref-themes">
        {(["system", "light", "dark"] as const).map(theme =>
          <button key={theme} type="button" aria-pressed={draft.theme === theme}
            onClick={() => change({ theme })}>
            <span aria-hidden="true" className={`pref-sample ${theme}`}/>
            {theme === "system" ? "System" : theme === "light" ? "Light" : "Dark"}
          </button>)}
      </div>
    </fieldset>
    <fieldset>
      <legend>Accent color</legend>
      <div className="pref-colors">
        {(Object.keys(accents) as Preferences["color"][]).map(color =>
          <button key={color} type="button" aria-label={color} aria-pressed={color === draft.color}
            style={{ background: `light-dark(${accents[color].light}, ${accents[color].dark})` }} onClick={() => change({ color })}>
            {color === draft.color && <Check aria-hidden="true" />}
          </button>)}
        <small>{draft.color}</small>
      </div>
    </fieldset>
    <fieldset className="pref-sizes">
      <legend>Interface text size</legend>
      <div>
        {(["small", "default", "large"] as const).map(textSize =>
          <button key={textSize} type="button" aria-pressed={textSize === draft.textSize}
            onClick={() => change({ textSize })}>
            {textSize === draft.textSize && <Check aria-hidden="true"/>}
            <span data-ui-size={textSize}>
              {textSize === "small" ? "Small" : textSize === "large" ? "Large" : "Default"}
            </span>
          </button>)}
      </div>
    </fieldset>
    <Switch label="Interface animations" detail="Follows the Windows reduced motion preference."
      checked={draft.animations} onChange={animations => change({ animations })}/>
  </>;
}

const reviewModes = {
  off: { label: "Off", hint: "Skip AI review." },
  focused: { label: "Focused", hint: "Check flagged lines only." },
  full: { label: "Full", hint: "Check every subtitle line." },
};

export function ReviewMode({ mode, busy }: { mode: keyof typeof reviewModes; busy: boolean }) {
  return <div className="review-mode" role="radiogroup" aria-labelledby="review-mode-label">
    <span id="review-mode-label">AI double-check</span>
    <div className="review-choices">
      {(["off", "focused", "full"] as const).map(value =>
        <label key={value}>
          <input type="radio" name="review-mode" value={value} checked={mode === value}
            disabled={busy} aria-description={reviewModes[value].hint}
            onChange={() => setReviewMode(value)}/>
          {reviewModes[value].label}
        </label>)}
    </div>
    <small aria-live="polite">{reviewModes[mode].hint}</small>
  </div>;
}

function Processing({ draft, change }: PanelProps) {
  return <>
    <Switch label="Remember language choices" detail="Start with your last spoken and translation languages."
      checked={draft.rememberLanguages} onChange={rememberLanguages => change({ rememberLanguages })}/>
    <Switch label="Detailed progress" detail="Show the current model, timing and last update."
      checked={draft.detailedProgress} onChange={detailedProgress => change({ detailedProgress })}/>
    <Switch label="Release idle AI models" detail="Free GPU memory used by this app after a job."
      checked={draft.releaseModels} onChange={releaseModels => change({ releaseModels })}/>
  </>;
}

function ExportPanel({ draft, change }: PanelProps) {
  const [error, setError] = useState(false);
  async function chooseFolder() {
    setError(false);
    try {
      const path = await open({ directory: true, multiple: false, title: "Choose subtitle folder" });
      if (path) change({ folder: "custom", customFolder: path });
    } catch {
      setError(true);
    }
  }
  return <>
    <label className="pref-select">Preferred subtitle format
      <select value={draft.format} onChange={event => change({ format: event.target.value as Preferences["format"] })}>
        <option value="srt">SRT · Standard subtitles</option>
        <option value="vtt">VTT · Web subtitles</option>
        <option value="ass">ASS · Styled subtitles</option>
      </select>
      <small>You can change the format when exporting. Only ASS includes your styles.</small>
    </label>
    <label className="pref-select">Save location
      <select value={draft.folder} onChange={event => {
        setError(false);
        change({ folder: event.target.value as Preferences["folder"] });
      }}>
        <option value="ask">Ask each time</option>
        <option value="video">Next to the video</option>
        <option value="custom">Custom folder</option>
      </select>
    </label>
    {draft.folder === "custom" && <div className="pref-path">
      <button type="button" className="app-button" onClick={chooseFolder}><FolderOpen/> Choose folder</button>
      <small>{draft.customFolder || "Choose a folder to save your settings."}</small>
      {error && <small role="alert">Couldn’t open the folder picker. Try again.</small>}
    </div>}
    {draft.folder !== "ask" && <small>Export saves directly to this folder. You’ll be asked if a file already exists.</small>}
    <Switch label="Open folder after saving" detail="Open the destination in File Explorer."
      checked={draft.openFolder} onChange={openFolder => change({ openFolder })}/>
  </>;
}

function Notifications({ draft, change }: PanelProps) {
  return <>
    <p>Choose which updates to receive from Windows when a job finishes.</p>
    <Switch label="Subtitles ready" detail="Generation finished successfully."
      checked={draft.notifyDone} onChange={notifyDone => change({ notifyDone })}/>
    <Switch label="Review needed" detail="Some lines may need attention before export."
      checked={draft.notifyReview} onChange={notifyReview => change({ notifyReview })}/>
    <Switch label="Generation failed" detail="A job stopped because of an error."
      checked={draft.notifyFailed} onChange={notifyFailed => change({ notifyFailed })}/>
    <Switch label="Notification sound" detail="Use the Windows sound for enabled notifications."
      checked={draft.sound} onChange={sound => change({ sound })}/>
  </>;
}

function readiness(ready: boolean | undefined | null) {
  if (ready == null) return "Unknown";
  return ready ? "Ready" : "Unavailable";
}

function serviceRows(health: ServiceHealth | null) {
  return [
    ["Subtitle API", readiness(health?.api_ready)],
    ["Speech recognition", readiness(health?.speech_ready)],
    ...(health?.local_ollama === false ? [] : [["Ollama service", readiness(health?.ollama_ready)]]),
    ["Language model", modelState(health)],
    ["FFmpeg", readiness(health?.ffmpeg_ready)],
    ["FFprobe", readiness(health?.ffprobe_ready)],
  ];
}

// Only include known fields. Raw service replies may contain local paths.
export function diagnosticSummary(health: ServiceHealth | null, version: string): string {
  return [
    "OptiCue " + (/^\d+\.\d+\.\d+$/.test(version) ? version : buildVersion),
    ...serviceRows(health).map(([label, value]) => label + " · " + value),
  ].join("\n");
}

function Diagnostics({ health }: Pick<Props, "health">) {
  const [latest, setLatest] = useState<ServiceHealth | null>(null);
  const [checking, setChecking] = useState(false);
  const [message, setMessage] = useState("");
  const [version, setVersion] = useState(buildVersion);
  const current = latest ?? health;
  useEffect(() => {
    getVersion().then(value => {
      if (typeof value === "string") setVersion(value);
    }).catch(() => {});
  }, []);
  async function refresh() {
    setChecking(true);
    setMessage("");
    try {
      setLatest(await invoke<ServiceHealth>("get_service_health"));
      setMessage("Service status updated.");
    } catch {
      setMessage("Couldn’t refresh. Showing the last known status.");
    } finally {
      setChecking(false);
    }
  }
  async function openLogs() {
    try {
      await invoke("open_logs_folder");
      setMessage("Opened the logs folder.");
    } catch {
      setMessage("Couldn’t open the logs folder.");
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(diagnosticSummary(current, version));
      setMessage("Copied the app version and service status.");
    } catch {
      setMessage("Couldn’t copy. Select the service details and press Ctrl+C.");
    }
  }
  return <>
    <div className="pref-health">
      <strong>OptiCue · v{version}</strong>
      <dl>{serviceRows(current).map(([label, value]) =>
        <div key={label}><dt>{label}</dt><dd data-ready={value === "Ready" ? true : value === "Unavailable" ? false : undefined}>{value}</dd></div>
      )}</dl>
      {modelState(current) === "Configured" && <small>OptiCue checks your provider when you start a translation.</small>}
    </div>
    <div className="pref-tools">
      <button type="button" className="app-button" onClick={refresh} disabled={checking}>
        <RefreshCw/>{checking ? "Checking…" : "Check services"}
      </button>
      <button type="button" className="app-button" onClick={openLogs}><FolderOpen/>Open logs folder</button>
      <button type="button" className="app-button" onClick={copy} disabled={checking}><ClipboardCopy/>Copy diagnostics</button>
    </div>
    <small>Copies only the app version and service status.</small>
    <small>Local logs are kept for up to 7 days, or 30 days for errors. Saved subtitles are unaffected.</small>
    <p role="status">{message}</p>
  </>;
}

const pages = [
  ["Appearance", Palette], ["Processing", Cpu], ["Models", Bot], ["Export", FileDown],
  ["Notifications", Bell], ["Diagnostics", Activity],
] as const;
type Page = typeof pages[number][0];

function AdvancedSettings({ health, busy, dismiss }: Pick<Props, "health" | "busy"> & { dismiss: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [page, setPage] = useState<Page>("Appearance");
  const [draft, setDraft] = useState(readPreferences);
  const models = useModels(page === "Models");
  const invalidFolder = draft.folder === "custom" && parsePreferences(draft).folder !== "custom";
  function change(patch: Partial<Preferences>) {
    setDraft(current => ({ ...current, ...patch }));
  }
  async function save() {
    updatePreferences(draft);
    // Stay open to show import progress or explain why the model was not changed.
    if (await models.save()) dismiss();
    else setPage("Models");
  }
  useLayoutEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => {
      modal.close();
      applyAppearance(readPreferences());
    };
  }, []);
  useLayoutEffect(() => {
    applyAppearance(draft);
  }, [draft]);
  return <dialog className="pref-dialog" ref={dialog} aria-label="Advanced settings"
    onCancel={event => { event.preventDefault(); dismiss(); }}>
    <nav aria-label="Advanced settings sections">
      <h2>Settings</h2>
      {pages.map(([name, Icon]) =>
        <button key={name} type="button" aria-pressed={name === page} onClick={() => setPage(name)}>
          <Icon aria-hidden="true"/>{name}
        </button>)}
    </nav>
    <div className="pref-pane">
      <div className="pref-heading">
        <h2>{page}</h2>
        <button type="button" className="icon-button" aria-label="Close without saving" onClick={dismiss}><X/></button>
      </div>
      <div key={page} className="pref-detail">
        {page === "Appearance" && <Appearance draft={draft} change={change}/>}
        {page === "Processing" && <Processing draft={draft} change={change}/>}
        {page === "Models" && <ModelsPanel models={models} busy={busy}/>}
        {page === "Export" && <ExportPanel draft={draft} change={change}/>}
        {page === "Notifications" && <Notifications draft={draft} change={change}/>}
        {page === "Diagnostics" && <Diagnostics health={health}/>}
      </div>
      <div className="pref-foot">
        {invalidFolder && <small role="alert">Choose a folder in Export.</small>}
        <button type="button" className="app-button" onClick={dismiss}>Cancel</button>
        <button type="button" className="app-button primary" disabled={invalidFolder || (models.changed && (busy || models.loading))}
          onClick={() => void save()}>Save changes</button>
      </div>
    </div>
  </dialog>;
}

export function Settings({ health, busy, embedded }: Props) {
  const prefs = usePreferences();
  const wrapper = useRef<HTMLDivElement>(null);
  const gear = useRef<HTMLButtonElement>(null);
  const [menu, setMenu] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  useEffect(() => {
    if (!menu) return;
    function outside(event: Event) {
      if (!wrapper.current?.contains(event.target as Node)) setMenu(false);
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [menu]);
  return <div className="pref-anchor" ref={wrapper} onKeyDown={event => {
    if (menu && event.key === "Escape") {
      setMenu(false);
      gear.current?.focus();
    }
  }}>
    <button type="button" className="pref-gear" ref={gear} aria-label="Settings" title="Settings"
      aria-expanded={menu} aria-controls={menu ? "pref-quick" : undefined} onClick={() => setMenu(!menu)}>
      <Gear aria-hidden="true"/>
    </button>
    {menu && <section id="pref-quick" aria-label="Generation settings">
      <h3>Generation settings</h3>
      <small>{busy ? "You can change these options when the job finishes." : "Applies to the next run"}</small>
      <Switch icon={AudioLines} label="Audio preprocessing"
        detail={embedded ? "Skipped for built-in subtitles." : prefs.audioPreprocessing
          ? "Check for missed speech. Turn off for clear audio." : "Use standard transcription for clear audio."}
        disabled={busy || embedded} checked={!embedded && prefs.audioPreprocessing}
        onChange={audioPreprocessing => updatePreferences({ audioPreprocessing })}/>
      <Switch icon={Globe} label="Background research" detail="Look up names and terms online."
        disabled={busy} checked={prefs.research} onChange={research => updatePreferences({ research })}/>
      <button type="button" className="pref-more" aria-haspopup="dialog"
        onClick={() => { setMenu(false); setAdvanced(true); }}>
        <SlidersHorizontal aria-hidden="true"/> Advanced settings <ChevronRight aria-hidden="true"/>
      </button>
      {preferencesUnsaved() && <small role="alert">Storage unavailable. Changes apply only to this window.</small>}
    </section>}
    {advanced && <AdvancedSettings health={health} busy={busy}
      dismiss={() => { setAdvanced(false); setMenu(preferencesUnsaved()); requestAnimationFrame(() => gear.current?.focus()); }}/>}
  </div>;
}

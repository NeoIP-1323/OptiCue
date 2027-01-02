import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { FolderOpen, RefreshCw } from "lucide-react";

export interface ModelEntry {
  id: string;
  name: string;
  size: number | null;
  source: "ollama" | "folder";
  ready: boolean;
  default: boolean;
  problem: string | null;
}

export interface ModelList {
  provider: string;
  selectable: boolean;
  reachable: boolean;
  current: string | null;
  current_name: string | null;
  loaded: boolean | null;
  models: ModelEntry[];
  task: { state: "idle" | "running" | "done" | "failed"; name?: string; percent?: number; detail?: string; error?: string };
  speech: { model: string | null; loaded: boolean | null; reachable: boolean };
}

export function modelLabel(model: ModelEntry): string {
  return [
    model.name,
    model.size && `${(model.size / 1e9).toFixed(1)} GB`,
    model.default && "Default",
    model.problem ? "Not available" : !model.ready && "Import needed",
  ].filter(Boolean).join(" · ");
}

export function memoryState(loaded: boolean | null | undefined): string {
  return loaded == null ? "Status unknown" : loaded ? "Loaded in memory" : "Not loaded · Starts when needed";
}

/** The chosen ID stays separate from the service's current model until Save changes. */
export function useModels(active: boolean) {
  const [list, setList] = useState<ModelList | null>(null);
  const [choice, setChoice] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const importing = list?.task.state === "running";

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setList(await invoke<ModelList>("list_models"));
      setError("");
    } catch (reason) {
      setError(String(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (active) void refresh();
  }, [active, refresh]);
  useEffect(() => {
    if (!importing) return;
    const timer = setInterval(() => void refresh(), 1000);
    return () => clearInterval(timer);
  }, [importing, refresh]);

  const changed = !!list && choice !== null && choice !== list.current;
  /** True when the model is ready now. An import continues in the background. */
  async function save(): Promise<boolean> {
    if (!changed) return true;
    setLoading(true);
    setError("");
    try {
      const next = await invoke<ModelList>("select_model", { modelId: choice });
      setList(next);
      setChoice(null);
      return next.task.state !== "running";
    } catch (reason) {
      setError(String(reason));
      return false;
    } finally {
      setLoading(false);
    }
  }
  return { list, choice, setChoice, error, setError, loading, importing, changed, refresh, save };
}

export function ModelsPanel({ models, busy }: { models: ReturnType<typeof useModels>; busy: boolean }) {
  const { list, choice, importing, loading } = models;
  const selected = list?.models.find(model => model.id === (choice ?? list.current));
  const rejected = list?.models.filter(model => model.source === "folder" && model.problem) ?? [];
  async function openFolder() {
    try {
      await invoke("open_models_folder");
    } catch {
      models.setError("Couldn’t open the models folder.");
    }
  }
  return <>
    <fieldset>
      <legend>Language model (LLM)</legend>
      <div className="pref-model">
        <strong>{list?.current_name ?? (list ? "No model selected" : "Checking…")}</strong>
        {list?.selectable && <small>{memoryState(list.loaded)}</small>}
      </div>
      {list && !list.selectable && <small>This model is set by your provider in .env.</small>}
      {list?.selectable && <>
        <label className="pref-select">Choose a model
          <select value={choice ?? list.current ?? ""} disabled={busy || importing || loading || !list.reachable}
            onChange={event => models.setChoice(event.target.value)}>
            {!list.current && <option value="" disabled>Choose a model</option>}
            {list.models.map(model =>
              <option key={model.id} value={model.id} disabled={!!model.problem}>{modelLabel(model)}</option>)}
          </select>
          <small>For advanced users. Your own model <strong>must be in GGUF format (.gguf)</strong>. Put it in the models\llm folder, then select Refresh. Choose a size that fits your graphics memory (VRAM).</small>
        </label>
        {selected && !selected.ready && !selected.problem && !importing &&
          <small>Save changes to import this file into Ollama. The import needs about the same space again. You can delete the original file afterwards.</small>}
        {selected?.problem && <small role="alert">{selected.problem}</small>}
        {importing && <div className="pref-import">
          <progress max={100} value={list.task.percent ?? 0} aria-label="Model import"/>
          <small role="status">{list.task.detail} · {list.task.percent ?? 0}%. OptiCue switches to {list.task.name} when this finishes. You can close this window.</small>
        </div>}
        {list.task.state === "done" && <small role="status">{list.task.name} is ready.</small>}
        {list.task.state === "failed" && <small role="alert">{list.task.name}: {list.task.error}</small>}
        {!list.reachable && <small role="alert">Ollama isn’t responding. Start it, then select Refresh.</small>}
        {busy && <small>You can change the model when the current job finishes.</small>}
        <div className="pref-tools">
          <button type="button" className="app-button" onClick={openFolder}><FolderOpen/>Open models folder</button>
          <button type="button" className="app-button" onClick={() => void models.refresh()} disabled={loading || importing}>
            <RefreshCw/>{loading ? "Checking…" : "Refresh"}
          </button>
        </div>
        {rejected.length > 0 && <ul className="pref-rejected" aria-label="Files that can’t be used">
          {rejected.map(model => <li key={model.id}><small>{model.name} · {model.problem}</small></li>)}
        </ul>}
      </>}
      {models.error && <small role="alert">{models.error}</small>}
    </fieldset>
    <fieldset>
      <legend>Audio transcription</legend>
      <div className="pref-model">
        <strong>{list ? list.speech.model ?? "Cohere Transcribe" : "Checking…"}</strong>
        {list && <small>{list.speech.reachable ? memoryState(list.speech.loaded) : "Speech service isn’t running"}</small>}
      </div>
      <small>OptiCue uses Cohere Transcribe for speech. This model can’t be changed.</small>
    </fieldset>
  </>;
}

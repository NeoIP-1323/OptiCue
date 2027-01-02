import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { memoryState, modelLabel, ModelsPanel, type ModelEntry, type ModelList, type useModels } from "./Models";

const entry: ModelEntry = {
  id: "ollama:base:12b", name: "base:12b", size: 8_000_000_000, source: "ollama",
  ready: true, default: true, problem: null,
};
const file: ModelEntry = {
  id: "file:Mine.gguf", name: "Mine.gguf", size: 2_500_000_000, source: "folder",
  ready: false, default: false, problem: null,
};
const list: ModelList = {
  provider: "ollama", selectable: true, reachable: true, current: entry.id, current_name: entry.name,
  loaded: true, models: [entry, file], task: { state: "idle" },
  speech: { model: "CohereLabs/cohere-transcribe-2.0", loaded: false, reachable: true },
};

function render(patch: Partial<ModelList> = {}, options: { busy?: boolean; choice?: string } = {}) {
  const value = { ...list, ...patch };
  const models: ReturnType<typeof useModels> = {
    list: value, choice: options.choice ?? null, setChoice: vi.fn(), error: "", setError: vi.fn(),
    loading: false, importing: value.task.state === "running", changed: false,
    refresh: vi.fn(), save: vi.fn(),
  };
  return renderToStaticMarkup(createElement(ModelsPanel, { models, busy: options.busy ?? false }));
}

describe("model settings", () => {
  it("labels size, the default and files that need an import", () => {
    expect(modelLabel(entry)).toBe("base:12b · 8.0 GB · Default");
    expect(modelLabel(file)).toBe("Mine.gguf · 2.5 GB · Import needed");
    expect(modelLabel({ ...file, size: null, problem: "Not a GGUF file." })).toBe("Mine.gguf · Not available");
    expect(memoryState(null)).toBe("Status unknown");
  });

  it("shows both current models but only lets the language model change", () => {
    const html = render();
    expect(html).toContain("Loaded in memory");
    expect(html).toContain("CohereLabs/cohere-transcribe-2.0");
    expect(html).toContain("GGUF format");
    expect(html.match(/<select/g)).toHaveLength(1);
    expect(html).not.toMatch(/<select[^>]*disabled/);
  });

  it("locks the list during a job or an import and explains unusable files", () => {
    expect(render({}, { busy: true })).toMatch(/<select[^>]*disabled/);
    const importing = render({ task: { state: "running", name: "Mine.gguf", percent: 40, detail: "Copying into Ollama" } });
    expect(importing).toMatch(/<select[^>]*disabled/);
    expect(importing).toContain("Copying into Ollama");
    expect(render({}, { choice: file.id })).toContain("about the same space again");
    expect(render({ models: [entry, { ...file, problem: "Not a GGUF file." }] })).toContain("Mine.gguf · Not a GGUF file.");
    expect(render({ task: { state: "failed", name: "Mine.gguf", error: "Too little space." } })).toContain("Too little space.");
  });

  it("is read-only for a provider configured in .env", () => {
    const html = render({ selectable: false, models: [], current: null, current_name: "hosted" });
    expect(html).toContain("hosted");
    expect(html).not.toContain("<select");
  });
});

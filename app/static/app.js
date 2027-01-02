const LABELS = {
  "extracting": "Extracting audio",
  "preprocessing": "Audio preprocessing",
  "transcribing": "Transcribing",
  "reading-subtitles": "Read subtitles",
  "researching": "Researching",
  "double-checking": "Double-checking",
  "translating": "Translating",
  "converting-script": "Converting Chinese script",
  "verifying-names": "Verifying names",
  "finalizing": "Saving subtitles",
};

const $ = (id) => document.getElementById(id);
const source = $("spoken_language");
const target = $("target_language");
let pendingUpload = null;
let audioLanguage = "auto";
let speechHints = null;
let languagesReady = false;
let busy = false;
let activeJob = null;
// A resumed job keeps its ID. Ignore callbacks from a previous attempt.
let followVersion = 0;
const lastJobKey = "subtitle.web.last-job.v1";
const stream = $("audio-stream");

const menu = $("generation-settings");
const preprocessing = $("audio-preprocessing");
const audioHelp = $("audio-help");
const audioHelpText = audioHelp.textContent;
const research = $("research-enabled");
const review = $("upload-form").elements.namedItem("review_mode");
const reviewHelp = { off: "Skip AI review.", focused: "Check flagged lines.", full: "Check every line." };
const preferencesKey = "subtitle.web.generation.v1";
// Keep the existing preference format, including the last active depth when off.
let lastDepth = "focused";
try {
  const saved = JSON.parse(localStorage.getItem(preferencesKey) || "{}");
  if (typeof saved.audioPreprocessing === "boolean") preprocessing.checked = saved.audioPreprocessing;
  if (typeof saved.research === "boolean") research.checked = saved.research;
  if (saved.depth === "full") lastDepth = "full";
  review.value = saved.review === false ? "off" : lastDepth;
} catch { /* Storage can be unavailable in private browsing. */ }
$("review-help").textContent = reviewHelp[review.value];
// Choosing an embedded track temporarily skips audio without changing the preference.
let audioPreference = preprocessing.checked;
function savePreferences() {
  if (!preprocessing.disabled) audioPreference = preprocessing.checked;
  try {
    localStorage.setItem(preferencesKey, JSON.stringify({
      audioPreprocessing: audioPreference,
      research: research.checked, review: review.value !== "off", depth: lastDepth,
    }));
  } catch { /* The current tab can keep using the controls. */ }
}
menu.addEventListener("change", savePreferences);
$("review-mode").addEventListener("change", () => {
  if (review.value !== "off") lastDepth = review.value;
  $("review-help").textContent = reviewHelp[review.value];
  savePreferences();
});
menu.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});
document.addEventListener("pointerdown", (e) => {
  if (menu.open && !menu.contains(e.target)) menu.open = false;
});

function fillSelect(sel, items, selected) {
  sel.innerHTML = "";
  for (const lang of items) {
    const opt = document.createElement("option");
    opt.value = lang.code;
    opt.textContent = lang.name;
    sel.appendChild(opt);
  }
  if (selected) sel.value = selected;
}

async function loadLanguages() {
  const res = await fetch("/api/v1/languages");
  const data = await res.json();
  speechHints = Array.isArray(data.speech_hints) ? data.speech_hints : null;
  const spoken = [{ code: "auto", name: "Auto detect" }].concat(
    data.languages.filter((lang) => lang.code !== "none")
  );
  fillSelect(source, spoken, "auto");
  fillSelect($("sound-language"), spoken.concat({ code: "zh", name: "Chinese" }), "auto");
  fillSelect(target, data.languages, "zh-Hant");
  fillSelect($("track-language"), spoken.concat({ code: "zh", name: "Chinese" }), "auto");
  fillSelect($("track-target"), data.languages, "zh-Hant");
}

function updateHint(field = source, note = $("hint-note")) {
  note.hidden = field.disabled || !speechHints || field.value === "auto" || speechHints.includes(field.value);
  note.textContent = note.hidden ? "" : "ⓘ This speech model will listen without a "
    + field.selectedOptions[0].textContent + " language hint.";
}

source.addEventListener("change", () => {
  audioLanguage = source.value;
  if (pendingUpload?.audio) pendingUpload.hints.set(pendingUpload.audio.index, audioLanguage);
  updateHint();
});

function displaySource(code) {
  $("source-label").textContent = code ? "Subtitle language" : "Spoken language";
  source.disabled = !!code;
  preprocessing.disabled = !!code;
  preprocessing.checked = !code && audioPreference;
  audioHelp.textContent = code ? "Skipped when using embedded subtitles." : audioHelpText;
  source.querySelector('[value="zh"]')?.remove();
  if ((code || audioLanguage) === "zh") source.add(new Option("Chinese", "zh"));
  source.value = code || audioLanguage;
  updateHint();
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function showFile(file) {
  clearAudio();
  pendingUpload = null;
  displaySource(null);
  if (!file) {
    $("drop-title").textContent = "Drop a video here, or click to choose one";
    $("drop-note").textContent = "MP4, MKV, MOV, and other common video or audio files";
    return;
  }
  $("drop-title").textContent = file.name;
  $("drop-note").textContent = (file.size / (1024 * 1024)).toFixed(1) + " MB";
}

function clearAudio() {
  if (!$("audio-field").hidden) audioLanguage = "auto";
  $("audio-field").hidden = true;
  stream.replaceChildren();
  $("submit").textContent = "Start";
}

function trackLabel(track, i) {
  const name = track.language_name || "Unlabelled";
  return [name, "Track " + (i + 1), track.title?.toLowerCase() !== name.toLowerCase() && track.title,
    track.commentary && !/commentary/i.test(track.title || "") && "Commentary"].filter(Boolean).join(" · ");
}

function trackDetail(track) {
  return [track.codec?.toUpperCase(), track.channel_layout || (track.channels && track.channels + " ch"),
    track.default && "Default", !track.language && "Auto-detect language"].filter(Boolean).join(" · ");
}

function selectAudio(track) {
  pendingUpload.audio = track;
  audioLanguage = pendingUpload.hints.get(track.index) || track.language || "auto";
  displaySource(null);
  if (!source.value) {
    audioLanguage = "auto";
    displaySource(null);
  }
  stream.value = String(track.index);
  stream.title = stream.selectedOptions[0].textContent;
  $("audio-info").textContent = trackDetail(track);
}

stream.addEventListener("change", () => {
  const track = pendingUpload?.info.audio_tracks.find(t => String(t.index) === stream.value);
  if (track) selectAudio(track);
});

function chooseAudio(tracks) {
  const dialog = $("sound-dialog");
  const list = $("sound-list");
  const field = $("sound-language");
  const hints = new Map(pendingUpload.hints);
  const dialogue = tracks.filter(t => !t.commentary);
  const pool = dialogue.length ? dialogue : tracks;
  const matches = pool.filter(t => t.language === audioLanguage);
  const choices = matches.length ? matches : pool;
  let selected = choices.find(t => t.default) || choices[0];
  function displayLanguage() {
    field.value = hints.get(selected.index) || selected.language || "auto";
    if (!field.value) field.value = "auto";
    $("sound-info").textContent = selected.language_name
      ? "This track is labelled " + selected.language_name + ". You can correct the label here."
      : "No language label found. Choose a language or use auto-detect.";
    updateHint(field, $("sound-hint"));
  }
  field.onchange = () => {
    hints.set(selected.index, field.value);
    updateHint(field, $("sound-hint"));
  };
  displayLanguage();
  list.replaceChildren();
  for (const [i, track] of tracks.entries()) {
    const row = document.createElement("label");
    row.className = "track-row";
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "sound";
    radio.checked = track === selected;
    radio.addEventListener("change", () => {
      selected = track;
      displayLanguage();
    });
    const text = document.createElement("span");
    text.textContent = trackLabel(track, i);
    const detail = document.createElement("small");
    detail.textContent = trackDetail(track);
    text.append(detail);
    row.append(radio, text);
    list.append(row);
  }
  dialog.returnValue = "cancel";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      if (dialog.returnValue === "select") {
        pendingUpload.hints = hints;
        stream.replaceChildren(...tracks.map((t, i) => new Option(trackLabel(t, i), String(t.index))));
        $("audio-field").hidden = false;
        $("change-source").hidden = !pendingUpload.info.tracks.some(t => t.supported);
        selectAudio(selected);
        $("submit").textContent = "Generate subtitles";
      }
      resolve();
    }, { once: true });
    dialog.showModal();
    list.querySelector(":checked")?.focus();
  });
}

$("change-source").addEventListener("click", () => {
  if (!busy && pendingUpload) {
    pendingUpload.audio = null;
    clearAudio();
    displaySource(null);
    $("upload-form").requestSubmit();
  }
});

async function postForm(path, form) {
  const res = await fetch(path, { method: "POST", body: form });
  const data = await res.json();
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Upload failed.");
  return data;
}

function chooseTrack({ tracks, warning }) {
  const dialog = $("track-dialog");
  const language = $("track-language");
  const list = $("track-list");
  const usable = tracks.filter(t => t.supported);
  let selected = usable.find(t => t.default && !t.forced) || usable.find(t => !t.forced) || usable[0];
  $("track-title").textContent = !tracks.length ? "Check subtitle source"
    : tracks.length === 1 ? "Use the embedded subtitles?" : "Choose a subtitle track";
  $("track-help").textContent = warning || (selected
    ? "Use the existing text and timing to skip audio extraction, preprocessing and transcription."
    : "These tracks have no supported text. You can still transcribe the audio.");
  $("track-choice").hidden = !selected;
  $("audio-choice").classList.toggle("secondary", !!selected);
  language.parentElement.hidden = !selected;
  $("track-target").value = target.value;
  function select(track) {
    selected = track;
    language.value = track.language || "auto";
    language.disabled = !!track.language;
  }
  if (selected) select(selected);
  list.replaceChildren();
  for (const [index, t] of tracks.entries()) {
    const row = document.createElement(tracks.length > 1 ? "label" : "div");
    row.className = "track-row";
    if (tracks.length > 1) {
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "subtitle-track";
      radio.disabled = !t.supported;
      radio.checked = t === selected;
      radio.addEventListener("change", () => select(t));
      row.append(radio);
    }
    const label = document.createElement("span");
    const title = t.title?.toLowerCase() !== t.language_name?.toLowerCase() && t.title;
    label.textContent = [tracks.length > 1 && "Track " + (index + 1), t.language_name || "Unknown language", title, t.codec.toUpperCase(),
      t.default && "Default", t.forced && "Forced", t.hearing_impaired && "SDH",
      !t.supported && "Unsupported"].filter(Boolean).join(" · ");
    row.append(label);
    list.append(row);
  }
  dialog.returnValue = "cancel";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      if (dialog.returnValue === "cancel") return resolve(null);
      target.value = $("track-target").value;
      resolve(dialog.returnValue === "track" ? selected : false);
    }, { once: true });
    dialog.showModal();
  });
}

function listOrNone(items) {
  if (!items || items.length === 0) return '<span class="muted">No information</span>';
  return "<ul>" + items.map((i) => "<li>" + esc(typeof i === "string" ? i : JSON.stringify(i)) + "</li>").join("") + "</ul>";
}

function renderBackground(doc) {
  let html = "<p><strong>Status:</strong> " + esc(doc.status) + "</p>";
  html += "<p><strong>Title:</strong> " + (doc.title ? esc(doc.title) : '<span class="muted">No information</span>') + "</p>";
  if (doc.status === "skipped") html += "<p><strong>Skip reason:</strong> " + esc(doc.skip_reason) + "</p>";
  html += "<p><strong>Characters</strong></p>" + listOrNone(doc.characters);
  html += "<p><strong>Places</strong></p>" + listOrNone(doc.places);
  html += "<p><strong>Terms</strong></p>" + listOrNone(doc.terms);
  html += "<p><strong>Source:</strong> " + (doc.source ? '<a href="' + esc(doc.source) + '" target="_blank" rel="noopener">' + esc(doc.source) + "</a>" : '<span class="muted">No information</span>') + "</p>";
  if (doc.target_language) {
    html += "<p><strong>Translated forms (" + esc(doc.target_language) + ")</strong></p>";
    const t = doc.translations || {};
    for (const kind of ["characters", "places", "terms"]) {
      const pairs = t[kind] || [];
      html += "<p>" + kind + "</p>";
      html += pairs.length ? "<ul>" + pairs.map((p) => "<li>" + esc(p.source) + " → " + esc(p.translated) + "</li>").join("") + "</ul>" : '<span class="muted">No information</span>';
    }
  }
  $("background").innerHTML = html;
}

function table(rows, cols) {
  if (!rows || !rows.length) return '<p class="muted">None</p>';
  let h = "<table><tr>" + cols.map((c) => "<th>" + esc(c[1]) + "</th>").join("") + "</tr>";
  for (const r of rows) h += "<tr>" + cols.map((c) => "<td>" + esc(r[c[0]] ?? "") + "</td>").join("") + "</tr>";
  return h + "</table>";
}

async function showPreview(url) {
  try {
    const res = await fetch(url);
    if (!res.ok) return;
    $("preview").textContent = await res.text();
    $("preview").hidden = false;
  } catch (err) {
    $("preview").hidden = true;
  }
}

function finalIssues(quality) {
  const issues = new Map();
  const corrected = new Set();
  function add(id, reason) {
    if (!Number.isInteger(id) || id <= 0) return;
    if (!issues.has(id)) issues.set(id, new Set());
    issues.get(id).add(reason || "Check this line against the source.");
  }
  for (const check of quality?.checks || []) {
    for (const entry of check.issues || []) add(entry.cue_id, entry.reason);
    const missing = check.unresolved_ids ?? check.coverage?.unresolved_ids ?? check.signal?.unresolved_ids ?? [];
    for (const id of missing) {
      if (!issues.has(id)) add(id, "An automatic check could not finish for this line.");
    }
    if (check.check === "final_coverage") {
      for (const id of check.corrected_ids || []) corrected.add(id);
    }
  }
  for (const id of issues.keys()) corrected.delete(id);
  return { issues, corrected };
}

function renderSummary(quality) {
  $("final-summary").hidden = !quality;
  $("review-details").hidden = true;
  $("review-details").open = false;
  if (!quality) return;
  const { issues, corrected } = finalIssues(quality);
  const summary = [];
  if (quality.cue_count) summary.push(quality.cue_count + " subtitles");
  if (corrected.size) summary.push(corrected.size + " corrected");
  summary.push(issues.size ? issues.size + " to review" : "No lines flagged");
  if (!issues.size && quality.needs_review) summary.push("Check processing details");
  $("final-summary").textContent = summary.join(" · ");
  $("review-details").hidden = !issues.size;
  const list = $("review-list");
  list.replaceChildren();
  for (const [id, reasons] of [...issues].sort(([a], [b]) => a - b)) {
    const item = document.createElement("li");
    const number = document.createElement("strong");
    number.textContent = "#" + id;
    item.append(number, [...reasons].join(" · "));
    list.append(item);
  }
}

async function renderResults(job) {
  const d = job.downloads || {};
  let links = "";
  const version = job.planned_stages?.includes("converting-script") ? "converted" : "translated";
  if (d.translated_srt) links += '<a class="button" href="' + d.translated_srt + '">Download ' + version + ' subtitle (SRT)</a>';
  if (d.translated_vtt) links += '<a class="button" href="' + d.translated_vtt + '">Download ' + version + ' subtitle (VTT)</a>';
  if (d.bilingual_srt) links += '<a class="button" href="' + d.bilingual_srt + '">Download bilingual subtitle (SRT)</a>';
  if (d.bilingual_vtt) links += '<a class="button" href="' + d.bilingual_vtt + '">Download bilingual subtitle (VTT)</a>';
  if (d.original_srt) links += '<a class="button" href="' + d.original_srt + '">Download original-language subtitle (SRT)</a>';
  if (d.original_vtt) links += '<a class="button" href="' + d.original_vtt + '">Download original-language subtitle (VTT)</a>';
  if (!d.translated_srt && job.translation_skip_reason) links += '<span class="muted">No translation: ' + esc(job.translation_skip_reason) + "</span>";
  $("downloads").innerHTML = links;
  renderSummary(job.quality);
  $("quality").textContent = job.quality?.control_action || "";
  $("results").hidden = false;
  const previewUrl = d.translated_srt || d.original_srt;
  if (previewUrl) await showPreview(previewUrl);

  const bg = await fetch("/api/v1/jobs/" + job.job_id + "/background");
  if (bg.ok) renderBackground(await bg.json());

  const c = await (await fetch("/api/v1/jobs/" + job.job_id + "/corrections")).json();
  const cols = [["cue_id", "Cue"], ["original", "Original"], ["corrected", "Corrected"], ["reason", "Reason"], ["support_entry", "Support entry"]];
  $("corrections").innerHTML =
    "<p><strong>Grammar and logic changes</strong></p>" + table(c.grammar_changes, cols) +
    "<p><strong>Grammar and logic flags</strong></p>" + table(c.grammar_flags, cols) +
    "<p><strong>Translation flags</strong></p>" + table(c.translation_flags, cols);

}

function stageLabel(stage, reviewMode) {
  if (stage === "double-checking") {
    if (reviewMode === "focused") return "Focused review";
    if (reviewMode === "full") return "Full review";
  }
  return LABELS[stage];
}

function renderStages(job) {
  const ol = $("stages");
  // Saving is a status after the last processing step, even for older job plans.
  const stages = (job.planned_stages || []).filter(stage => stage !== "finalizing");
  const current = job.status === "failed" ? job.failed_stage : job.stage;
  const idx = current === "finalizing" ? stages.length : stages.indexOf(current);
  ol.innerHTML = stages.map((s, i) => {
    let cls = "";
    if (job.status === "failed" && s === current) cls = "failed";
    else if (job.status === "done" || i < idx) cls = "done";
    else if (i === idx) cls = "active";
    return '<li class="' + cls + '">' + esc(stageLabel(s, job.review_mode) || s) + "</li>";
  }).join("");
}

function setGenerating(generating) {
  busy = generating;
  $("submit").disabled = busy || !languagesReady;
  $("file").disabled = busy;
  $("retry-job").disabled = busy;
  $("start-over").disabled = busy;
  $("reopen").disabled = busy;
  $("review-mode").disabled = busy;
  $("upload-form").inert = busy;
  if (!busy) {
    $("stop-job").hidden = true;
    $("stop-error").hidden = true;
  }
}

function followJob(id) {
  activeJob = id;
  $("stop-job").disabled = false;
  $("stop-job").hidden = true;
  $("start-over").hidden = true;
  $("retry-job").textContent = "Retry from saved work";
  try { localStorage.setItem(lastJobKey, id); } catch { /* Session only. */ }
  $("recent-job").hidden = true;
  $("job").hidden = false;
  for (const name of ["results", "preview", "failed", "retry-job", "retry-error", "spoken-found",
                      "research-summary", "work-progress", "job-name"]) $(name).hidden = true;
  for (const name of ["background", "corrections", "stages", "downloads"]) $(name).replaceChildren();
  $("bar").classList.remove("failed");
  $("bar").style.width = "0%";
  $("progress").setAttribute("aria-valuenow", 0);
  $("percent").textContent = "0%";
  $("stage").textContent = "Queued";
  setGenerating(true);
  poll(id, ++followVersion);
}

function forgetJob(id) {
  $("recent-job").hidden = true;
  try {
    if (localStorage.getItem(lastJobKey) === id) localStorage.removeItem(lastJobKey);
  } catch { /* Storage is optional. */ }
}

async function restoreLastJob() {
  let id;
  try { id = localStorage.getItem(lastJobKey); } catch { return; }
  if (!/^job_[a-f0-9]{10}$/.test(id || "")) return;
  $("forget-job").onclick = () => forgetJob(id);
  $("reopen").onclick = () => { if (!busy) followJob(id); };
  try {
    const response = await fetch("/api/v1/jobs/" + id);
    if (response.status === 404) return forgetJob(id);
    if (!response.ok) throw new Error();
    const job = await response.json();
    if (busy || activeJob || !job.job_id || job.job_id !== id) return;
    if (job.status === "cancelled") return stopped(job);
    if (["running", "queued"].includes(job.status)) return followJob(id);
    $("recent-name").textContent = job.original_filename || job.title || "Last web job";
    $("recent-status").textContent = job.status === "done" ? "Subtitles ready"
      : job.can_retry ? "Interrupted · Saved work available" : "Previous generation failed";
    $("reopen").textContent = job.status === "done" ? "Reopen results" : "View job";
  } catch {
    $("recent-status").textContent = "Reconnect to see the latest progress";
  }
  if (!busy && !activeJob) $("recent-job").hidden = false;
}

$("retry-job").addEventListener("click", async () => {
  if (!activeJob || busy) return;
  setGenerating(true);
  $("retry-error").hidden = true;
  try {
    const queued = await postForm("/api/v1/jobs/" + activeJob + "/retry", new FormData());
    followJob(queued.job_id);
  } catch (error) {
    $("retry-error").textContent = error.message;
    $("retry-error").hidden = false;
    setGenerating(false);
  }
});

function stopped(job) {
  ++followVersion;
  activeJob = job.job_id;
  $("job").hidden = false;
  $("job-name").hidden = !job.original_filename;
  $("job-name").textContent = job.original_filename || "";
  $("stage").textContent = "Generation stopped";
  const pct = Math.max(0, Math.min(100, job.percent || 0));
  $("percent").textContent = pct + "%";
  $("bar").style.width = pct + "%";
  $("progress").setAttribute("aria-valuenow", pct);
  $("work-progress").hidden = false;
  $("work-progress").textContent = job.can_retry
    ? "Resume uses the original settings. Start over to change them."
    : "This job cannot be resumed. Start over to choose your settings.";
  $("stages").replaceChildren();
  $("retry-job").hidden = !job.can_retry;
  $("retry-job").textContent = "Resume from saved work";
  $("start-over").hidden = false;
  displaySource(null);
  setGenerating(false);
}

$("start-over").addEventListener("click", () => {
  if (busy) return;
  activeJob = null;
  $("job").hidden = true;
  $("upload-form").scrollIntoView({ block: "start" });
  ($("file").files.length ? source : $("file")).focus();
});

$("stop-job").addEventListener("click", async () => {
  const id = activeJob;
  const version = followVersion;
  const button = $("stop-job");
  if (!busy || !id || button.hidden || button.disabled) return;
  button.disabled = true;
  $("stop-error").hidden = true;
  try {
    const job = await postForm("/api/v1/jobs/" + id + "/cancel", new FormData());
    if (version !== followVersion || !busy || activeJob !== id || button.hidden) return;
    if (job.job_id !== id || job.status !== "cancelled") throw new Error();
    stopped(job);
  } catch {
    if (version !== followVersion || !busy || activeJob !== id || button.hidden) return;
    button.disabled = false;
    $("stop-error").textContent = "Couldn’t confirm the stop request. Check the connection and try again.";
    $("stop-error").hidden = false;
  }
});

async function poll(jobId, version) {
  const current = () => busy && activeJob === jobId && version === followVersion;
  if (!current()) return;
  let job;
  try {
    const res = await fetch("/api/v1/jobs/" + jobId);
    if (!current()) return;
    if (res.status === 404) {
      forgetJob(jobId);
      $("stage").textContent = "Job no longer available";
      displaySource(null);
      setGenerating(false);
      return;
    }
    if (!res.ok) throw new Error();
    job = await res.json();
  } catch {
    if (!current()) return;
    $("stage").textContent = "Reconnecting to the service…";
    setTimeout(() => poll(jobId, version), 2500);
    return;
  }
  if (!current()) return;
  if (job.status === "cancelled") return stopped(job);
  $("stop-job").hidden = !["queued", "running"].includes(job.status);
  const pct = job.status === "done" ? 100 : Math.max(0, Math.min(99.9, job.percent || 0));
  $("job-name").hidden = !job.original_filename;
  $("job-name").textContent = job.original_filename || "";
  $("bar").style.width = pct + "%";
  $("progress").setAttribute("aria-valuenow", pct);
  $("percent").textContent = pct + "%";
  renderStages(job);
  const work = job.work_progress;
  const info = [];
  if (work?.total) {
    info.push(work.completed + " of " + work.total + " " + work.unit + " complete",
      (work.total - work.completed) + " remaining");
  }
  if (work?.retries) info.push("Retries " + work.retries);
  $("work-progress").hidden = !info.length;
  $("work-progress").textContent = info.join(" · ");
  $("research-summary").hidden = !job.research_summary;
  $("research-summary").textContent = job.research_summary || "";
  if (job.spoken_language || job.speech_info?.hint_ignored || job.audio_position != null) {
    $("spoken-found").hidden = false;
    $("spoken-found").textContent = [
      job.audio_position != null && "Audio track " + (job.audio_position + 1),
      job.spoken_language && (job.subtitle_stream != null ? "Subtitle language " : "Spoken language ") + job.spoken_language,
      job.speech_info?.hint_ignored && "Speech hint unavailable",
    ].filter(Boolean).join(" · ");
  }
  if (job.status === "failed") {
    $("bar").classList.add("failed");
    $("stage").textContent = "Failed";
    $("failed").hidden = false;
    $("retry-job").hidden = !job.can_retry;
    $("failed").textContent = "Failed during " + (stageLabel(job.failed_stage, job.review_mode) || job.failed_stage) + ": " + (job.error || "");
    displaySource(null);
    setGenerating(false);
    return;
  }
  const label = stageLabel(job.stage, job.review_mode) || job.stage_label || job.stage;
  $("stage").textContent = [label, job.stage_detail].filter(Boolean).join(" · ");
  if (job.status === "done") {
    try {
      await renderResults(job);
    } catch {
      $("results").hidden = false;
      $("quality").textContent = "Could not load all result details.";
    } finally {
      displaySource(null);
      setGenerating(false);
    }
  } else {
    setTimeout(() => poll(jobId, version), 1000);
  }
}

const drop = $("drop");
$("file").addEventListener("change", () => showFile($("file").files[0]));
["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (e) => {
  e.preventDefault();
  drop.classList.add("over");
}));
["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (e) => {
  e.preventDefault();
  drop.classList.remove("over");
}));
drop.addEventListener("drop", (e) => {
  const file = e.dataTransfer.files[0];
  if (!file || $("file").disabled) return;
  const transfer = new DataTransfer();
  transfer.items.add(file);
  $("file").files = transfer.files;
  showFile(file);
});

$("submit").disabled = true;
loadLanguages().then(() => {
  languagesReady = true;
  $("submit").disabled = busy;
}).catch(() => {
  $("upload-error").hidden = false;
  $("upload-error").textContent = "Could not load languages. Refresh the page to try again.";
});
restoreLastJob();

$("upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("submit").disabled) return;
  $("upload-error").hidden = true;
  const file = $("file").files[0];
  if (!file) {
    $("upload-error").hidden = false;
    $("upload-error").textContent = "Choose a video first.";
    return;
  }
  setGenerating(true);
  displaySource(null);
  try {
    $("upload-status").hidden = false;
    $("upload-status").textContent = "Checking for audio and subtitle tracks…";
    // Inspect only on Start. A cancelled dialog can reopen without sending the video again.
    if (!pendingUpload || Date.now() >= pendingUpload.expires) {
      clearAudio();
      displaySource(null);
      const upload = new FormData();
      upload.append("file", file);
      const info = await postForm("/api/v1/subtitle-tracks", upload);
      if (!info.upload_token) throw new Error("Could not prepare the uploaded video.");
      pendingUpload = { info, hints: new Map(), expires: Date.now() + 15 * 60 * 1000 };
    }
    const { info } = pendingUpload;
    const track = !pendingUpload.audio && (info.tracks.length || info.warning) ? await chooseTrack(info) : false;
    if (track === null) {
      setGenerating(false);
      return;
    }
    if (!track && !pendingUpload.audio && info.audio_tracks?.length > 1) {
      // Return to the form for confirmation. Changing tracks never uploads again.
      await chooseAudio(info.audio_tracks);
      setGenerating(false);
      if (pendingUpload.audio) stream.focus();
      return;
    }
    if (Date.now() >= pendingUpload.expires) throw new Error("Upload expired. Press Start to upload again.");
    $("upload-status").textContent = "Starting generation…";
    const fd = new FormData();
    fd.append("upload_token", info.upload_token);
    if (track) {
      fd.append("subtitle_stream", String(track.index));
      fd.append("subtitle_fingerprint", info.fingerprint);
      displaySource($("track-language").value || "auto");
    } else if (pendingUpload.audio) {
      fd.append("audio_stream", String(pendingUpload.audio.index));
      fd.append("audio_fingerprint", info.fingerprint);
    }
    fd.append("title", $("title").value);
    fd.append("target_language", target.value);
    fd.append("spoken_language", source.value);
    fd.append("audio_preprocessing", String(!track && audioPreference));
    fd.append("research_enabled", String(research.checked));
    fd.append("review_mode", review.value);
    pendingUpload = null;
    const data = await postForm("/api/v1/jobs", fd);
    clearAudio();
    followJob(data.job_id);
  } catch (err) {
    if (!pendingUpload) clearAudio();
    displaySource(null);
    $("upload-error").hidden = false;
    $("upload-error").textContent = err.message;
    setGenerating(false);
  } finally {
    $("upload-status").hidden = true;
  }
});

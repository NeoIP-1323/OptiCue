mod preview;
mod subtitle_import;
mod notifications;
pub mod services;

use serde::Serialize;
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

use services::{
    current_health, ensure_all_services, find_project_root, release_services,
    ServiceHealth,
};

const API_BASE: &str = "http://127.0.0.1:8000";

pub const ALLOWED_EXT: &[&str] = &[
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts",
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
];

#[derive(Debug, Clone, Serialize)]
pub struct MediaFileInfo {
    pub path: String,
    pub name: String,
    pub stem: String,
    pub extension: String,
    pub size_bytes: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct StartupProgressEvent {
    pub step: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct PollJobResponse {
    pub http_status: u16,
    pub job: Option<Value>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct JobInsights {
    pub cues: Vec<Value>,
    pub background: Option<Value>,
    pub corrections: Option<Value>,
}

struct AppCloseState {
    closing: Arc<AtomicBool>,
    project_root: PathBuf,
}

fn clean_windows_path(raw: &str) -> PathBuf {
    let trimmed = raw.trim().trim_matches('"');
    let stripped = trimmed.strip_prefix(r"\\?\").unwrap_or(trimmed);
    let candidate = PathBuf::from(stripped);
    std::path::absolute(&candidate).unwrap_or(candidate)
}

pub fn validate_media_path(raw: &str) -> Result<MediaFileInfo, String> {
    if raw.trim().is_empty() {
        return Err("Choose a video or audio file first.".to_string());
    }
    let resolved = clean_windows_path(raw);
    let meta = fs::metadata(&resolved)
        .map_err(|_| "That file could not be opened or no longer exists.".to_string())?;
    if !meta.is_file() {
        return Err("Folders cannot be processed directly. Choose a video or audio file.".to_string());
    }
    let ext = resolved
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| format!(".{}", e.to_ascii_lowercase()))
        .unwrap_or_default();
    if !ALLOWED_EXT.contains(&ext.as_str()) {
        let shown = if ext.is_empty() { "(none)" } else { ext.as_str() };
        return Err(format!(
            "Unsupported file type: {}. Choose a supported video or audio file.",
            shown
        ));
    }
    let size_bytes = meta.len();
    if size_bytes == 0 {
        return Err("The selected file is empty (0 bytes).".to_string());
    }
    let name = resolved
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("video")
        .to_string();
    let stem = resolved
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("subtitle")
        .to_string();
    Ok(MediaFileInfo {
        path: resolved.to_string_lossy().to_string(),
        name,
        stem,
        extension: ext,
        size_bytes,
    })
}

fn extract_api_detail(body: &str, fallback: &str) -> String {
    if let Ok(val) = serde_json::from_str::<Value>(body) {
        if let Some(detail) = val.get("detail") {
            if let Some(s) = detail.as_str() {
                if !s.trim().is_empty() {
                    return s.to_string();
                }
            }
            return detail.to_string();
        }
    }
    let trimmed = body.trim();
    if trimmed.is_empty() {
        fallback.to_string()
    } else {
        trimmed.chars().take(400).collect()
    }
}

fn build_multipart_fields(fields: &[(&str, &str)]) -> (Vec<u8>, String) {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(1);
    let boundary = format!("----SubtitleDesktop{:x}", nanos);
    let mut body = Vec::with_capacity(1024);
    for (name, value) in fields {
        body.extend_from_slice(format!("--{}\r\n", boundary).as_bytes());
        body.extend_from_slice(
            format!("Content-Disposition: form-data; name=\"{}\"\r\n\r\n", name).as_bytes(),
        );
        body.extend_from_slice(value.as_bytes());
        body.extend_from_slice(b"\r\n");
    }
    body.extend_from_slice(format!("--{}--\r\n", boundary).as_bytes());
    (body, boundary)
}

#[tauri::command]
async fn inspect_media_file(path: String) -> Result<MediaFileInfo, String> {
    tauri::async_runtime::spawn_blocking(move || validate_media_path(&path))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn open_subtitle_editor(
    window: WebviewWindow,
    local_path: String,
    job_id: String,
) -> Result<(), String> {
    if window.label() != "main"
        || !job_id.starts_with("job_")
        || !job_id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
    {
        return Err("Invalid editor request.".into());
    }
    let media = inspect_media_file(local_path).await?;
    show_editor(window, media, job_id, None)
}

#[tauri::command]
async fn open_import_editor(
    window: WebviewWindow, local_path: String, subtitle_path: String,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("Open subtitle files from the main window.".into());
    }
    let (media, id, subtitle) = tauri::async_runtime::spawn_blocking(move || {
        let media = validate_media_path(&local_path)?;
        let (id, subtitle) = subtitle_import::load(&media, &subtitle_path)?;
        Ok::<_, String>((media, id, subtitle))
    }).await.map_err(|e| e.to_string())??;
    show_editor(window, media, id, Some(subtitle))
}

fn show_editor(
    window: WebviewWindow, media: MediaFileInfo, job_id: String, subtitle: Option<subtitle_import::Subtitle>,
) -> Result<(), String> {
    let app = window.app_handle();
    let label = format!("{}{job_id}", preview::PREFIX);
    if let Some(editor) = app.get_webview_window(&label) {
        editor.unminimize().map_err(|e| e.to_string())?;
        return editor.set_focus().map_err(|e| e.to_string());
    }
    let title = format!("Preview & Edit — {}", media.name);
    let editors = app.state::<preview::Editors>();
    let close_state = app.state::<AppCloseState>();
    if close_state.closing.load(Ordering::SeqCst) {
        return Err("The application is closing.".into());
    }
    editors.reserve(&label, media, subtitle)?;
    // Use a separate top-level window so the generator stays accessible.
    let url = WebviewUrl::App(format!("index.html?editor=1&jobId={job_id}").into());
    let editor = WebviewWindowBuilder::new(app, &label, url)
        .title(title)
        .decorations(false)
        .inner_size(1160.0, 820.0)
        .min_inner_size(800.0, 600.0)
        .prevent_overflow()
        .center()
        .build()
        .map_err(|e| {
            editors.release(&label);
            format!("Could not open the editor: {e}")
        })?;
    if close_state.closing.load(Ordering::SeqCst) {
        let _ = editor.destroy();
    }
    Ok(())
}

#[tauri::command]
fn editor_media(window: WebviewWindow) -> Result<MediaFileInfo, String> {
    window.state::<preview::Editors>().media(window.label())
        .ok_or_else(|| "No media is associated with this editor.".into())
}

#[tauri::command]
fn editor_subtitle(window: WebviewWindow) -> Result<subtitle_import::Subtitle, String> {
    window.state::<preview::Editors>().subtitle(window.label())
        .ok_or_else(|| "No subtitle file is associated with this editor.".into())
}

#[tauri::command]
async fn assist_subtitles(window: WebviewWindow, batch: Value) -> Result<Value, String> {
    let job_id = window
        .label()
        .strip_prefix(preview::PREFIX)
        .filter(|_| window.state::<preview::Editors>().media(window.label()).is_some())
        .ok_or_else(|| "Open Preview & Edit to use the AI Assistant.".to_string())?;
    let url = if job_id.starts_with("import_") {
        format!("{API_BASE}/api/v1/editor/assistant")
    } else {
        format!("{API_BASE}/api/v1/jobs/{job_id}/assistant")
    };
    tauri::async_runtime::spawn_blocking(move || {
        let agent = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(620))
            .build();
        match agent.post(&url).send_json(batch) {
            Ok(resp) => resp.into_json::<Value>().map_err(|e| e.to_string()),
            Err(ureq::Error::Status(code, resp)) => {
                let body = resp.into_string().unwrap_or_default();
                let status = format!("AI Assistant returned HTTP {code}");
                let detail = extract_api_detail(&body, &status);
                // Older local services returned 502 for a rejected batch. Keep
                // that status so the editor can isolate it from service outages.
                if code == 502 && detail != status {
                    Err(format!("{status}. {detail}"))
                } else {
                    Err(detail)
                }
            }
            Err(e) => Err(format!("Could not reach the subtitle service: {e}")),
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn get_service_health() -> Result<ServiceHealth, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let root = find_project_root();
        Ok(current_health(&root))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn ensure_backend_services(app: AppHandle) -> Result<ServiceHealth, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let root = find_project_root();
        ensure_all_services(&root, |step, msg| {
            let _ = app.emit(
                "service-startup",
                StartupProgressEvent {
                    step: step.to_string(),
                    message: msg.to_string(),
                },
            );
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn fetch_languages() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let agent = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(6))
            .build();
        match agent.get(&format!("{}/api/v1/languages", API_BASE)).call() {
            Ok(resp) => {
                let text = resp.into_string().map_err(|e| e.to_string())?;
                serde_json::from_str::<Value>(&text).map_err(|e| e.to_string())
            }
            Err(ureq::Error::Status(code, resp)) => {
                let body = resp.into_string().unwrap_or_default();
                Err(extract_api_detail(
                    &body,
                    &format!("Language request returned HTTP {}", code),
                ))
            }
            Err(e) => Err(format!("The subtitle service is not reachable: {}", e)),
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

fn post_local_form(endpoint: &str, fields: &[(&str, &str)]) -> Result<Value, String> {
    let (body, boundary) = build_multipart_fields(fields);
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(60))
        .redirects(0)
        .build();
    match agent
        .post(&format!("{API_BASE}/api/v1/{endpoint}"))
        .set("Content-Type", &format!("multipart/form-data; boundary={boundary}"))
        .send_bytes(&body)
    {
        Ok(resp) => {
            let text = resp.into_string().map_err(|e| e.to_string())?;
            serde_json::from_str::<Value>(&text).map_err(|e| e.to_string())
        }
        Err(ureq::Error::Status(code, resp)) => {
            let text = resp.into_string().unwrap_or_default();
            Err(extract_api_detail(&text, &format!("Subtitle service returned HTTP {code}.")))
        }
        Err(e) => Err(format!("Could not connect to subtitle service: {e}")),
    }
}

// An older API silently ignores extra job fields. Check at inspection and
// again at submission in case the local service restarted in between.
fn require_job_support(embedded: bool, audio_preprocessing: Option<bool>, selected_audio: bool) -> Result<(), String> {
    let (code, body) = services::http_get(&format!("{API_BASE}/api/v1/health"), 3000);
    if code != 200 {
        return Err("The subtitle service isn't ready yet.".into());
    }
    let health: Value = serde_json::from_str(&body).unwrap_or_default();
    if selected_audio && health["audio_tracks"] != true {
        return Err("Restart the subtitle service to select an audio track.".into());
    }
    check_job_support(&health, embedded, audio_preprocessing)
}

fn check_job_support(
    health: &Value,
    embedded: bool,
    audio_preprocessing: Option<bool>,
) -> Result<(), String> {
    if health["status"] != "ok" || health["generation_options"] != true {
        return Err("Restart the subtitle service to use your generation settings.".into());
    }
    if health["job_cancellation"] != true {
        return Err("Restart the subtitle service to enable stopping and resuming jobs.".into());
    }
    if embedded && health["embedded_subtitles"] != true {
        return Err("Restart the subtitle service to use built-in subtitles.".into());
    }
    if !embedded && audio_preprocessing.is_some() && health["audio_preprocessing"] != true {
        return Err("Restart the subtitle service to apply your audio preprocessing setting.".into());
    }
    Ok(())
}

fn audio_preprocessing_field(requested: Option<bool>, embedded: bool) -> (&'static str, &'static str) {
    let enabled = !embedded && requested.unwrap_or(true);
    ("audio_preprocessing", if enabled { "true" } else { "false" })
}

#[tauri::command]
async fn inspect_subtitle_tracks(local_path: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let info = validate_media_path(&local_path)?;
        require_job_support(true, None, false)?;
        post_local_form("subtitle-tracks", &[("local_path", info.path.as_str())])
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn create_subtitle_job(
    local_path: String,
    title: String,
    target_language: String,
    spoken_language: String,
    audio_preprocessing: Option<bool>,
    research_enabled: bool,
    review_mode: String,
    release_models: bool,
    subtitle_stream: Option<u32>,
    subtitle_fingerprint: Option<String>,
    audio_stream: Option<u32>,
    audio_fingerprint: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let info = validate_media_path(&local_path)?;
        let mut fields = vec![
            ("title", title.trim()),
            ("target_language", target_language.trim()),
            ("spoken_language", spoken_language.trim()),
            audio_preprocessing_field(audio_preprocessing, subtitle_stream.is_some()),
            ("research_enabled", if research_enabled { "true" } else { "false" }),
            ("review_mode", review_mode.as_str()),
            ("release_models", if release_models { "true" } else { "false" }),
            ("local_path", info.path.as_str()),
        ];
        let index = subtitle_stream.map(|n| n.to_string());
        match (index.as_deref(), subtitle_fingerprint.as_deref()) {
            (Some(stream), Some(key)) if !key.trim().is_empty() => {
                fields.push(("subtitle_stream", stream));
                fields.push(("subtitle_fingerprint", key));
            }
            (None, None) => {}
            _ => return Err("Select the built-in subtitle track again.".into()),
        }
        let audio_index = audio_stream.map(|n| n.to_string());
        match (audio_index.as_deref(), audio_fingerprint.as_deref()) {
            (Some(stream), Some(key)) if !key.trim().is_empty() && subtitle_stream.is_none() => {
                fields.push(("audio_stream", stream));
                fields.push(("audio_fingerprint", key));
            }
            (None, None) => {}
            _ => return Err("Select the audio track again.".into()),
        }
        require_job_support(subtitle_stream.is_some(), audio_preprocessing, audio_stream.is_some())?;
        post_local_form("jobs", &fields)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn recover_subtitle_job(
    window: WebviewWindow,
    job_id: String,
    local_path: String,
    retry: bool,
) -> Result<Value, String> {
    if window.label() != "main"
        || !job_id.starts_with("job_")
        || !job_id.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
        || local_path.trim().is_empty()
    {
        return Err("Invalid job recovery request.".into());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let state = post_local_form(
            &format!("jobs/{job_id}/reconnect"),
            &[("local_path", &local_path)],
        )?;
        if state["job"]["job_id"].as_str() != Some(job_id.as_str()) {
            return Err("The subtitle service returned a different job.".into());
        }
        if !retry || !matches!(state["job"]["status"].as_str(), Some("failed" | "cancelled")) {
            return Ok(state);
        }
        if state["media_ok"] != true {
            return Err(state["problem"].as_str().unwrap_or("The original media is unavailable.").to_owned());
        }
        let queued = post_local_form(&format!("jobs/{job_id}/retry"), &[])?;
        Ok(serde_json::json!({"job": queued, "media_ok": true}))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn cancel_subtitle_job(window: WebviewWindow, job_id: String) -> Result<Value, String> {
    if window.label() != "main" || !job_id.starts_with("job_")
        || !job_id.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
    {
        return Err("Invalid stop request.".into());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let job = post_local_form(&format!("jobs/{job_id}/cancel"), &[])?;
        if job["job_id"].as_str() != Some(job_id.as_str()) || job["status"] != "cancelled" {
            return Err("The subtitle service did not confirm the stop request.".into());
        }
        Ok(job)
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn poll_subtitle_job(job_id: String) -> Result<PollJobResponse, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let agent = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(15))
            .build();
        let url = format!("{}/api/v1/jobs/{}", API_BASE, job_id.trim());
        match agent.get(&url).call() {
            Ok(resp) => {
                let status = resp.status();
                let text = resp.into_string().unwrap_or_default();
                match serde_json::from_str::<Value>(&text) {
                    Ok(val) => Ok(PollJobResponse {
                        http_status: status,
                        job: Some(val),
                        error: None,
                    }),
                    Err(e) => Ok(PollJobResponse {
                        http_status: 0,
                        job: None,
                        error: Some(format!("Invalid JSON response: {}", e)),
                    }),
                }
            }
            Err(ureq::Error::Status(code, resp)) => {
                let body = resp.into_string().unwrap_or_default();
                Ok(PollJobResponse {
                    http_status: code,
                    job: None,
                    error: Some(extract_api_detail(
                        &body,
                        &format!("Progress request returned HTTP {}", code),
                    )),
                })
            }
            Err(e) => Ok(PollJobResponse {
                http_status: 0,
                job: None,
                error: Some(e.to_string()),
            }),
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

fn fetch_subtitle_from_api(download_path: &str) -> Result<String, String> {
    let trimmed = download_path.trim();
    if !trimmed.starts_with("/api/v1/jobs/") {
        return Err("Invalid subtitle download path.".to_string());
    }
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(60))
        .build();
    match agent.get(&format!("{}{}", API_BASE, trimmed)).call() {
        Ok(resp) => resp.into_string().map_err(|e| e.to_string()),
        Err(ureq::Error::Status(code, resp)) => {
            let body = resp.into_string().unwrap_or_default();
            Err(extract_api_detail(
                &body,
                &format!("Could not fetch subtitle (HTTP {})", code),
            ))
        }
        Err(e) => Err(format!("Could not fetch subtitle: {}", e)),
    }
}

#[tauri::command]
async fn fetch_subtitle_text(download_path: String) -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(move || fetch_subtitle_from_api(&download_path))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn save_subtitle_file(
    download_path: String,
    destination_path: String,
) -> Result<usize, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let content = fetch_subtitle_from_api(&download_path)?;
        write_subtitle(&destination_path, &content)
    })
    .await
    .map_err(|e| e.to_string())?
}

fn validate_subtitle_path(dest: &Path) -> Result<(), String> {
    let ext = dest.extension().and_then(|s| s.to_str()).unwrap_or("");
    if !["srt", "vtt", "ass"].iter().any(|allowed| ext.eq_ignore_ascii_case(allowed)) {
        return Err("Choose a subtitle file ending in .srt, .vtt or .ass.".into());
    }
    Ok(())
}

fn write_subtitle(destination_path: &str, text: &str) -> Result<usize, String> {
    let dest = Path::new(destination_path.trim());
    validate_subtitle_path(dest)?;
    if let Some(parent) = dest.parent().filter(|path| !path.as_os_str().is_empty()) {
        fs::create_dir_all(parent).map_err(|e| format!("Could not create folder: {e}"))?;
    }
    fs::write(dest, text.as_bytes()).map_err(|e| format!("Could not save subtitle file: {e}"))?;
    Ok(text.len())
}

// Quick export is only requested by an explicit Export click. A conflicting
// filename or unavailable folder returns control to the native Save As dialog.
fn write_new_subtitle(path: &Path, text: &str) -> Result<bool, String> {
    use std::io::Write;
    validate_subtitle_path(path)?;
    if !path.is_absolute() || !path.parent().is_some_and(Path::is_dir) {
        return Ok(false);
    }
    let mut file = match fs::OpenOptions::new().write(true).create_new(true).open(path) {
        Ok(file) => file,
        Err(err) if matches!(err.kind(), std::io::ErrorKind::AlreadyExists
            | std::io::ErrorKind::PermissionDenied | std::io::ErrorKind::NotFound) => return Ok(false),
        Err(err) => return Err(format!("Could not create subtitle file: {err}")),
    };
    file.write_all(text.as_bytes()).map_err(|e| format!("Could not save subtitle file: {e}"))?;
    Ok(true)
}

#[tauri::command]
async fn save_new_subtitle(
    destination_path: String, text: Option<String>, download_path: Option<String>,
) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let data = match text {
            Some(edited) => edited,
            None => fetch_subtitle_from_api(download_path.as_deref().ok_or("No subtitle selected.")?)?,
        };
        write_new_subtitle(Path::new(&destination_path), &data)
    }).await.map_err(|e| e.to_string())?
}

fn show_folder(folder: &Path) -> Result<(), String> {
    if !folder.is_dir() || !folder.is_absolute() {
        return Err("Folder is no longer available.".into());
    }
    std::process::Command::new("explorer.exe").arg(folder).spawn()
        .map(|_| ()).map_err(|e| format!("Could not open the folder: {e}"))
}

#[tauri::command]
fn open_logs_folder() -> Result<(), String> {
    let dir = find_project_root().join("logs");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    show_folder(&dir)
}

fn models_response(result: Result<ureq::Response, ureq::Error>) -> Result<Value, String> {
    match result {
        Ok(resp) => resp.into_json::<Value>().map_err(|e| e.to_string()),
        // An API started by an older version has no model list.
        Err(ureq::Error::Status(404, _)) => Err("Restart OptiCue to manage models.".into()),
        Err(ureq::Error::Status(code, resp)) => {
            let body = resp.into_string().unwrap_or_default();
            Err(extract_api_detail(&body, &format!("Model request returned HTTP {code}.")))
        }
        Err(_) => Err("The subtitle service isn't ready yet.".into()),
    }
}

#[tauri::command]
async fn list_models() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(15)).build();
        models_response(agent.get(&format!("{API_BASE}/api/v1/models")).call())
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn select_model(window: WebviewWindow, model_id: String) -> Result<Value, String> {
    if window.label() != "main" {
        return Err("Change the model from the main window.".into());
    }
    tauri::async_runtime::spawn_blocking(move || {
        let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(40)).build();
        models_response(agent.post(&format!("{API_BASE}/api/v1/models/select"))
            .send_json(serde_json::json!({"id": model_id})))
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
fn open_models_folder() -> Result<(), String> {
    let dir = find_project_root().join("models").join("llm");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    show_folder(&dir)
}

#[tauri::command]
fn open_export_folder(destination_path: String) -> Result<(), String> {
    let file = Path::new(&destination_path);
    validate_subtitle_path(file)?;
    if !file.is_file() {
        return Err("Saved file no longer available.".into());
    }
    show_folder(file.parent().ok_or("Missing export folder.")?)
}

#[tauri::command]
fn notify_generation(window: WebviewWindow, event: String, sound: bool) -> Result<(), String> {
    if window.label() != "main" {
        return Err("Notifications are only available from the generator.".into());
    }
    notifications::send(&window, &event, sound)
}

#[tauri::command]
async fn save_edited_subtitle(destination_path: String, text: String) -> Result<usize, String> {
    tauri::async_runtime::spawn_blocking(move || write_subtitle(&destination_path, &text))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn fetch_job_insights(job_id: String, include_words: Option<bool>) -> Result<JobInsights, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let id = job_id.trim();
        let agent = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(20))
            .build();

        let query = if include_words == Some(true) { "?include_words=true" } else { "" };
        let cues = agent
            .get(&format!("{}/api/v1/jobs/{}/cues{}", API_BASE, id, query))
            .call()
            .ok()
            .and_then(|r| r.into_string().ok())
            .and_then(|t| serde_json::from_str::<Value>(&t).ok())
            .and_then(|v| v.get("cues").and_then(|c| c.as_array()).cloned())
            .unwrap_or_default();

        let background = agent
            .get(&format!("{}/api/v1/jobs/{}/background", API_BASE, id))
            .call()
            .ok()
            .and_then(|r| r.into_string().ok())
            .and_then(|t| serde_json::from_str::<Value>(&t).ok());

        let corrections = agent
            .get(&format!("{}/api/v1/jobs/{}/corrections", API_BASE, id))
            .call()
            .ok()
            .and_then(|r| r.into_string().ok())
            .and_then(|t| serde_json::from_str::<Value>(&t).ok());

        Ok(JobInsights {
            cues,
            background,
            corrections,
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

pub fn run() {
    let project_root = find_project_root();
    services::init_logging(&project_root);
    let close_state = AppCloseState {
        closing: Arc::new(AtomicBool::new(false)),
        project_root,
    };

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(close_state)
        .manage(preview::Editors::default())
        .register_asynchronous_uri_scheme_protocol("preview", |ctx, request, responder| {
            let app = ctx.app_handle().clone();
            let label = ctx.webview_label().to_owned();
            tauri::async_runtime::spawn_blocking(move || {
                let root = app.state::<AppCloseState>();
                let media = app.state::<preview::Editors>()
                    .stream(&label, request.uri().path(), &root.project_root);
                responder.respond(preview::response(media, request));
            });
        })
        .on_window_event(|window, event| {
            if window.label() != "main" {
                if let WindowEvent::Destroyed = event {
                    window.state::<preview::Editors>().release(window.label());
                }
                return;
            }
            if let WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<AppCloseState>();
                if state.closing.swap(true, Ordering::SeqCst) {
                    api.prevent_close();
                    return;
                }
                api.prevent_close();
                notifications::remove(window);
                let _ = window.emit("app-closing", true);
                let root = state.project_root.clone();
                let win = window.clone();
                std::thread::spawn(move || {
                    for (label, editor) in win.webview_windows() {
                        if label.starts_with(preview::PREFIX) {
                            let _ = editor.destroy();
                        }
                    }
                    release_services(&root);
                    let _ = win.destroy();
                });
            }
        })
        .invoke_handler(tauri::generate_handler![
            inspect_media_file,
            inspect_subtitle_tracks,
            open_subtitle_editor,
            open_import_editor,
            editor_media,
            editor_subtitle,
            assist_subtitles,
            notify_generation,
            open_logs_folder,
            list_models,
            select_model,
            open_models_folder,
            open_export_folder,
            save_new_subtitle,
            get_service_health,
            ensure_backend_services,
            fetch_languages,
            create_subtitle_job,
            cancel_subtitle_job,
            poll_subtitle_job,
            recover_subtitle_job,
            fetch_subtitle_text,
            save_subtitle_file,
            save_edited_subtitle,
            fetch_job_insights,
        ])
        .run(tauri::generate_context!())
        .expect("error while running OptiCue desktop application");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn audio_preprocessing_defaults_on_only_for_audio_jobs() {
        for (requested, embedded, expected) in [
            (None, false, "true"),
            (Some(true), false, "true"),
            (Some(false), false, "false"),
            (None, true, "false"),
            (Some(true), true, "false"),
            (Some(false), true, "false"),
        ] {
            let field = audio_preprocessing_field(requested, embedded);
            let (body, _) = build_multipart_fields(&[field]);
            let payload = String::from_utf8(body).unwrap();
            assert!(payload.contains(&format!("name=\"audio_preprocessing\"\r\n\r\n{expected}\r\n")));
        }
    }

    #[test]
    fn older_apis_cannot_silently_ignore_explicit_audio_preferences() {
        let mut api = serde_json::json!({
            "status": "ok", "generation_options": true, "embedded_subtitles": true
        });
        assert!(check_job_support(&api, false, None).is_err());
        api["job_cancellation"] = Value::Bool(true);
        assert!(check_job_support(&api, false, Some(false)).is_err());
        assert!(check_job_support(&api, false, Some(true)).is_err());
        assert!(check_job_support(&api, false, None).is_ok());
        assert!(check_job_support(&api, true, Some(false)).is_ok());
        api["audio_preprocessing"] = Value::Bool(true);
        assert!(check_job_support(&api, false, Some(false)).is_ok());
        api["embedded_subtitles"] = Value::Bool(false);
        assert!(check_job_support(&api, true, Some(true)).is_err());
    }

    #[test]
    fn validates_allowed_extensions_and_rejects_bad_types() {
        let tmp = std::env::temp_dir().join("itp4258_tauri_test");
        let _ = fs::create_dir_all(&tmp);
        let good = tmp.join("sample_clip.mkv");
        let bad = tmp.join("notes.txt");
        let empty = tmp.join("empty.mp4");
        fs::write(&good, b"fake video bytes").unwrap();
        fs::write(&bad, b"text").unwrap();
        fs::write(&empty, b"").unwrap();

        let info = validate_media_path(&good.to_string_lossy()).expect("mkv should pass");
        assert_eq!(info.extension, ".mkv");
        assert_eq!(info.stem, "sample_clip");
        assert!(info.size_bytes > 0);
        assert!(!info.path.starts_with(r"\\?\"));

        let err_bad = validate_media_path(&bad.to_string_lossy()).unwrap_err();
        assert!(err_bad.contains("Unsupported file type: .txt"), "{}", err_bad);

        let err_dir = validate_media_path(&tmp.to_string_lossy()).unwrap_err();
        assert!(err_dir.contains("Folders cannot be processed"), "{}", err_dir);

        let err_empty = validate_media_path(&empty.to_string_lossy()).unwrap_err();
        assert!(err_empty.contains("empty"), "{}", err_empty);
    }

    #[test]
    fn builds_utf8_multipart_with_cjk_and_brackets() {
        let sample_path = r"C:\Samples\[測試][映像]\[Sample Film][Director's Cut].mkv";
        let (body, boundary) = build_multipart_fields(&[
            ("title", ""),
            ("target_language", "zh-Hant"),
            ("spoken_language", "auto"),
            ("local_path", sample_path),
        ]);
        let text = String::from_utf8(body).unwrap();
        assert!(text.contains(&boundary));
        assert!(text.contains(sample_path));
        assert!(text.contains("name=\"local_path\""));
    }

    #[test]
    fn edited_subtitles_only_write_utf8_to_subtitle_destinations() {
        let folder = std::env::temp_dir().join(format!("subtitle-export-{}", std::process::id()));
        let text = "影片 · ひかり";
        for name in ["sample.srt", "sample.VTT", "sample.ass", "sample.ASS"] {
            let file = folder.join(name);
            assert_eq!(write_subtitle(&file.to_string_lossy(), text).unwrap(), text.len());
            assert_eq!(fs::read(&file).unwrap(), text.as_bytes());
            fs::remove_file(file).unwrap();
        }
        let video = folder.join("sample.srt.mp4");
        assert!(write_subtitle(&video.to_string_lossy(), text).is_err());
        assert!(!video.exists());
        fs::remove_dir(folder).unwrap();
    }

    #[test]
    fn quick_export_never_overwrites_or_creates_a_missing_directory() {
        let folder = std::env::temp_dir().join(format!("quick-subtitle-{}", std::process::id()));
        let dest = folder.join("episode.zh-Hant.srt");
        assert!(!write_new_subtitle(&dest, "missing").unwrap());
        fs::create_dir(&folder).unwrap();
        assert!(write_new_subtitle(&dest, "first").unwrap());
        assert!(!write_new_subtitle(&dest, "next").unwrap());
        assert_eq!(fs::read_to_string(&dest).unwrap(), "first");
        assert!(write_new_subtitle(&folder.join("episode.mp4"), "no").is_err());
        fs::remove_file(dest).unwrap();
        fs::remove_dir(folder).unwrap();
    }

    #[test]
    fn finds_project_root_containing_app_main() {
        let root = find_project_root();
        assert!(root.join("app").join("main.py").is_file(), "root: {:?}", root);
    }
}


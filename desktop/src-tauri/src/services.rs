use serde::Serialize;
use std::collections::HashMap;
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::windows::io::{FromRawHandle, OwnedHandle};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, SYSTEMTIME};
use windows_sys::Win32::System::JobObjects::{
    CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::SystemInformation::GetLocalTime;
use windows_sys::Win32::System::Threading::{
    CreateMutexW, ReleaseMutex, WaitForSingleObject, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW,
};

// Combining DETACHED_PROCESS with CREATE_NO_WINDOW makes Windows ignore the latter.
const START_FLAGS: u32 = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP;

pub(crate) const APP_TITLE: &str = "OptiCue";
const MUTEX_NAME: &str = "Local\\ITP4258_OptiCue_Launcher";
// Matches app/process_logs.py. All desktop instances sharing the local ports
// hold a non-inheritable lease. Existing, independently launched servers never join.
const SERVICE_JOB: &str = r"Local\OptiCue.Services.v1";
static SERVICE_LEASE: Mutex<Option<OwnedHandle>> = Mutex::new(None);
const OLLAMA_MODEL: &str = "gemma4:12b";
const SPEECH_URL: &str = "http://127.0.0.1:8101";
const MAX_LOG_BYTES: u64 = 5 * 1024 * 1024;

#[derive(Debug, Clone, Serialize)]
pub struct ServiceHealth {
    pub ollama_ready: bool,
    pub ollama_model_ready: bool,
    pub speech_ready: bool,
    pub api_ready: bool,
    pub llm_provider: Option<String>,
    pub llm_model: Option<String>,
    pub llm_model_configured: Option<bool>,
    pub local_ollama: Option<bool>,
    pub ffmpeg_ready: Option<bool>,
    pub ffprobe_ready: Option<bool>,
    pub all_ready: bool,
    pub project_root: String,
}

pub fn find_project_root() -> PathBuf {
    if let Ok(explicit) = std::env::var("SUBTITLE_PROJECT_ROOT") {
        let p = PathBuf::from(explicit.trim());
        if p.join("app").join("main.py").is_file() {
            return std::path::absolute(&p).unwrap_or(p);
        }
    }
    let mut seeds: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            seeds.push(parent.to_path_buf());
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        seeds.push(cwd);
    }
    for seed in &seeds {
        let mut cur: Option<&Path> = Some(seed.as_path());
        while let Some(dir) = cur {
            if dir.join("app").join("main.py").is_file() {
                return dir.to_path_buf();
            }
            cur = dir.parent();
        }
    }
    // Keep diagnostics beside a misplaced executable. Startup will explain
    // which project files are missing instead of opening another installation.
    seeds.into_iter().next().unwrap_or_else(|| PathBuf::from("."))
}

// Match launcher.py. Only look for a service's executable when its port is free.
// Explicit overrides take precedence, including when the specified path is invalid.
struct LauncherPaths {
    root: PathBuf,
    profile: Option<PathBuf>,
    local_app_data: Option<PathBuf>,
    search: Vec<PathBuf>,
    speech: Option<PathBuf>,
    ollama: Option<PathBuf>,
    ffmpeg: Option<PathBuf>,
}

impl LauncherPaths {
    fn new(root: &Path, get: impl Fn(&str) -> Option<OsString>) -> Self {
        let explicit = |key| {
            get(key).and_then(|s| {
                let path = s.to_string_lossy();
                let path = path.trim().trim_matches('"');
                (!path.is_empty()).then(|| root.join(path))
            })
        };
        Self {
            root: root.to_owned(),
            profile: get("USERPROFILE").map(PathBuf::from).filter(|p| p.is_absolute()),
            local_app_data: get("LOCALAPPDATA").map(PathBuf::from).filter(|p| p.is_absolute()),
            search: std::env::split_paths(&get("PATH").unwrap_or_default())
                .filter(|p| p.is_absolute())
                .collect(),
            speech: explicit("OPTICUE_COHERE_PYTHON"),
            ollama: explicit("OPTICUE_OLLAMA_EXE"),
            ffmpeg: explicit("OPTICUE_FFMPEG_BIN"),
        }
    }

    fn cohere_python(&self) -> Option<PathBuf> {
        if let Some(exe) = &self.speech {
            return exe.is_file().then(|| exe.clone());
        }
        let legacy = self.profile.as_ref().map(|p| p.join(r"cohere-transcribe-test\.venv"));
        std::iter::once(self.root.join(".venv-cohere"))
            .chain(legacy)
            .map(|p| service_python(p.join(r"Scripts\python.exe")))
            .find(|p| p.is_file())
    }

    fn ollama_exe(&self) -> Option<PathBuf> {
        if let Some(exe) = &self.ollama {
            return exe.is_file().then(|| exe.clone());
        }
        std::iter::once(self.root.join(r"ollama\ollama.exe"))
            .chain(self.local_app_data
            .iter()
            .map(|p| p.join(r"Programs\Ollama\ollama.exe")))
            .chain(self.search.iter().map(|p| p.join("ollama.exe")))
            .find(|p| p.is_file())
    }

    fn ffmpeg_bin(&self) -> Result<Option<PathBuf>, String> {
        let complete = |p: &PathBuf| p.join("ffmpeg.exe").is_file() && p.join("ffprobe.exe").is_file();
        if let Some(folder) = &self.ffmpeg {
            return if complete(folder) {
                Ok(Some(folder.clone()))
            } else {
                Err("Set OPTICUE_FFMPEG_BIN to a folder containing both ffmpeg.exe and ffprobe.exe.".into())
            };
        }
        // A split installation can still work via the API's inherited PATH.
        Ok(std::iter::once(self.root.join(r"ffmpeg\bin"))
            .chain(self.search.iter().cloned())
            .chain(std::iter::once(PathBuf::from(r"C:\ffmpeg\bin")))
            .find(complete))
    }
}

fn local_timestamp() -> String {
    unsafe {
        let mut st: SYSTEMTIME = std::mem::zeroed();
        GetLocalTime(&mut st);
        format!(
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond
        )
    }
}

// The launcher and the fallback Python UI can both write these two files.
// Share the per-file mutex and recovery convention with app/process_logs.py.
fn write_record(root: &Path, name: &str, message: &str) -> io::Result<()> {
    let _lock = LauncherMutexGuard::named(&format!(r"Local\ITP4258_Subtitle_Log_{name}"), 1000)
        .ok_or_else(|| io::Error::new(io::ErrorKind::TimedOut, "Log is busy"))?;
    let dir = root.join("logs");
    fs::create_dir_all(&dir)?;
    let path = dir.join(name);
    let pending = dir.join(format!("{name}.rotating"));
    let record = format!("{} {}\n", local_timestamp(), message.replace(['\n', '\r'], " "));
    if path.try_exists()? && path.metadata()?.len() + record.len() as u64 > MAX_LOG_BYTES {
        fs::rename(&path, &pending)?;
    }
    if pending.try_exists()? {
        for n in (1..=2).rev() {
            let previous = dir.join(format!("{name}.{n}"));
            if previous.try_exists()? {
                fs::rename(previous, dir.join(format!("{name}.{}", n + 1)))?;
            }
        }
        fs::rename(pending, dir.join(format!("{name}.1")))?;
    }
    OpenOptions::new().create(true).append(true).open(path)?.write_all(record.as_bytes())
}

// Only fixed launcher status and process IDs belong here. Never log job text,
// request bodies, environment values, or unfiltered server responses.
fn append_log(project_root: &Path, message: &str) {
    let _ = write_record(project_root, "launcher.log", message);
}

pub fn init_logging(root: &Path) {
    append_log(root, "Desktop started.");
    match open_service_job(SERVICE_JOB) {
        Ok(lease) => *SERVICE_LEASE.lock().unwrap() = Some(lease),
        Err(error) => append_log(root, &format!("Could not set up service cleanup: {error}")),
    }
    let root = root.to_owned();
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        // A panic payload can contain local media or a request. Record only its code location.
        let message = match info.location() {
            Some(location) => format!("Desktop panic at {location}"),
            None => "Desktop panic at unknown location".to_owned(),
        };
        let _ = write_record(&root, "desktop.crash.log", &message);
        previous(info);
    }));
}

fn open_service_job(name: &str) -> io::Result<OwnedHandle> {
    let wide: Vec<_> = name.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), wide.as_ptr());
        if job.is_null() {
            return Err(io::Error::last_os_error());
        }
        let lease = OwnedHandle::from_raw_handle(job);
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            std::ptr::from_ref(&limits).cast(),
            std::mem::size_of_val(&limits) as u32,
        ) == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(lease)
    }
}

pub fn release_services(root: &Path) {
    // No startup mutex, port scan or taskkill. Windows also releases this
    // handle on a forced process exit, including during service startup.
    if SERVICE_LEASE.lock().unwrap().take().is_some() {
        append_log(root, "Close: released service lease. Last owner stops the managed processes.");
    }
}

struct LauncherMutexGuard {
    handle: HANDLE,
    held: bool,
}

impl LauncherMutexGuard {
    fn acquire(timeout_ms: u32) -> Option<Self> {
        Self::named(MUTEX_NAME, timeout_ms)
    }

    fn named(name: &str, timeout_ms: u32) -> Option<Self> {
        let wide: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
        unsafe {
            let handle = CreateMutexW(std::ptr::null(), 0, wide.as_ptr());
            if handle.is_null() {
                return None;
            }
            let wait = WaitForSingleObject(handle, timeout_ms);
            if wait == 0 || wait == 0x80 {
                Some(Self { handle, held: true })
            } else {
                CloseHandle(handle);
                None
            }
        }
    }
}

impl Drop for LauncherMutexGuard {
    fn drop(&mut self) {
        unsafe {
            if !self.handle.is_null() {
                if self.held {
                    ReleaseMutex(self.handle);
                }
                CloseHandle(self.handle);
            }
        }
    }
}

pub fn port_open(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(500)).is_ok()
}

pub fn http_get(url: &str, timeout_ms: u64) -> (u16, String) {
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_millis(timeout_ms))
        .timeout_read(Duration::from_millis(timeout_ms))
        .timeout_write(Duration::from_millis(timeout_ms))
        .build();
    match agent.get(url).call() {
        Ok(resp) => {
            let status = resp.status();
            let body = resp.into_string().unwrap_or_default();
            (status, body)
        }
        Err(ureq::Error::Status(code, resp)) => {
            let body = resp.into_string().unwrap_or_default();
            (code, body)
        }
        Err(_) => (0, String::new()),
    }
}

pub fn ollama_ready() -> bool {
    let (status, body) = http_get("http://127.0.0.1:11434/", 2500);
    status == 200 && body.contains("Ollama is running")
}

fn model_installed(data: &serde_json::Value, expected: &str) -> bool {
    let Some(models) = data.get("models").and_then(|v| v.as_array()) else {
        return false;
    };
    let expected = expected.strip_suffix(":latest").unwrap_or(expected);
    !expected.is_empty() && models.iter().any(|item| {
        ["name", "model"].iter().any(|key| {
            item.get(*key).and_then(|v| v.as_str()).is_some_and(|name| {
                name.strip_suffix(":latest").unwrap_or(name) == expected
            })
        })
    })
}

fn ollama_has_model(expected: &str) -> bool {
    let (status, body) = http_get("http://127.0.0.1:11434/api/tags", 3000);
    if status != 200 {
        return false;
    }
    let Ok(data) = serde_json::from_str::<serde_json::Value>(&body) else {
        return false;
    };
    model_installed(&data, expected)
}

pub fn speech_ready() -> bool {
    let (status, body) = http_get("http://127.0.0.1:8101/health", 3000);
    if status != 200 {
        return false;
    }
    serde_json::from_str::<serde_json::Value>(&body)
        .ok()
        .and_then(|v| v.get("status").and_then(|s| s.as_str()).map(|s| s == "ok"))
        .unwrap_or(false)
}

fn api_metadata() -> Option<serde_json::Value> {
    let (status, body) = http_get("http://127.0.0.1:8000/api/v1/health", 3000);
    if status != 200 {
        return None;
    }
    // An older API accepts unknown form fields and would silently perform
    // online research even if the user switched it off.
    serde_json::from_str::<serde_json::Value>(&body)
        .ok()
        .filter(|v| v["status"] == "ok" && v["generation_options"] == true && v["job_cancellation"] == true)
}

fn api_ready() -> bool {
    api_metadata().is_some()
}

pub fn current_health(project_root: &Path) -> ServiceHealth {
    let metadata = api_metadata();
    let api = metadata.is_some();
    let info = metadata.unwrap_or_default();
    let local_ollama = info["local_ollama"].as_bool();
    let model_name = info["llm_model"].as_str().filter(|s| !s.is_empty());
    let expected = if local_ollama == Some(true) {
        model_name.unwrap_or(OLLAMA_MODEL)
    } else {
        OLLAMA_MODEL
    };
    let ollama = port_open(11434) && ollama_ready();
    let model = ollama && ollama_has_model(expected);
    let speech = port_open(8101) && speech_ready();
    ServiceHealth {
        ollama_ready: ollama,
        ollama_model_ready: model,
        speech_ready: speech,
        api_ready: api,
        llm_provider: info["llm_provider"].as_str().map(str::to_owned),
        llm_model: model_name.map(str::to_owned),
        llm_model_configured: info["llm_model_configured"].as_bool(),
        local_ollama,
        ffmpeg_ready: info["ffmpeg_ready"].as_bool(),
        ffprobe_ready: info["ffprobe_ready"].as_bool(),
        all_ready: ollama && model && speech && api,
        project_root: project_root.to_string_lossy().to_string(),
    }
}

// Prefer the GUI interpreter for both the venv shim and the interpreter it starts.
// Environments without pythonw still get CREATE_NO_WINDOW and redirected streams.
fn service_python(python: PathBuf) -> PathBuf {
    let pythonw = python.with_file_name("pythonw.exe");
    if pythonw.is_file() {
        pythonw
    } else {
        python
    }
}

fn start_hidden(
    program: &Path,
    args: &[&str],
    cwd: &Path,
    extra_env: Option<&HashMap<String, String>>,
    log_file: &Path,
) -> Result<Child, String> {
    if SERVICE_LEASE.lock().unwrap().is_none() {
        return Err("Windows service cleanup is unavailable. Restart OptiCue and retry.".into());
    }
    spawn_service(SERVICE_JOB, program, args, cwd, extra_env, log_file)
}

// A venv launcher can place its interpreter in a private Windows job. Use its
// base interpreter for the stdlib-only reader so all readers can join the same
// desktop job. The service itself still uses the exact requested environment.
fn log_python(cwd: &Path) -> io::Result<PathBuf> {
    let config = fs::read_to_string(cwd.join(".venv/pyvenv.cfg"))?;
    let home = config.lines().filter_map(|s| s.split_once('='))
        .find(|(k, _)| k.trim() == "home")
        .map(|(_, v)| PathBuf::from(v.trim().trim_matches('"')))
        .filter(|p| p.is_absolute())
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "Missing Python home in pyvenv.cfg"))?;
    Ok(service_python(home.join("python.exe")))
}

fn spawn_service(
    job: &str,
    program: &Path,
    args: &[&str],
    cwd: &Path,
    extra_env: Option<&HashMap<String, String>>,
    log_file: &Path,
) -> Result<Child, String> {
    let sink = cwd.join("app").join("process_logs.py");
    if !sink.is_file() {
        return Err("Missing app/process_logs.py in the subtitle project.".into());
    }
    let python = log_python(cwd).map_err(|e| format!("Could not find the base Python interpreter: {e}"))?;
    // The reader attaches itself before launching the actual service. Starting
    // a worker first and assigning its PID later can miss fast-spawning children.
    let mut cmd = Command::new(python);
    cmd.args(["-I", "-S", "-u"])
        .arg(sink)
        .arg(log_file)
        .arg(job)
        .arg(program)
        .args(args)
        .current_dir(cwd)
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(START_FLAGS);

    if let Some(envs) = extra_env {
        for (k, v) in envs {
            cmd.env(k, v);
        }
    }

    cmd.spawn()
        .map_err(|e| format!("Failed to start {}: {}", program.display(), e))
}

fn wait_until<F>(
    check: F,
    mut child: Option<&mut Child>,
    timeout_secs: u64,
    project_root: &Path,
    label: &str,
) -> bool
where
    F: Fn() -> bool,
{
    let deadline = Instant::now() + Duration::from_secs(timeout_secs);
    while Instant::now() < deadline {
        if check() {
            return true;
        }
        if let Some(proc_ref) = child.as_deref_mut() {
            if let Ok(Some(status)) = proc_ref.try_wait() {
                if !check() {
                    append_log(
                        project_root,
                        &format!("{} process exited with {}", label, status),
                    );
                    return false;
                }
            }
        }
        std::thread::sleep(Duration::from_millis(500));
    }
    check()
}

fn start_ollama<F>(paths: &LauncherPaths, notify: &F) -> Result<Option<u32>, String>
where
    F: Fn(&str, &str),
{
    let project_root = &paths.root;
    notify("ollama", "Checking Ollama background server...");
    if port_open(11434) {
        if !wait_until(ollama_ready, None, 20, project_root, "Ollama") {
            return Err("Ollama is listening on port 11434 but did not respond. Did not start another copy.".to_string());
        }
        append_log(project_root, "Ollama already running on 11434; reusing it.");
        Ok(None)
    } else {
        let ollama_exe = paths.ollama_exe().ok_or_else(|| {
            "Install Ollama or set OPTICUE_OLLAMA_EXE to the path of ollama.exe.".to_owned()
        })?;
        notify("ollama", "Starting Ollama background server...");
        append_log(project_root, "Starting Ollama background server.");
        let mut child = start_hidden(
            &ollama_exe,
            &["serve"],
            project_root,
            None,
            &project_root.join("logs/ollama.log"),
        )?;
        if !wait_until(ollama_ready, Some(&mut child), 60, project_root, "Ollama") {
            return Err("Ollama background server did not start on port 11434.\nSee logs/launcher.log and logs/ollama.log.".to_string());
        }
        append_log(project_root, "Ollama background server is ready.");
        // Keep-alive requests are permitted only while our server supervisor lives.
        Ok(Some(child.id()))
    }
}

fn start_speech<F>(paths: &LauncherPaths, notify: &F) -> Result<(), String>
where
    F: Fn(&str, &str),
{
    let project_root = &paths.root;
    notify("speech", "Checking Cohere speech server...");
    if port_open(8101) {
        if !wait_until(
            speech_ready,
            None,
            30,
            project_root,
            "Cohere speech server",
        ) {
            return Err("Port 8101 is in use, but the Cohere speech server did not respond.\nDid not start another copy.".to_string());
        }
        append_log(
            project_root,
            "Cohere speech server already running on 8101; reusing it.",
        );
    } else {
        let cohere_py = paths.cohere_python().ok_or_else(|| {
            "Create .venv-cohere using requirements-speech.txt or set OPTICUE_COHERE_PYTHON to its Python executable.".to_owned()
        })?;
        notify("speech", "Starting Cohere speech server...");
        append_log(project_root, "Starting Cohere speech server.");
        let mut child = start_hidden(
            &cohere_py,
            &["-m", "speech_server.cohere_server"],
            project_root,
            None,
            &project_root.join("logs/speech.log"),
        )?;
        if !wait_until(
            speech_ready,
            Some(&mut child),
            120,
            project_root,
            "Cohere speech server",
        ) {
            return Err("Cohere speech server did not start on port 8101.\nSee logs/launcher.log and logs/speech.log.".to_string());
        }
        append_log(project_root, "Cohere speech server is ready.");
    }
    Ok(())
}

pub fn ensure_all_services<F>(project_root: &Path, notify: F) -> Result<ServiceHealth, String>
where
    F: Fn(&str, &str),
{
    append_log(project_root, "Desktop app checking required services.");
    let Some(_guard) = LauncherMutexGuard::acquire(180_000) else {
        return Err("Another launcher is still starting the services. Please wait, then try again.".into());
    };
    if !project_root.join("app/main.py").is_file() {
        return Err("Place OptiCue.exe in the folder containing app/main.py or set SUBTITLE_PROJECT_ROOT to that folder.".into());
    }
    let paths = LauncherPaths::new(project_root, |k| std::env::var_os(k));
    let api_py = service_python(project_root.join(r".venv\Scripts\python.exe"));
    if !port_open(8000) && !api_py.is_file() {
        return Err("Create the project's .venv and install requirements.txt before starting OptiCue. See README.md for Windows setup.".into());
    }
    // Speech-only jobs can run even on a machine without an installed LLM.
    let owned_server = match start_ollama(&paths, &notify) {
        Ok(pid) => pid,
        Err(error) => {
            append_log(project_root, &format!("Ollama unavailable. Continuing with speech services. {error}"));
            None
        }
    };

    // Embedded text tracks are usable even on machines without a speech backend.
    if let Err(error) = start_speech(&paths, &notify) {
        append_log(project_root, &format!("Speech unavailable. Continuing with embedded subtitles. {error}"));
    }

    // 3. Subtitle API on 8000 (with SPEECH_URL=http://127.0.0.1:8101 for this process only)
    notify("api", "Checking Subtitle API...");
    if port_open(8000) {
        if !wait_until(api_ready, None, 30, project_root, "Subtitle API") {
            return Err("The service on port 8000 is unavailable or outdated. Close any previous subtitle service and retry.".to_string());
        }
        append_log(
            project_root,
            "Subtitle API already running on 8000; reusing it.",
        );
    } else {
        let mut envs: HashMap<String, String> = HashMap::new();
        envs.insert("SPEECH_URL".to_string(), SPEECH_URL.to_string());
        envs.insert(
            "SUBTITLE_OWNED_OLLAMA_PID".into(),
            owned_server.map(|pid| pid.to_string()).unwrap_or_default(),
        );
        if let Some(folder) = paths.ffmpeg_bin()? {
            let inherited = std::env::var_os("PATH").unwrap_or_default();
            let path = std::env::join_paths(std::iter::once(folder).chain(std::env::split_paths(&inherited)))
                .map_err(|_| "Check the folders in PATH and OPTICUE_FFMPEG_BIN.".to_owned())?;
            envs.insert("PATH".into(), path.to_string_lossy().into_owned());
        }
        notify("api", "Starting Subtitle API service...");
        append_log(project_root, "Starting subtitle API with the local speech service.");
        let mut child = start_hidden(
            &api_py,
            &[
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ],
            project_root,
            Some(&envs),
            &project_root.join("logs/api.log"),
        )?;
        if !wait_until(api_ready, Some(&mut child), 60, project_root, "Subtitle API") {
            return Err("Subtitle service did not start on port 8000.\nSee logs/launcher.log and logs/api.log.".to_string());
        }
        append_log(project_root, "Subtitle API is ready.");
    }

    notify("ready", "Checking available services…");
    Ok(current_health(project_root))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_the_configured_model_and_only_implies_latest() {
        let tags = serde_json::json!({"models": [
            {"name": "alpha:latest"}, {"model": "beta:12b"}, {"name": "gamma"}
        ]});
        for name in ["alpha", "alpha:latest", "beta:12b", "gamma:latest"] {
            assert!(model_installed(&tags, name));
        }
        for name in ["", "beta", "beta:latest", "alpha:12b"] {
            assert!(!model_installed(&tags, name));
        }
    }

    #[test]
    fn launcher_discovery_uses_project_paths_and_respects_explicit_overrides() {
        let root = std::env::temp_dir().join(format!("OptiCue 測試 {}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let scripts = root.join(".venv-cohere/Scripts");
        let tools = root.join("test tools");
        fs::create_dir_all(&scripts).unwrap();
        fs::create_dir(&tools).unwrap();
        for exe in ["python.exe", "pythonw.exe"] {
            fs::write(scripts.join(exe), b"").unwrap();
        }
        for exe in ["ollama.exe", "ffmpeg.exe", "ffprobe.exe"] {
            fs::write(tools.join(exe), b"").unwrap();
        }
        let paths = LauncherPaths::new(&root, |key| (key == "PATH").then(|| tools.clone().into()));
        assert_eq!(paths.cohere_python(), Some(scripts.join("pythonw.exe")));
        assert_eq!(paths.ollama_exe(), Some(tools.join("ollama.exe")));
        let private = root.join("ollama");
        fs::create_dir(&private).unwrap();
        let private_exe = private.join("ollama.exe");
        fs::write(&private_exe, b"").unwrap();
        assert_eq!(paths.ollama_exe(), Some(private_exe.clone()));
        fs::remove_file(private_exe).unwrap();
        fs::remove_dir(private).unwrap();
        assert_eq!(paths.ffmpeg_bin().unwrap(), Some(tools.clone()));

        let paths = LauncherPaths::new(&root, |key| match key {
            "OPTICUE_OLLAMA_EXE" => Some("missing.exe".into()),
            "OPTICUE_COHERE_PYTHON" => Some(".venv-cohere/Scripts/python.exe".into()),
            "OPTICUE_FFMPEG_BIN" => Some("test tools".into()),
            "PATH" => Some(tools.clone().into()),
            _ => None,
        });
        assert_eq!(paths.cohere_python(), Some(scripts.join("python.exe")));
        assert_eq!(paths.ollama_exe(), None);
        assert_eq!(paths.ffmpeg_bin().unwrap(), Some(tools.clone()));
        fs::remove_file(tools.join("ffprobe.exe")).unwrap();
        assert!(paths.ffmpeg_bin().is_err());
        for path in ["python.exe", "pythonw.exe"] {
            fs::remove_file(scripts.join(path)).unwrap();
        }
        for path in ["ollama.exe", "ffmpeg.exe"] {
            fs::remove_file(tools.join(path)).unwrap();
        }
        for dir in [tools, scripts, root.join(".venv-cohere"), root] {
            fs::remove_dir(dir).unwrap();
        }
    }

    #[test]
    fn launcher_rotates_before_overflow_and_recovers_interrupted_rename() {
        let root = std::env::temp_dir().join(format!("itp4258-native-log-{}", std::process::id()));
        let logs = root.join("logs");
        append_log(&root, "測試 · opened");
        let current = logs.join("launcher.log");
        assert!(!root.join("launcher.log").exists());
        for n in 1..=4 {
            OpenOptions::new().write(true).open(&current).unwrap().set_len(MAX_LOG_BYTES).unwrap();
            append_log(&root, &format!("run {n}"));
        }
        assert!(!logs.join("launcher.log.4").exists());
        assert!(fs::read_to_string(logs.join("launcher.log.3")).unwrap().contains("run 1"));
        assert!(fs::read_to_string(&current).unwrap().ends_with("run 4\n"));
        fs::rename(&current, logs.join("launcher.log.rotating")).unwrap();
        append_log(&root, "完成");
        assert!(fs::read_to_string(logs.join("launcher.log.1")).unwrap().ends_with("run 4\n"));
        assert!(fs::read_to_string(&current).unwrap().ends_with("完成\n"));
        for name in ["launcher.log", "launcher.log.1", "launcher.log.2", "launcher.log.3"] {
            fs::remove_file(logs.join(name)).unwrap();
        }
        fs::remove_dir(logs).unwrap();
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn last_desktop_lease_stops_only_managed_children() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let python = root.join(".venv/Scripts/python.exe");
        if !python.is_file() {
            return;
        }
        let name = format!(r"Local\OptiCue.Test.Services.{}", std::process::id());
        let first = open_service_job(&name).unwrap();
        let second = open_service_job(&name).unwrap();
        let folder = std::env::temp_dir().join(format!("opticue-job-{}", std::process::id()));
        let log = folder.join("probe.log");
        let mut managed = spawn_service(
            &name,
            &service_python(python),
            &["-S", "-c", "import time; print('ready', flush=True); time.sleep(20)"],
            &root,
            None,
            &log,
        ).unwrap();
        let until = Instant::now() + Duration::from_secs(8);
        while !fs::read_to_string(&log).unwrap_or_default().contains("ready") {
            assert!(managed.try_wait().unwrap().is_none(), "{:?}", fs::read_to_string(&log));
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(25));
        }
        drop(first);
        std::thread::sleep(Duration::from_millis(150));
        assert!(managed.try_wait().unwrap().is_none());
        drop(second);
        let until = Instant::now() + Duration::from_secs(5);
        while managed.try_wait().unwrap().is_none() {
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(25));
        }
        fs::remove_file(log).unwrap();
        fs::remove_dir(folder).unwrap();
    }

    #[test]
    fn hidden_service_keeps_logs_without_a_visible_console() {
        // Run a short probe through the same venv shim and redirection as the API.
        // Neither a server nor a GPU model is started.
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let python = root.join(".venv/Scripts/python.exe");
        if !python.is_file() {
            return;
        }
        let temp = std::env::temp_dir();
        let folder = temp.join(format!("subtitle probe-{}", std::process::id()));
        let log = folder.join("api.log");
        let probe = r#"import ctypes, sys
hwnd = ctypes.windll.kernel32.GetConsoleWindow()
assert not ctypes.windll.user32.IsWindowVisible(hwnd)
print('stdout works · 測試')
print('Authorization: Bearer never-store-this')
print('stderr works', file=sys.stderr)"#;
        let name = format!(r"Local\OptiCue.Test.Log.{}", std::process::id());
        let _lease = open_service_job(&name).unwrap();
        let mut child = spawn_service(
            &name,
            &service_python(python),
            // Like the actual service, accept PYTHONIOENCODING and PYTHONUNBUFFERED.
            &["-S", "-c", probe],
            &root,
            None,
            &log,
        )
        .unwrap();
        let status = child.wait().unwrap();
        let until = Instant::now() + Duration::from_secs(5);
        let output = loop {
            let text = fs::read_to_string(&log).unwrap_or_default();
            if (text.contains("stderr works") && text.contains("stdout works")) || Instant::now() > until {
                break text;
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        assert!(output.contains("stdout works · 測試") && output.contains("stderr works"), "{output}");
        assert!(!output.contains("never-store-this"));
        std::fs::remove_file(log).unwrap();
        fs::remove_dir(folder).unwrap();
        assert!(status.success(), "{output}");
    }
}

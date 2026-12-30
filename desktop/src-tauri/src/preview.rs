//! Each editor can stream only its own selected media, at preview://localhost/<job id>.
//! Never treat the URL as a filesystem path or read a full video into memory.
use super::MediaFileInfo;
use crate::subtitle_import::Subtitle;
use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::Mutex;
use tauri::http::{header, Method, Request, Response, StatusCode};

pub const PREFIX: &str = "editor-";
const MAX_CHUNK: u64 = 2 * 1024 * 1024;

struct Editor {
    media: MediaFileInfo,
    subtitle: Option<Subtitle>,
}

#[derive(Default)]
pub struct Editors(Mutex<HashMap<String, Editor>>);

impl Editors {
    pub fn reserve(&self, label: &str, media: MediaFileInfo, subtitle: Option<Subtitle>) -> Result<(), String> {
        let mut editors = self.0.lock().map_err(|e| e.to_string())?;
        if editors.contains_key(label) {
            return Err("The editor for this job is already opening.".into());
        }
        editors.insert(label.to_owned(), Editor { media, subtitle });
        Ok(())
    }

    pub fn release(&self, label: &str) {
        if let Ok(mut editors) = self.0.lock() {
            editors.remove(label);
        }
    }

    pub fn media(&self, label: &str) -> Option<MediaFileInfo> {
        Some(self.0.lock().ok()?.get(label)?.media.clone())
    }

    pub fn subtitle(&self, label: &str) -> Option<Subtitle> {
        self.0.lock().ok()?.get(label)?.subtitle.clone()
    }

    pub fn for_request(&self, label: &str, path: &str) -> Option<MediaFileInfo> {
        if label.strip_prefix(PREFIX)? != path.strip_prefix('/')? {
            return None;
        }
        self.media(label)
    }

    // Only the editor's own job may request its extracted, selected soundtrack.
    // Construct the fixed filename from the registered window, never a URL segment.
    pub fn stream(&self, label: &str, path: &str, project: &Path) -> Option<MediaFileInfo> {
        let Some(video_path) = path.strip_suffix("/audio") else {
            return self.for_request(label, path);
        };
        let media = self.for_request(label, video_path)?;
        let id = label.strip_prefix(PREFIX)?;
        if !id.starts_with("job_") || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
            return None;
        }
        // A service with external storage may not have matching local artifacts.
        // In that case decline the request, without following links or guessing.
        let dir = project.canonicalize().ok()?.join("data").join("jobs").join(id);
        let source = dir.join("source_path.txt");
        let wav = dir.join("audio.wav");
        if source.canonicalize().ok()? != source || wav.canonicalize().ok()? != wav
            || source.metadata().ok()?.len() > 131_072
        {
            return None;
        }
        let recorded = std::fs::read_to_string(source).ok()?;
        if Path::new(&media.path).canonicalize().ok()? != Path::new(recorded.trim()).canonicalize().ok()? {
            return None;
        }
        let mut header = [0; 12];
        File::open(&wav).ok()?.read_exact(&mut header).ok()?;
        if &header[..4] != b"RIFF" || &header[8..] != b"WAVE" {
            return None;
        }
        crate::validate_media_path(wav.to_str()?).ok()
    }
}

fn content_type(extension: &str) -> &'static str {
    match extension {
        ".mp4" | ".m4v" => "video/mp4",
        ".webm" => "video/webm",
        ".mkv" => "video/x-matroska",
        ".mov" => "video/quicktime",
        ".avi" => "video/x-msvideo",
        ".wmv" => "video/x-ms-wmv",
        ".flv" => "video/x-flv",
        ".mpg" | ".mpeg" => "video/mpeg",
        ".ts" => "video/mp2t",
        ".mp3" => "audio/mpeg",
        ".wav" => "audio/wav",
        ".m4a" => "audio/mp4",
        ".aac" => "audio/aac",
        ".flac" => "audio/flac",
        ".ogg" | ".opus" => "audio/ogg",
        _ => "application/octet-stream",
    }
}

// WebView2 requests a single range, usually bytes=N-. Return an inclusive interval.
fn interval(range: Option<&str>, size: u64) -> Option<(u64, u64)> {
    let last = size.checked_sub(1)?;
    let Some(range) = range else {
        return Some((0, last.min(MAX_CHUNK - 1)));
    };
    let (start, end) = range.strip_prefix("bytes=")?.split_once('-')?;
    if start.is_empty() {
        let suffix = end.parse::<u64>().ok()?;
        return (suffix > 0).then_some((size.saturating_sub(suffix.min(MAX_CHUNK)), last));
    }
    let start = start.parse::<u64>().ok()?;
    let end = if end.is_empty() { last } else { end.parse::<u64>().ok()?.min(last) };
    (start <= end).then_some((start, end.min(start.saturating_add(MAX_CHUNK - 1))))
}

pub fn response(media: Option<MediaFileInfo>, request: Request<Vec<u8>>) -> Response<Vec<u8>> {
    let Some(media) = media else {
        return empty(StatusCode::NOT_FOUND);
    };
    if request.method() != Method::HEAD && request.method() != Method::GET {
        return empty(StatusCode::METHOD_NOT_ALLOWED);
    }
    let Ok(mut file) = File::open(&media.path) else {
        return empty(StatusCode::NOT_FOUND);
    };
    let size = media.size_bytes;
    let mut builder = Response::builder()
        .header(header::CONTENT_TYPE, content_type(&media.extension))
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CACHE_CONTROL, "no-store");
    if request.method() == Method::HEAD {
        return builder.header(header::CONTENT_LENGTH, size).body(Vec::new()).unwrap();
    }

    let range = request.headers().get(header::RANGE).map(|h| h.to_str().unwrap_or(""));
    let Some((start, end)) = interval(range, size) else {
        return builder.status(StatusCode::RANGE_NOT_SATISFIABLE)
            .header(header::CONTENT_RANGE, format!("bytes */{size}"))
            .body(Vec::new()).unwrap();
    };
    let len = end + 1 - start;
    let mut body = vec![0u8; len as usize];
    if file.seek(SeekFrom::Start(start)).and_then(|_| file.read_exact(&mut body)).is_err() {
        return empty(StatusCode::INTERNAL_SERVER_ERROR);
    }
    if range.is_some() || len != size {
        builder = builder.status(StatusCode::PARTIAL_CONTENT)
            .header(header::CONTENT_RANGE, format!("bytes {start}-{end}/{size}"));
    }
    builder.header(header::CONTENT_LENGTH, len).body(body).unwrap()
}

fn empty(status: StatusCode) -> Response<Vec<u8>> {
    Response::builder().status(status).body(Vec::new()).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn handles_open_ended_suffix_and_out_of_bounds_ranges() {
        assert_eq!(interval(None, 9_000_000_000), Some((0, MAX_CHUNK - 1)));
        assert_eq!(interval(Some("bytes=123-"), 9_000_000_000), Some((123, 122 + MAX_CHUNK)));
        assert_eq!(interval(Some("bytes=5-999"), 10), Some((5, 9)));
        assert_eq!(interval(Some("bytes=-3"), 10), Some((7, 9)));
        for range in ["bytes=-0", "bytes=99-", "bytes=7-6", "bytes=0-1,4-5", "bad"] {
            assert_eq!(interval(Some(range), 10), None);
        }
    }

    #[test]
    fn extracted_audio_requires_the_registered_job_and_original_video() {
        let root = std::env::temp_dir().join(format!("subtitle-audio-{}-{}",
            std::process::id(), std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        let job = root.join("data/jobs/job_92");
        fs::create_dir_all(&job).unwrap();
        let movie = root.join("audio-preview.mp4");
        fs::write(&movie, b"video").unwrap();
        let info = crate::validate_media_path(&movie.to_string_lossy()).unwrap();
        let editors = Editors::default();
        let label = "editor-job_92";
        editors.reserve(label, info, None).unwrap();
        let sound = "/job_92/audio";
        let source = job.join("source_path.txt");
        let wav = job.join("audio.wav");
        assert!(editors.stream(label, sound, &root).is_none());
        fs::write(&wav, b"RIFF....WAVEpayload").unwrap();
        fs::write(&source, wav.to_str().unwrap()).unwrap();
        assert!(editors.stream(label, sound, &root).is_none());
        fs::write(&source, movie.to_str().unwrap()).unwrap();
        for forbidden in ["/job_93/audio", "/job_92/../audio", "/job_92/audio.wav"] {
            assert!(editors.stream(label, forbidden, &root).is_none());
        }
        assert!(editors.stream("main", sound, &root).is_none());
        let request = Request::get(sound).header(header::RANGE, "bytes=12-").body(vec![]).unwrap();
        let result = response(editors.stream(label, sound, &root), request);
        assert_eq!(result.status(), 206);
        assert_eq!(result.headers()[header::CONTENT_TYPE], "audio/wav");
        assert_eq!(result.body(), b"payload");
        editors.release(label);
        assert!(editors.stream(label, sound, &root).is_none());
        fs::remove_file(source).unwrap();
        fs::remove_file(wav).unwrap();
        fs::remove_file(movie).unwrap();
        fs::remove_dir(job).unwrap();
        fs::remove_dir(root.join("data/jobs")).unwrap();
        fs::remove_dir(root.join("data")).unwrap();
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn serves_only_registered_editor_file_and_requested_bytes() {
        let path = std::env::temp_dir().join(format!("影片 [preview] {}.mp4", std::process::id()));
        fs::write(&path, b"0123456789").unwrap();
        let info = crate::validate_media_path(&path.to_string_lossy()).unwrap();
        let editors = Editors::default();
        let label = "editor-job_123";
        editors.reserve(label, info.clone(), None).unwrap();
        assert!(editors.reserve(label, info, None).is_err());
        assert!(editors.subtitle(label).is_none());
        assert!(editors.for_request("main", "/job_123").is_none());
        assert!(editors.for_request(label, "/job_other").is_none());
        assert!(editors.for_request(label, "/job_123/../elsewhere.mp4").is_none());
        let serve = |req| response(editors.for_request(label, "/job_123"), req);
        let head = serve(Request::head("/job_123").body(vec![]).unwrap());
        assert_eq!(head.status(), 200);
        assert_eq!(head.headers()[header::CONTENT_TYPE], "video/mp4");
        assert_eq!(head.headers()[header::CONTENT_LENGTH], "10");
        assert!(head.body().is_empty());

        let request = |range: &str| Request::get("/job_123").header(header::RANGE, range).body(vec![]).unwrap();
        let partial = serve(request("bytes=2-5"));
        assert_eq!(partial.status(), 206);
        assert_eq!(partial.headers()[header::CONTENT_RANGE], "bytes 2-5/10");
        assert_eq!(partial.body(), b"2345");
        assert_eq!(serve(request("bytes=10-")).status(), 416);
        editors.release(label);
        assert_eq!(serve(request("bytes=0-")).status(), 404);
        fs::remove_file(path).unwrap();
    }
}

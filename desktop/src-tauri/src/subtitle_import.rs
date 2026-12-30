//! Snapshot a selected subtitle once. Its editor can read that snapshot only.
use crate::{clean_windows_path, validate_subtitle_path, MediaFileInfo};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::Read;
use std::time::UNIX_EPOCH;

const MAX_BYTES: u64 = 16 * 1024 * 1024;

#[derive(Clone, Serialize)]
pub struct Subtitle {
    name: String,
    format: String,
    text: String,
}

fn decode(bytes: &[u8]) -> Result<String, String> {
    let invalid = "Save the subtitle as UTF-8 or UTF-16 with a byte order mark, then try again.";
    let text = if bytes.starts_with(&[0xff, 0xfe]) || bytes.starts_with(&[0xfe, 0xff]) {
        if bytes.len() % 2 != 0 {
            return Err(invalid.into());
        }
        let words: Vec<_> = bytes[2..].chunks_exact(2).map(|b| {
            if bytes[0] == 0xff { u16::from_le_bytes([b[0], b[1]]) }
            else { u16::from_be_bytes([b[0], b[1]]) }
        }).collect();
        String::from_utf16(&words).map_err(|_| invalid)?
    } else {
        std::str::from_utf8(bytes).map_err(|_| invalid)?.trim_start_matches('\u{feff}').to_owned()
    };
    if text.contains('\0') {
        return Err(invalid.into());
    }
    if text.trim().is_empty() {
        return Err("The subtitle file is empty.".into());
    }
    Ok(text)
}

pub fn load(media: &MediaFileInfo, path: &str) -> Result<(String, Subtitle), String> {
    let subtitle = clean_windows_path(path);
    validate_subtitle_path(&subtitle)?;
    let file = File::open(&subtitle).map_err(|_| "Couldn't open that subtitle file.")?;
    let meta = file.metadata().map_err(|_| "Couldn't inspect that subtitle file.")?;
    if !meta.is_file() || meta.len() > MAX_BYTES {
        return Err("Choose a subtitle file up to 16 MB.".into());
    }
    let mut bytes = Vec::new();
    file.take(MAX_BYTES + 1).read_to_end(&mut bytes).map_err(|_| "Couldn't read that subtitle file.")?;
    if bytes.len() as u64 > MAX_BYTES {
        return Err("Choose a subtitle file up to 16 MB.".into());
    }
    // Keep edits for an unchanged pair, without reusing them on a new export
    // with the same name. Never read or hash the entire video.
    let modified = std::fs::metadata(&media.path).and_then(|m| m.modified()).ok()
        .and_then(|time| time.duration_since(UNIX_EPOCH).ok()).unwrap_or_default();
    let mut fingerprint = Sha256::new();
    fingerprint.update(media.path.as_bytes());
    fingerprint.update([0]);
    fingerprint.update(media.size_bytes.to_le_bytes());
    fingerprint.update(modified.as_nanos().to_le_bytes());
    fingerprint.update(subtitle.to_string_lossy().as_bytes());
    fingerprint.update([0]);
    fingerprint.update(&bytes);
    let hex: String = fingerprint.finalize().iter().map(|b| format!("{b:02x}")).collect();
    let id = format!("import_{hex}");
    let data = Subtitle {
        name: subtitle.file_name().unwrap_or_default().to_string_lossy().into_owned(),
        format: subtitle.extension().unwrap_or_default().to_string_lossy().to_ascii_lowercase(),
        text: decode(&bytes)?,
    };
    Ok((id, data))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_unicode_subtitle_files_without_replacing_invalid_characters() {
        for bytes in [vec![0xef, 0xbb, 0xbf, 0xe4, 0xb8, 0xad], vec![0xff, 0xfe, 0x2d, 0x4e],
                      vec![0xfe, 0xff, 0x4e, 0x2d]] {
            assert_eq!(decode(&bytes).unwrap(), "中");
        }
        for bytes in [vec![], vec![0xff], vec![0xff, 0xfe, 0xff], vec![0, 65]] {
            assert!(decode(&bytes).is_err());
        }
    }

    #[test]
    fn reopened_drafts_follow_the_selected_media_and_subtitle_contents() {
        let folder = std::env::temp_dir().join(format!("opticue-pair-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let video = folder.join("clip.mp4");
        let file = folder.join("字幕.SRT");
        std::fs::write(&video, b"video").unwrap();
        std::fs::write(&file, "first").unwrap();
        let media = crate::validate_media_path(video.to_str().unwrap()).unwrap();
        let path = file.to_str().unwrap();
        let (id, subtitle) = load(&media, path).unwrap();
        assert!(id.starts_with("import_"));
        assert_eq!(subtitle.format, "srt");
        assert_eq!(load(&media, path).unwrap().0, id);
        let mut other = media.clone();
        other.path.push_str(".mp4");
        assert_ne!(load(&other, path).unwrap().0, id);
        std::fs::write(&file, "other").unwrap();
        assert_ne!(load(&media, path).unwrap().0, id);
        assert_eq!(subtitle.text, "first");
        assert!(load(&media, video.to_str().unwrap()).is_err());
        std::fs::remove_file(file).unwrap();
        std::fs::remove_file(video).unwrap();
        std::fs::remove_dir(folder).unwrap();
    }
}

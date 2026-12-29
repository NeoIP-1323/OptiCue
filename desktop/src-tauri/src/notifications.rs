//! Temporary Windows notification-area entry. No persistent tray utility,
//! shell scripts, media paths or subtitle text are needed.
use std::sync::atomic::{AtomicU64, Ordering};
use windows_sys::Win32::{
    Foundation::HWND,
    UI::Shell::*,
    UI::WindowsAndMessaging::{LoadIconW, SendMessageW, ICON_SMALL, IDI_APPLICATION, WM_GETICON},
};

static GENERATION: AtomicU64 = AtomicU64::new(0);

fn data(hwnd: HWND) -> NOTIFYICONDATAW {
    // Windows requires all unused struct fields to be zeroed.
    let mut entry: NOTIFYICONDATAW = unsafe { std::mem::zeroed() };
    entry.cbSize = std::mem::size_of::<NOTIFYICONDATAW>() as u32;
    entry.hWnd = hwnd;
    entry.uID = 1;
    entry
}

fn label(dest: &mut [u16], message: &str) {
    let max = dest.len().saturating_sub(1);
    for (cell, value) in dest[..max].iter_mut().zip(message.encode_utf16()) {
        *cell = value;
    }
}

fn message(event: &str, sound: bool) -> Result<(&'static str, u32), String> {
    let (text, flag) = match event {
        "done" => ("Your subtitles are ready to preview and export.", NIIF_INFO),
        "review" => ("Subtitles are ready. Some lines need your review.", NIIF_WARNING),
        "failed" => ("Generation failed. Open OptiCue for details.", NIIF_ERROR),
        _ => return Err("Unknown notification type.".into()),
    };
    Ok((text, flag | NIIF_RESPECT_QUIET_TIME | if sound { 0 } else { NIIF_NOSOUND }))
}

pub fn send(window: &tauri::WebviewWindow, event: &str, sound: bool) -> Result<(), String> {
    let (text, flags) = message(event, sound)?;
    let hwnd = window.hwnd().map_err(|e| e.to_string())?.0;
    let mut entry = data(hwnd);
    entry.uFlags = NIF_INFO | NIF_ICON | NIF_TIP;
    entry.dwInfoFlags = flags;
    label(&mut entry.szInfoTitle, crate::services::APP_TITLE);
    label(&mut entry.szTip, crate::services::APP_TITLE);
    label(&mut entry.szInfo, text);
    // Both icons are shared handles. Shell_NotifyIcon copies the strings.
    unsafe {
        entry.hIcon = SendMessageW(hwnd, WM_GETICON, ICON_SMALL as usize, 0) as _;
        if entry.hIcon.is_null() {
            entry.hIcon = LoadIconW(std::ptr::null_mut(), IDI_APPLICATION);
        }
        if Shell_NotifyIconW(NIM_MODIFY, &entry) == 0 && Shell_NotifyIconW(NIM_ADD, &entry) == 0 {
            return Err("Windows could not show a notification.".into());
        }
    }
    let token = GENERATION.fetch_add(1, Ordering::SeqCst) + 1;
    let window = window.clone();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_secs(25));
        if GENERATION.load(Ordering::SeqCst) == token {
            if let Ok(hwnd) = window.hwnd() {
                unsafe { Shell_NotifyIconW(NIM_DELETE, &data(hwnd.0)) };
            }
        }
    });
    Ok(())
}

pub fn remove(window: &tauri::Window) {
    if GENERATION.fetch_add(1, Ordering::SeqCst) > 0 {
        if let Ok(hwnd) = window.hwnd() {
            unsafe { Shell_NotifyIconW(NIM_DELETE, &data(hwnd.0)) };
        }
    }
}

#[test]
fn only_predefined_notifications_can_play_a_sound() {
    assert_ne!(message("failed", false).unwrap().1 & NIIF_NOSOUND, 0);
    assert_eq!(message("done", true).unwrap().1 & NIIF_NOSOUND, 0);
    assert!(message("review", true).unwrap().0.contains("review"));
    assert!(message("filename", false).is_err());
}

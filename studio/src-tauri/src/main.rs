//! open-skydive v2 Tauri shell — shares native Rust OS-agent modules directly
//! with zero PyO3 dependency, enforces WDA_EXCLUDEFROMCAPTURE BEFORE showing the
//! window, and stores credentials exclusively in Windows Credential Manager.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::sync::Mutex;

use serde::Serialize;
use tauri::{Manager, State};

// Reuse the exact Phase 1 native Rust modules (single source of truth).
mod capture {
    /// Minimal luma-diff stub so input.rs compiles cleanly without linking TurboJPEG into the UI shell.
    pub fn luma_diff_rgba(a: &[u8], b: &[u8]) -> f32 {
        if a.len() != b.len() || a.is_empty() {
            return 1.0;
        }
        let mut diff_sum: f64 = 0.0;
        let pixels = a.len() / 4;
        for i in 0..pixels {
            let o = i * 4;
            let la = 0.299 * a[o] as f64 + 0.587 * a[o + 1] as f64 + 0.114 * a[o + 2] as f64;
            let lb = 0.299 * b[o] as f64 + 0.587 * b[o + 1] as f64 + 0.114 * b[o + 2] as f64;
            diff_sum += (la - lb).abs() / 255.0;
        }
        (diff_sum / pixels.max(1) as f64) as f32
    }
}

#[path = "../../../open_skydive_core/src/killswitch.rs"]
mod killswitch;
#[path = "../../../open_skydive_core/src/input.rs"]
mod input;
#[path = "../../../open_skydive_core/src/events.rs"]
mod events;
#[path = "../../../open_skydive_core/src/windows_mgr.rs"]
mod windows_mgr;
#[path = "../../../open_skydive_core/src/uia_diff.rs"]
mod uia_diff;
#[path = "../../../open_skydive_core/src/motion_vm.rs"]
mod motion_vm;

const KEYRING_SERVICE: &str = "open-skydive";
const WDA_EXCLUDEFROMCAPTURE: u32 = 0x0000_0011;

struct AppState {
    kill_switch: Mutex<Option<killswitch::KillSwitch>>,
    _event_watcher: Mutex<Option<events::OsEventWatcher>>,
    uia_diff: Mutex<uia_diff::UiaDiffEngine>,
    capture_excluded: Mutex<bool>,
    dpi_v2: Mutex<bool>,
}

#[derive(Serialize)]
struct SystemStatusDto {
    dpi_v2: bool,
    capture_excluded: bool,
    aborted: bool,
    yielded: bool,
    screen_w: i32,
    screen_h: i32,
    is_tauri: bool,
}

#[derive(Serialize)]
struct WindowInfoDto {
    hwnd: isize,
    title: String,
    class_name: String,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    pid: u32,
    is_minimized: bool,
    is_maximized: bool,
    is_foreground: bool,
}

#[derive(Serialize)]
struct OsEventDto {
    seq: u64,
    kind: String,
    hwnd: isize,
    title: String,
    class_name: String,
    timestamp_ms: u64,
}

#[derive(Serialize)]
struct UiaDiffDto {
    window_title: String,
    window_changed: bool,
    added_count: usize,
    removed_count: usize,
    changed_count: usize,
    unchanged_count: usize,
    compact_text: String,
    elapsed_ms: f64,
}

#[derive(Serialize)]
struct MotionResultDto {
    executed: bool,
    dry_run: bool,
    ops_run: usize,
    ops_total: usize,
    elapsed_ms: f64,
    status: String,
}

#[tauri::command]
fn get_system_status(state: State<'_, AppState>) -> SystemStatusDto {
    let (w, h) = input::screen_size();
    let aborted = state
        .kill_switch
        .lock()
        .ok()
        .and_then(|g| g.as_ref().map(|ks| ks.is_aborted()))
        .unwrap_or_else(killswitch::global_is_aborted);
    let capture_excluded = state.capture_excluded.lock().map(|g| *g).unwrap_or(false);
    let dpi_v2 = state.dpi_v2.lock().map(|g| *g).unwrap_or(false);
    SystemStatusDto {
        dpi_v2,
        capture_excluded,
        aborted,
        yielded: killswitch::global_is_yielded(),
        screen_w: w,
        screen_h: h,
        is_tauri: true,
    }
}

#[tauri::command]
fn list_windows() -> Vec<WindowInfoDto> {
    windows_mgr::list_windows()
        .into_iter()
        .map(|w| WindowInfoDto {
            hwnd: w.hwnd,
            title: w.title,
            class_name: w.class_name,
            left: w.left,
            top: w.top,
            right: w.right,
            bottom: w.bottom,
            pid: w.pid,
            is_minimized: w.is_minimized,
            is_maximized: w.is_maximized,
            is_foreground: w.is_foreground,
        })
        .collect()
}

#[tauri::command]
fn focus_window(hwnd: isize) -> Result<bool, String> {
    windows_mgr::focus_window(hwnd)
}

#[tauri::command]
fn manage_window(hwnd: isize, action: String, x: i32, y: i32, w: i32, h: i32) -> Result<bool, String> {
    windows_mgr::manage_window(hwnd, &action, x, y, w, h)
}

#[tauri::command]
fn poll_os_events(max_count: usize) -> Vec<OsEventDto> {
    events::poll_events(max_count)
        .into_iter()
        .map(|e| OsEventDto {
            seq: e.seq,
            kind: e.kind,
            hwnd: e.hwnd,
            title: e.title,
            class_name: e.class_name,
            timestamp_ms: e.timestamp_ms,
        })
        .collect()
}

#[tauri::command]
fn capture_uia_diff(
    state: State<'_, AppState>,
    hwnd: Option<isize>,
    max_nodes: usize,
) -> Result<UiaDiffDto, String> {
    let mut engine = state
        .uia_diff
        .lock()
        .map_err(|_| "UiaDiffEngine lock poisoned".to_string())?;
    let diff = engine.capture_and_diff(hwnd, max_nodes)?;
    let compact_text = uia_diff::format_diff_compact(&diff);
    Ok(UiaDiffDto {
        window_title: diff.window_title,
        window_changed: diff.window_changed,
        added_count: diff.added.len(),
        removed_count: diff.removed.len(),
        changed_count: diff.changed.len(),
        unchanged_count: diff.unchanged_count,
        compact_text,
        elapsed_ms: diff.elapsed_ms,
    })
}

#[tauri::command]
fn run_motion_program(kind: String, dry_run: bool) -> MotionResultDto {
    let (w, h) = input::screen_size();
    let cx = w as f64 * 0.5;
    let cy = h as f64 * 0.5;
    let ops = match kind.as_str() {
        "bezier" => vec![motion_vm::MotionOp::Bezier {
            p0: (cx - 120.0, cy),
            p1: (cx - 60.0, cy - 120.0),
            p2: (cx + 60.0, cy + 120.0),
            p3: (cx + 120.0, cy),
            steps: 24,
            button: "left".to_string(),
            step_delay_ms: 4,
        }],
        "arc" => vec![motion_vm::MotionOp::Arc {
            cx,
            cy,
            rx: 90.0,
            ry: 90.0,
            start_deg: 0.0,
            end_deg: 360.0,
            steps: 32,
            button: "left".to_string(),
            step_delay_ms: 4,
        }],
        "scroll" => vec![motion_vm::MotionOp::Scroll {
            x: cx as i32,
            y: cy as i32,
            delta_x: 0,
            delta_y: -120,
        }],
        _ => vec![motion_vm::MotionOp::Click {
            x: cx as i32,
            y: cy as i32,
            button: "left".to_string(),
            clicks: 1,
            mods: Vec::new(),
        }],
    };
    let r = motion_vm::execute_motion_program(&ops, dry_run, killswitch::global_is_aborted());
    MotionResultDto {
        executed: r.executed,
        dry_run: r.dry_run,
        ops_run: r.ops_run,
        ops_total: r.ops_total,
        elapsed_ms: r.elapsed_ms,
        status: r.status,
    }
}

#[tauri::command]
fn trigger_abort(state: State<'_, AppState>) -> f64 {
    if let Ok(guard) = state.kill_switch.lock() {
        if let Some(ks) = guard.as_ref() {
            return ks.trigger_abort();
        }
    }
    let _ = input::release_modifiers();
    0.0
}

#[tauri::command]
fn reset_abort(state: State<'_, AppState>) {
    if let Ok(guard) = state.kill_switch.lock() {
        if let Some(ks) = guard.as_ref() {
            ks.reset();
        }
    }
}

#[tauri::command]
fn set_yielded(val: bool) {
    killswitch::set_global_yielded(val);
}

#[tauri::command]
fn clipboard_get_text() -> Result<String, String> {
    windows_mgr::clipboard_get_text()
}

#[tauri::command]
fn clipboard_set_text(text: String) -> Result<bool, String> {
    windows_mgr::clipboard_set_text(&text)
}

#[tauri::command]
fn get_key_presence(providers: Vec<String>) -> std::collections::HashMap<String, bool> {
    let mut map = std::collections::HashMap::new();
    for p in providers {
        let acct = format!("{}-api-key", p.trim().to_ascii_lowercase());
        let present = keyring::Entry::new(KEYRING_SERVICE, &acct)
            .and_then(|e| e.get_password())
            .map(|s| !s.is_empty())
            .unwrap_or(false);
        map.insert(p, present);
    }
    map
}

#[tauri::command]
fn save_api_key(provider: String, value: String) -> Result<bool, String> {
    let cleaned = value.trim();
    if cleaned.is_empty() {
        return Err("API key must not be empty".to_string());
    }
    let acct = format!("{}-api-key", provider.trim().to_ascii_lowercase());
    let entry = keyring::Entry::new(KEYRING_SERVICE, &acct).map_err(|e| format!("keyring: {e}"))?;
    entry.set_password(cleaned).map_err(|e| format!("set_password: {e}"))?;
    Ok(true)
}

#[tauri::command]
fn delete_api_key(provider: String) -> Result<bool, String> {
    let acct = format!("{}-api-key", provider.trim().to_ascii_lowercase());
    if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, &acct) {
        let _ = entry.delete_credential();
    }
    Ok(true)
}

#[cfg(windows)]
fn apply_exclude_from_capture(window: &tauri::WebviewWindow) -> bool {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{
        GetWindowDisplayAffinity, SetWindowDisplayAffinity, WINDOW_DISPLAY_AFFINITY,
    };
    let Ok(raw_hwnd) = window.hwnd() else {
        return false;
    };
    let hwnd = HWND(raw_hwnd.0 as *mut std::ffi::c_void);
    unsafe {
        if SetWindowDisplayAffinity(hwnd, WINDOW_DISPLAY_AFFINITY(WDA_EXCLUDEFROMCAPTURE)).is_err() {
            return false;
        }
        let mut aff: u32 = 0;
        if GetWindowDisplayAffinity(hwnd, &mut aff).is_err() {
            return false;
        }
        aff == WDA_EXCLUDEFROMCAPTURE
    }
}

#[cfg(not(windows))]
fn apply_exclude_from_capture(_window: &tauri::WebviewWindow) -> bool {
    false
}

fn main() {
    let dpi_ok = input::ensure_dpi_aware();
    let ks = killswitch::KillSwitch::start(true).ok();
    let watcher = events::OsEventWatcher::start().ok();

    let result = tauri::Builder::default()
        .manage(AppState {
            kill_switch: Mutex::new(ks),
            _event_watcher: Mutex::new(watcher),
            uia_diff: Mutex::new(uia_diff::UiaDiffEngine::new()),
            capture_excluded: Mutex::new(false),
            dpi_v2: Mutex::new(dpi_ok),
        })
        .setup(|app| {
            // Hard Condition #2: Apply & verify WDA_EXCLUDEFROMCAPTURE BEFORE showing the window.
            if let Some(win) = app.get_webview_window("main") {
                let ok = apply_exclude_from_capture(&win);
                let state = app.state::<AppState>();
                if let Ok(mut g) = state.capture_excluded.lock() {
                    *g = ok;
                }
                let _ = win.show();
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_system_status,
            list_windows,
            focus_window,
            manage_window,
            poll_os_events,
            capture_uia_diff,
            run_motion_program,
            trigger_abort,
            reset_abort,
            set_yielded,
            clipboard_get_text,
            clipboard_set_text,
            get_key_presence,
            save_api_key,
            delete_api_key,
        ])
        .run(tauri::generate_context!());

    if let Err(err) = result {
        eprintln!("open-skydive v2 studio error: {err}");
    }
}

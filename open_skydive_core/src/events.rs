//! Event-driven OS perception (`SetWinEventHook`) + Human-First Yield watcher.
//!
//! Zero polling for window/dialog/focus changes: a dedicated OS thread pushes
//! semantic events into a fixed-capacity ring buffer (cap=128, drops oldest).
//! Also tracks real user mouse movement against our synthetic-input timestamp
//! so the Motion VM yields immediately if the user grabs the cursor.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

const MAX_EVENT_RING: usize = 128;

#[derive(Debug, Clone)]
pub struct OsEvent {
    pub seq: u64,
    pub kind: String,
    pub hwnd: isize,
    pub title: String,
    pub class_name: String,
    pub timestamp_ms: u64,
}

static EVENT_RING: OnceLock<Mutex<VecDeque<OsEvent>>> = OnceLock::new();
static EVENT_SEQ: AtomicU64 = AtomicU64::new(1);

fn ring() -> &'static Mutex<VecDeque<OsEvent>> {
    EVENT_RING.get_or_init(|| Mutex::new(VecDeque::with_capacity(MAX_EVENT_RING)))
}

#[cfg(windows)]
fn monotonic_ms() -> u64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

#[cfg(windows)]
fn push_event(kind: &str, hwnd: windows::Win32::Foundation::HWND) {
    use windows::Win32::UI::WindowsAndMessaging::{GetClassNameW, GetWindowTextW};
    let mut title_buf = [0u16; 256];
    let tlen = unsafe { GetWindowTextW(hwnd, &mut title_buf) } as usize;
    let title = String::from_utf16_lossy(&title_buf[..tlen.min(title_buf.len())]);

    let mut cls_buf = [0u16; 128];
    let clen = unsafe { GetClassNameW(hwnd, &mut cls_buf) } as usize;
    let class_name = String::from_utf16_lossy(&cls_buf[..clen.min(cls_buf.len())]);

    // Filter empty unnamed child spam except explicit dialog events.
    if title.is_empty() && !kind.starts_with("dialog") {
        return;
    }

    let ev = OsEvent {
        seq: EVENT_SEQ.fetch_add(1, Ordering::Relaxed),
        kind: kind.to_string(),
        hwnd: hwnd.0 as isize,
        title,
        class_name,
        timestamp_ms: monotonic_ms(),
    };
    if let Ok(mut guard) = ring().lock() {
        if guard.len() >= MAX_EVENT_RING {
            guard.pop_front();
        }
        guard.push_back(ev);
    }
}

#[cfg(windows)]
unsafe extern "system" fn win_event_proc(
    _hook: windows::Win32::UI::Accessibility::HWINEVENTHOOK,
    event: u32,
    hwnd: windows::Win32::Foundation::HWND,
    id_object: i32,
    _id_child: i32,
    _event_thread: u32,
    _event_time: u32,
) {
    use windows::Win32::UI::WindowsAndMessaging::{
        EVENT_OBJECT_CREATE, EVENT_OBJECT_DESTROY, EVENT_OBJECT_FOCUS,
        EVENT_SYSTEM_DIALOGEND, EVENT_SYSTEM_DIALOGSTART, EVENT_SYSTEM_FOREGROUND,
        OBJID_WINDOW,
    };

    if hwnd.0.is_null() {
        return;
    }
    let kind = match event {
        EVENT_SYSTEM_FOREGROUND => "foreground",
        EVENT_SYSTEM_DIALOGSTART => "dialog_opened",
        EVENT_SYSTEM_DIALOGEND => "dialog_closed",
        EVENT_OBJECT_CREATE if id_object == OBJID_WINDOW.0 => "window_opened",
        EVENT_OBJECT_DESTROY if id_object == OBJID_WINDOW.0 => "window_closed",
        EVENT_OBJECT_FOCUS => "focus_changed",
        _ => return,
    };
    push_event(kind, hwnd);
}

pub struct OsEventWatcher {
    running: Arc<AtomicBool>,
    thread_id: Arc<AtomicU64>,
    ready: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl OsEventWatcher {
    pub fn start() -> Result<Self, String> {
        let running = Arc::new(AtomicBool::new(true));
        let thread_id = Arc::new(AtomicU64::new(0));
        let ready = Arc::new(AtomicBool::new(false));

        let rn = Arc::clone(&running);
        let tid_out = Arc::clone(&thread_id);
        let rdy = Arc::clone(&ready);

        let handle = std::thread::Builder::new()
            .name("open-skydive-winevents".to_string())
            .spawn(move || {
                #[cfg(windows)]
                unsafe {
                    use windows::Win32::System::Threading::GetCurrentThreadId;
                    use windows::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent};
                    use windows::Win32::UI::WindowsAndMessaging::{
                        DispatchMessageW, GetMessageW, PeekMessageW, TranslateMessage,
                        EVENT_OBJECT_CREATE, EVENT_OBJECT_FOCUS, EVENT_SYSTEM_DIALOGEND,
                        EVENT_SYSTEM_FOREGROUND, MSG, PM_NOREMOVE, WINEVENT_OUTOFCONTEXT,
                        WINEVENT_SKIPOWNPROCESS, WM_QUIT,
                    };

                    let mut init = MSG::default();
                    let _ = PeekMessageW(&mut init, None, 0, 0, PM_NOREMOVE);
                    tid_out.store(GetCurrentThreadId() as u64, Ordering::SeqCst);

                    let flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS;
                    let h1 = SetWinEventHook(
                        EVENT_SYSTEM_FOREGROUND,
                        EVENT_SYSTEM_DIALOGEND,
                        None,
                        Some(win_event_proc),
                        0,
                        0,
                        flags,
                    );
                    let h2 = SetWinEventHook(
                        EVENT_OBJECT_CREATE,
                        EVENT_OBJECT_FOCUS,
                        None,
                        Some(win_event_proc),
                        0,
                        0,
                        flags,
                    );

                    rdy.store(true, Ordering::SeqCst);

                    let mut msg = MSG::default();
                    while rn.load(Ordering::SeqCst) {
                        let ret = GetMessageW(&mut msg, None, 0, 0);
                        if ret.0 <= 0 || msg.message == WM_QUIT {
                            break;
                        }
                        let _ = TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }

                    if !h1.is_invalid() {
                        let _ = UnhookWinEvent(h1);
                    }
                    if !h2.is_invalid() {
                        let _ = UnhookWinEvent(h2);
                    }
                }
                #[cfg(not(windows))]
                {
                    let _ = tid_out;
                    rdy.store(true, Ordering::SeqCst);
                    while rn.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(25));
                    }
                }
            })
            .map_err(|e| format!("Failed to spawn OS event watcher: {e}"))?;

        Ok(Self {
            running,
            thread_id,
            ready,
            handle: Some(handle),
        })
    }

    pub fn poll(&self, max_count: usize) -> Vec<OsEvent> {
        poll_events(max_count)
    }

    pub fn clear(&self) {
        clear_events();
    }

    pub fn stop(&mut self) {
        if self.handle.is_none() {
            return;
        }
        self.running.store(false, Ordering::SeqCst);
        #[cfg(windows)]
        {
            let deadline = Instant::now() + Duration::from_millis(200);
            while !self.ready.load(Ordering::SeqCst) && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(1));
            }
            let tid = self.thread_id.load(Ordering::SeqCst) as u32;
            if tid != 0 {
                unsafe {
                    use windows::Win32::Foundation::{LPARAM, WPARAM};
                    use windows::Win32::UI::WindowsAndMessaging::{PostThreadMessageW, WM_QUIT};
                    let _ = PostThreadMessageW(tid, WM_QUIT, WPARAM(0), LPARAM(0));
                }
            }
        }
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

impl Drop for OsEventWatcher {
    fn drop(&mut self) {
        self.stop();
    }
}

pub fn poll_events(max_count: usize) -> Vec<OsEvent> {
    let limit = max_count.max(1).min(MAX_EVENT_RING);
    let mut out = Vec::new();
    if let Ok(mut guard) = ring().lock() {
        for _ in 0..limit {
            if let Some(ev) = guard.pop_front() {
                out.push(ev);
            } else {
                break;
            }
        }
    }
    out
}

pub fn clear_events() {
    if let Ok(mut guard) = ring().lock() {
        guard.clear();
    }
}

/// Human-First Yield monitor: flips GLOBAL_YIELDED when the real user moves the cursor
/// significantly outside our own synthetic input window (grace_ms).
pub struct HumanYieldMonitor {
    running: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl HumanYieldMonitor {
    pub fn start(move_threshold_px: i32, grace_ms: u64) -> Result<Self, String> {
        crate::killswitch::set_global_yielded(false);
        let running = Arc::new(AtomicBool::new(true));
        let rn = Arc::clone(&running);
        let thresh = move_threshold_px.max(4);
        let grace = grace_ms.max(40);

        let handle = std::thread::Builder::new()
            .name("open-skydive-human-yield".to_string())
            .spawn(move || {
                #[cfg(windows)]
                unsafe {
                    use windows::Win32::Foundation::POINT;
                    use windows::Win32::UI::WindowsAndMessaging::GetCursorPos;

                    let mut last = POINT::default();
                    let _ = GetCursorPos(&mut last);
                    while rn.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(20));
                        let mut cur = POINT::default();
                        if GetCursorPos(&mut cur).is_ok() {
                            let dx = (cur.x - last.x).abs();
                            let dy = (cur.y - last.y).abs();
                            last = cur;
                            if (dx >= thresh || dy >= thresh)
                                && crate::killswitch::ms_since_synthetic_input() > grace
                            {
                                crate::killswitch::set_global_yielded(true);
                            }
                        }
                    }
                }
                #[cfg(not(windows))]
                {
                    let _ = (thresh, grace);
                    while rn.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(25));
                    }
                }
            })
            .map_err(|e| format!("Failed to spawn human-yield monitor: {e}"))?;

        Ok(Self {
            running,
            handle: Some(handle),
        })
    }

    pub fn is_yielded(&self) -> bool {
        crate::killswitch::global_is_yielded()
    }

    pub fn reset(&self) {
        crate::killswitch::set_global_yielded(false);
    }

    pub fn stop(&mut self) {
        self.running.store(false, Ordering::SeqCst);
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

impl Drop for HumanYieldMonitor {
    fn drop(&mut self) {
        self.stop();
    }
}

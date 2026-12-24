//! Dedicated OS-thread hardware kill switch (Ctrl+Shift+X + double-tap Esc).
//!
//! Hard Condition #6:
//! - Dedicated Rust OS thread registers Ctrl+Shift+X via RegisterHotKey and monitors
//!   double-tap Esc via WH_KEYBOARD_LL (no focus stealing, does not swallow Esc).
//! - Lock-free global atomics ensure double-tap Esc keeps working across unlimited
//!   Doctor checks and session restarts (no stale OnceLock handles).
//! - Startup/shutdown handshake guarantees stop() can never deadlock if called early.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use crate::input::release_modifiers;

#[cfg(windows)]
const HOTKEY_ID_KILL: i32 = 0x51D0;
const DOUBLE_ESC_WINDOW: Duration = Duration::from_millis(400);

// Lock-free global flags shared with WH_KEYBOARD_LL callback, Motion VM, and Human-First Yield.
static GLOBAL_ABORTED: AtomicBool = AtomicBool::new(false);
static GLOBAL_YIELDED: AtomicBool = AtomicBool::new(false);
static GLOBAL_CLEARED: AtomicU64 = AtomicU64::new(0);
static LAST_SYNTHETIC_MS: AtomicU64 = AtomicU64::new(0);

#[inline]
pub fn global_is_aborted() -> bool {
    GLOBAL_ABORTED.load(Ordering::SeqCst)
}

#[inline]
pub fn global_is_yielded() -> bool {
    GLOBAL_YIELDED.load(Ordering::SeqCst)
}

#[inline]
pub fn set_global_yielded(val: bool) {
    GLOBAL_YIELDED.store(val, Ordering::SeqCst);
}

#[cfg(windows)]
#[inline]
pub fn mark_synthetic_input() {
    LAST_SYNTHETIC_MS.store(monotonic_ms(), Ordering::SeqCst);
}

#[cfg(not(windows))]
#[inline]
pub fn mark_synthetic_input() {}

#[cfg(windows)]
#[inline]
pub fn ms_since_synthetic_input() -> u64 {
    let last = LAST_SYNTHETIC_MS.load(Ordering::SeqCst);
    if last == 0 {
        return u64::MAX;
    }
    monotonic_ms().saturating_sub(last)
}

#[cfg(not(windows))]
#[inline]
pub fn ms_since_synthetic_input() -> u64 {
    u64::MAX
}
#[cfg(windows)]
static GLOBAL_TRIGGER_MS: AtomicU64 = AtomicU64::new(0);
#[cfg(windows)]
static LAST_ESC_UP_MS: AtomicU64 = AtomicU64::new(0);

#[cfg(windows)]
fn monotonic_ms() -> u64 {
    use std::sync::OnceLock;
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

#[cfg(windows)]
unsafe extern "system" fn ll_keyboard_proc(
    code: i32,
    wparam: windows::Win32::Foundation::WPARAM,
    lparam: windows::Win32::Foundation::LPARAM,
) -> windows::Win32::Foundation::LRESULT {
    use windows::Win32::UI::Input::KeyboardAndMouse::VK_ESCAPE;
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, KBDLLHOOKSTRUCT, WM_KEYUP, WM_SYSKEYUP,
    };

    if code >= 0 && lparam.0 != 0 && (wparam.0 as u32 == WM_KEYUP || wparam.0 as u32 == WM_SYSKEYUP) {
        let kb = *(lparam.0 as *const KBDLLHOOKSTRUCT);
        if kb.vkCode == VK_ESCAPE.0 as u32 {
            let now = monotonic_ms();
            let prev = LAST_ESC_UP_MS.swap(now, Ordering::SeqCst);
            if prev > 0 && now.saturating_sub(prev) <= DOUBLE_ESC_WINDOW.as_millis() as u64 {
                LAST_ESC_UP_MS.store(0, Ordering::SeqCst);
                GLOBAL_ABORTED.store(true, Ordering::SeqCst);
                GLOBAL_CLEARED.fetch_add(1, Ordering::SeqCst);
                GLOBAL_TRIGGER_MS.store(now, Ordering::SeqCst);
                let _ = release_modifiers();
            }
        }
    }
    CallNextHookEx(None, code, wparam, lparam)
}

pub struct KillSwitch {
    aborted: Arc<AtomicBool>,
    pending_cleared: Arc<AtomicU64>,
    running: Arc<AtomicBool>,
    thread_id: Arc<AtomicU64>,
    ready: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl KillSwitch {
    pub fn start(double_tap_esc: bool) -> Result<Self, String> {
        GLOBAL_ABORTED.store(false, Ordering::SeqCst);
        #[cfg(windows)]
        LAST_ESC_UP_MS.store(0, Ordering::SeqCst);

        let aborted = Arc::new(AtomicBool::new(false));
        let pending_cleared = Arc::new(AtomicU64::new(0));
        let running = Arc::new(AtomicBool::new(true));
        let thread_id = Arc::new(AtomicU64::new(0));
        let ready = Arc::new(AtomicBool::new(false));

        let ab = Arc::clone(&aborted);
        let pc = Arc::clone(&pending_cleared);
        let rn = Arc::clone(&running);
        let tid_out = Arc::clone(&thread_id);
        let rdy = Arc::clone(&ready);

        let handle = std::thread::Builder::new()
            .name("open-skydive-killswitch".to_string())
            .spawn(move || {
                #[cfg(windows)]
                unsafe {
                    use windows::Win32::System::Threading::GetCurrentThreadId;
                    use windows::Win32::UI::Input::KeyboardAndMouse::{
                        RegisterHotKey, UnregisterHotKey, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT,
                    };
                    use windows::Win32::UI::WindowsAndMessaging::{
                        DispatchMessageW, GetMessageW, PeekMessageW, SetWindowsHookExW,
                        TranslateMessage, UnhookWindowsHookEx, MSG, PM_NOREMOVE, WH_KEYBOARD_LL,
                        WM_HOTKEY, WM_QUIT,
                    };

                    // Force thread message queue creation BEFORE publishing tid/ready.
                    let mut init_msg = MSG::default();
                    let _ = PeekMessageW(&mut init_msg, None, 0, 0, PM_NOREMOVE);
                    tid_out.store(GetCurrentThreadId() as u64, Ordering::SeqCst);

                    // Register Ctrl+Shift+X global hotkey (ignore conflict if another instance owns it).
                    let _ = RegisterHotKey(
                        None,
                        HOTKEY_ID_KILL,
                        MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
                        b'X' as u32,
                    );

                    // Low-level hook for double-tap Esc.
                    let hook = if double_tap_esc {
                        SetWindowsHookExW(WH_KEYBOARD_LL, Some(ll_keyboard_proc), None, 0).ok()
                    } else {
                        None
                    };

                    rdy.store(true, Ordering::SeqCst);

                    let mut msg = MSG::default();
                    while rn.load(Ordering::SeqCst) {
                        let ret = GetMessageW(&mut msg, None, 0, 0);
                        if ret.0 <= 0 || msg.message == WM_QUIT {
                            break;
                        }
                        if msg.message == WM_HOTKEY && msg.wParam.0 as i32 == HOTKEY_ID_KILL {
                            ab.store(true, Ordering::SeqCst);
                            GLOBAL_ABORTED.store(true, Ordering::SeqCst);
                            pc.fetch_add(1, Ordering::SeqCst);
                            GLOBAL_CLEARED.fetch_add(1, Ordering::SeqCst);
                            GLOBAL_TRIGGER_MS.store(monotonic_ms(), Ordering::SeqCst);
                            let _ = release_modifiers();
                        } else {
                            let _ = TranslateMessage(&msg);
                            DispatchMessageW(&msg);
                        }
                    }

                    if let Some(h) = hook {
                        let _ = UnhookWindowsHookEx(h);
                    }
                    let _ = UnregisterHotKey(None, HOTKEY_ID_KILL);
                }
                #[cfg(not(windows))]
                {
                    let _ = (ab, pc, tid_out, double_tap_esc);
                    rdy.store(true, Ordering::SeqCst);
                    while rn.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(25));
                    }
                }
            })
            .map_err(|e| format!("Failed to spawn killswitch thread: {e}"))?;

        Ok(Self {
            aborted,
            pending_cleared,
            running,
            thread_id,
            ready,
            handle: Some(handle),
        })
    }

    #[inline]
    pub fn is_aborted(&self) -> bool {
        self.aborted.load(Ordering::SeqCst) || GLOBAL_ABORTED.load(Ordering::SeqCst)
    }

    pub fn pending_cleared_count(&self) -> u64 {
        self.pending_cleared
            .load(Ordering::SeqCst)
            .max(GLOBAL_CLEARED.load(Ordering::SeqCst))
    }

    pub fn trigger_abort(&self) -> f64 {
        let t0 = Instant::now();
        self.aborted.store(true, Ordering::SeqCst);
        GLOBAL_ABORTED.store(true, Ordering::SeqCst);
        self.pending_cleared.fetch_add(1, Ordering::SeqCst);
        GLOBAL_CLEARED.fetch_add(1, Ordering::SeqCst);
        #[cfg(windows)]
        GLOBAL_TRIGGER_MS.store(monotonic_ms(), Ordering::SeqCst);
        let _ = release_modifiers();
        t0.elapsed().as_secs_f64() * 1000.0
    }

    pub fn reset(&self) {
        self.aborted.store(false, Ordering::SeqCst);
        GLOBAL_ABORTED.store(false, Ordering::SeqCst);
        #[cfg(windows)]
        LAST_ESC_UP_MS.store(0, Ordering::SeqCst);
    }

    pub fn aborted_handle(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.aborted)
    }

    pub fn stop(&mut self) {
        if self.handle.is_none() {
            return;
        }
        self.running.store(false, Ordering::SeqCst);
        #[cfg(windows)]
        {
            // Wait briefly for the message queue to exist so PostThreadMessageW never misses WM_QUIT.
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

impl Drop for KillSwitch {
    fn drop(&mut self) {
        self.stop();
    }
}

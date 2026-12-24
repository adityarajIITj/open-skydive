//! DPI awareness, 64x64 patch drift check, modifier release, SendInput clicking,
//! and WDA_EXCLUDEFROMCAPTURE dry-run crosshair overlay.

use std::time::Instant;

use crate::capture::luma_diff_rgba;

#[derive(Debug, Clone)]
pub struct ClickResult {
    pub executed: bool,
    pub dry_run: bool,
    pub x: i32,
    pub y: i32,
    pub drift: Option<f32>,
    pub inject_ms: f64,
    pub reason: String,
}

#[derive(Debug, Clone)]
pub struct TypeResult {
    pub executed: bool,
    pub dry_run: bool,
    pub chars_count: usize,
    pub inject_ms: f64,
    pub reason: String,
}

#[derive(Debug, Clone)]
pub struct HotkeyResult {
    pub executed: bool,
    pub dry_run: bool,
    pub keys_count: usize,
    pub inject_ms: f64,
    pub reason: String,
}

#[derive(Debug, Clone)]
pub struct DragResult {
    pub executed: bool,
    pub dry_run: bool,
    pub points_count: usize,
    pub inject_ms: f64,
    pub reason: String,
}

/// Return DPI-aware primary screen dimensions `(width, height)`.
pub fn screen_size() -> (i32, i32) {
    #[cfg(windows)]
    {
        ensure_dpi_aware();
        unsafe {
            use windows::Win32::UI::WindowsAndMessaging::{
                GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN,
            };
            (
                GetSystemMetrics(SM_CXSCREEN).max(1),
                GetSystemMetrics(SM_CYSCREEN).max(1),
            )
        }
    }
    #[cfg(not(windows))]
    {
        (1280, 720)
    }
}

/// Hard Condition #3: Call SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
/// before reading monitor bounds or injecting coordinates.
pub fn ensure_dpi_aware() -> bool {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::UI::HiDpi::{
            SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
        };
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2).is_ok()
    }
    #[cfg(not(windows))]
    {
        true
    }
}

/// Release held Ctrl, Alt, Shift, Win keys AND held mouse buttons via SendInput.
/// Uses a stack array (no heap allocation) and only sends UP events for inputs
/// currently reported down by GetAsyncKeyState.
pub fn release_modifiers() -> Result<(), String> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::UI::Input::KeyboardAndMouse::{
            GetAsyncKeyState, SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT,
            KEYEVENTF_KEYUP, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_RIGHTUP,
            MOUSEINPUT, VIRTUAL_KEY, VK_CONTROL, VK_LBUTTON, VK_LCONTROL, VK_LMENU, VK_LSHIFT,
            VK_LWIN, VK_MBUTTON, VK_MENU, VK_RBUTTON, VK_RCONTROL, VK_RMENU, VK_RSHIFT, VK_RWIN,
            VK_SHIFT,
        };
        let vks: [VIRTUAL_KEY; 11] = [
            VK_CONTROL,
            VK_LCONTROL,
            VK_RCONTROL,
            VK_MENU,
            VK_LMENU,
            VK_RMENU,
            VK_SHIFT,
            VK_LSHIFT,
            VK_RSHIFT,
            VK_LWIN,
            VK_RWIN,
        ];
        let zero = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(0),
                    wScan: 0,
                    dwFlags: KEYEVENTF_KEYUP,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        let mut inputs = [zero; 14];
        let mut count = 0usize;
        for vk in vks {
            if (GetAsyncKeyState(vk.0 as i32) as u16) & 0x8000 != 0 {
                inputs[count].Anonymous.ki.wVk = vk;
                count += 1;
            }
        }
        for (vk, flag) in [
            (VK_LBUTTON, MOUSEEVENTF_LEFTUP),
            (VK_RBUTTON, MOUSEEVENTF_RIGHTUP),
            (VK_MBUTTON, MOUSEEVENTF_MIDDLEUP),
        ] {
            if (GetAsyncKeyState(vk.0 as i32) as u16) & 0x8000 != 0 && count < inputs.len() {
                inputs[count] = INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dx: 0,
                            dy: 0,
                            mouseData: 0,
                            dwFlags: flag,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                };
                count += 1;
            }
        }
        if count > 0 {
            let size = std::mem::size_of::<INPUT>() as i32;
            crate::killswitch::mark_synthetic_input();
            SendInput(&inputs[..count], size);
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        Ok(())
    }
}

pub fn patch_drift_rgba(expected: &[u8], current: &[u8]) -> f32 {
    luma_diff_rgba(expected, current)
}

#[allow(clippy::too_many_arguments)]
pub fn send_click(
    x: i32,
    y: i32,
    button: &str,
    double: bool,
    expected_patch: Option<&[u8]>,
    current_patch: Option<&[u8]>,
    drift_threshold: f32,
    dry_run: bool,
    aborted: bool,
) -> ClickResult {
    let t0 = Instant::now();
    if aborted {
        return ClickResult {
            executed: false,
            dry_run,
            x,
            y,
            drift: None,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "kill_switch_aborted".to_string(),
        };
    }

    let drift = match (expected_patch, current_patch) {
        (Some(a), Some(b)) => {
            let d = patch_drift_rgba(a, b);
            if d > drift_threshold {
                return ClickResult {
                    executed: false,
                    dry_run,
                    x,
                    y,
                    drift: Some(d),
                    inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                    reason: format!("stale_patch_abort: drift {d:.4} > {drift_threshold:.4}"),
                };
            }
            Some(d)
        }
        _ => None,
    };

    if dry_run {
        // Hard Condition #7: never call SendInput when dry_run = true.
        return ClickResult {
            executed: false,
            dry_run: true,
            x,
            y,
            drift,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "dry_run_crosshair_only".to_string(),
        };
    }

    #[cfg(windows)]
    {
        ensure_dpi_aware();
        unsafe {
            use windows::Win32::UI::Input::KeyboardAndMouse::{
                SendInput, INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN,
                MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_MOVE,
                MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_VIRTUALDESK, MOUSEINPUT,
            };
            use windows::Win32::UI::WindowsAndMessaging::{
                GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
                SM_YVIRTUALSCREEN,
            };

            let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
            let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
            let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN).max(1);
            let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN).max(1);

            let norm_x = (((x - vx) as f64) * 65535.0 / (vw as f64 - 1.0).max(1.0)).round() as i32;
            let norm_y = (((y - vy) as f64) * 65535.0 / (vh as f64 - 1.0).max(1.0)).round() as i32;

            let (down, up) = match button {
                "right" => (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle" => (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
                _ => (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            };

            let move_input = INPUT {
                r#type: INPUT_MOUSE,
                Anonymous: INPUT_0 {
                    mi: MOUSEINPUT {
                        dx: norm_x,
                        dy: norm_y,
                        mouseData: 0,
                        dwFlags: MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                        time: 0,
                        dwExtraInfo: 0,
                    },
                },
            };
            let clicks = if double { 2 } else { 1 };
            let mut inputs = Vec::with_capacity(1 + clicks * 2);
            inputs.push(move_input);
            for _ in 0..clicks {
                inputs.push(INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dx: 0,
                            dy: 0,
                            mouseData: 0,
                            dwFlags: down,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
                inputs.push(INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dx: 0,
                            dy: 0,
                            mouseData: 0,
                            dwFlags: up,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
            }
            crate::killswitch::mark_synthetic_input();
            let sent = SendInput(&inputs, std::mem::size_of::<INPUT>() as i32);
            let ok = sent == inputs.len() as u32;
            return ClickResult {
                executed: ok,
                dry_run: false,
                x,
                y,
                drift,
                inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                reason: if ok {
                    "clicked".to_string()
                } else {
                    format!("SendInput partial: {sent}/{}", inputs.len())
                },
            };
        }
    }

    #[cfg(not(windows))]
    ClickResult {
        executed: false,
        dry_run: false,
        x,
        y,
        drift,
        inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
        reason: "non_windows_platform".to_string(),
    }
}

/// Type Unicode text via Win32 SendInput (KEYEVENTF_UNICODE).
/// Respects dry_run = true (never calls SendInput) and aborted = true.
pub fn type_text(text: &str, dry_run: bool, aborted: bool) -> TypeResult {
    let t0 = Instant::now();
    let chars_count = text.chars().count();
    if aborted {
        return TypeResult {
            executed: false,
            dry_run,
            chars_count,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "kill_switch_aborted".to_string(),
        };
    }
    if text.is_empty() {
        return TypeResult {
            executed: false,
            dry_run,
            chars_count: 0,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "empty_text".to_string(),
        };
    }
    if dry_run {
        return TypeResult {
            executed: false,
            dry_run: true,
            chars_count,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "dry_run_no_sendinput".to_string(),
        };
    }

    #[cfg(windows)]
    unsafe {
        use windows::Win32::UI::Input::KeyboardAndMouse::{
            SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP,
            KEYEVENTF_UNICODE, VIRTUAL_KEY, VK_RETURN, VK_TAB,
        };

        let mut inputs: Vec<INPUT> = Vec::with_capacity(text.len() * 2);
        for ch in text.chars() {
            if ch == '\r' {
                continue;
            }
            if ch == '\n' || ch == '\t' {
                let vk = if ch == '\n' { VK_RETURN } else { VK_TAB };
                for flags in [Default::default(), KEYEVENTF_KEYUP] {
                    inputs.push(INPUT {
                        r#type: INPUT_KEYBOARD,
                        Anonymous: INPUT_0 {
                            ki: KEYBDINPUT {
                                wVk: vk,
                                wScan: 0,
                                dwFlags: flags,
                                time: 0,
                                dwExtraInfo: 0,
                            },
                        },
                    });
                }
                continue;
            }
            let mut utf16 = [0u16; 2];
            for code_unit in ch.encode_utf16(&mut utf16) {
                for flags in [KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP] {
                    inputs.push(INPUT {
                        r#type: INPUT_KEYBOARD,
                        Anonymous: INPUT_0 {
                            ki: KEYBDINPUT {
                                wVk: VIRTUAL_KEY(0),
                                wScan: *code_unit,
                                dwFlags: flags,
                                time: 0,
                                dwExtraInfo: 0,
                            },
                        },
                    });
                }
            }
        }
        if inputs.is_empty() {
            return TypeResult {
                executed: false,
                dry_run: false,
                chars_count: 0,
                inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                reason: "empty_after_filter".to_string(),
            };
        }
        let sent = SendInput(&inputs, std::mem::size_of::<INPUT>() as i32);
        let ok = sent == inputs.len() as u32;
        return TypeResult {
            executed: ok,
            dry_run: false,
            chars_count,
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: if ok {
                "typed".to_string()
            } else {
                format!("SendInput partial: {sent}/{}", inputs.len())
            },
        };
    }

    #[cfg(not(windows))]
    TypeResult {
        executed: false,
        dry_run: false,
        chars_count,
        inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
        reason: "non_windows_platform".to_string(),
    }
}

#[cfg(windows)]
fn parse_vk(name: &str) -> Option<windows::Win32::UI::Input::KeyboardAndMouse::VIRTUAL_KEY> {
    use windows::Win32::UI::Input::KeyboardAndMouse::*;
    let key = name.trim().to_ascii_lowercase();
    match key.as_str() {
        "ctrl" | "control" => Some(VK_CONTROL),
        "alt" | "menu" => Some(VK_MENU),
        "shift" => Some(VK_SHIFT),
        "win" | "windows" | "meta" | "super" => Some(VK_LWIN),
        "enter" | "return" => Some(VK_RETURN),
        "esc" | "escape" => Some(VK_ESCAPE),
        "tab" => Some(VK_TAB),
        "space" => Some(VK_SPACE),
        "backspace" | "bksp" => Some(VK_BACK),
        "delete" | "del" => Some(VK_DELETE),
        "up" => Some(VK_UP),
        "down" => Some(VK_DOWN),
        "left" => Some(VK_LEFT),
        "right" => Some(VK_RIGHT),
        "home" => Some(VK_HOME),
        "end" => Some(VK_END),
        "pageup" | "pgup" => Some(VK_PRIOR),
        "pagedown" | "pgdn" => Some(VK_NEXT),
        "f1" => Some(VK_F1),
        "f2" => Some(VK_F2),
        "f3" => Some(VK_F3),
        "f4" => Some(VK_F4),
        "f5" => Some(VK_F5),
        "f6" => Some(VK_F6),
        "f7" => Some(VK_F7),
        "f8" => Some(VK_F8),
        "f9" => Some(VK_F9),
        "f10" => Some(VK_F10),
        "f11" => Some(VK_F11),
        "f12" => Some(VK_F12),
        s if s.len() == 1 => {
            let b = s.as_bytes()[0];
            if b.is_ascii_lowercase() {
                Some(VIRTUAL_KEY((b - b'a' + b'A') as u16))
            } else if b.is_ascii_digit() {
                Some(VIRTUAL_KEY(b as u16))
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Press and release a key chord (e.g. ["alt", "f4"]) via Win32 SendInput.
/// Respects dry_run = true (never calls SendInput) and aborted = true.
pub fn press_hotkey(keys: &[String], dry_run: bool, aborted: bool) -> HotkeyResult {
    let t0 = Instant::now();
    if aborted {
        return HotkeyResult {
            executed: false,
            dry_run,
            keys_count: keys.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "kill_switch_aborted".to_string(),
        };
    }
    if keys.is_empty() || keys.len() > 6 {
        return HotkeyResult {
            executed: false,
            dry_run,
            keys_count: keys.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "invalid_key_count".to_string(),
        };
    }
    #[cfg(windows)]
    {
        use windows::Win32::UI::Input::KeyboardAndMouse::{
            SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP, VIRTUAL_KEY,
        };
        let mut vks: Vec<VIRTUAL_KEY> = Vec::with_capacity(keys.len());
        for k in keys {
            match parse_vk(k) {
                Some(vk) => vks.push(vk),
                None => {
                    return HotkeyResult {
                        executed: false,
                        dry_run,
                        keys_count: keys.len(),
                        inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                        reason: format!("unknown_key:{k}"),
                    };
                }
            }
        }
        if dry_run {
            return HotkeyResult {
                executed: false,
                dry_run: true,
                keys_count: vks.len(),
                inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                reason: "dry_run_no_sendinput".to_string(),
            };
        }
        unsafe {
            let mut inputs: Vec<INPUT> = Vec::with_capacity(vks.len() * 2);
            for vk in &vks {
                inputs.push(INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: *vk,
                            wScan: 0,
                            dwFlags: Default::default(),
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
            }
            for vk in vks.iter().rev() {
                inputs.push(INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: *vk,
                            wScan: 0,
                            dwFlags: KEYEVENTF_KEYUP,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                });
            }
            crate::killswitch::mark_synthetic_input();
            let sent = SendInput(&inputs, std::mem::size_of::<INPUT>() as i32);
            let ok = sent == inputs.len() as u32;
            HotkeyResult {
                executed: ok,
                dry_run: false,
                keys_count: vks.len(),
                inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                reason: if ok {
                    "hotkey_sent".to_string()
                } else {
                    format!("SendInput partial: {sent}/{}", inputs.len())
                },
            }
        }
    }
    #[cfg(not(windows))]
    {
        HotkeyResult {
            executed: false,
            dry_run,
            keys_count: keys.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "non_windows_platform".to_string(),
        }
    }
}

#[cfg(windows)]
pub(crate) fn key_chord_down(keys: &[String]) -> Result<(), String> {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT,
    };
    let mut inputs: Vec<INPUT> = Vec::with_capacity(keys.len());
    for k in keys {
        let vk = parse_vk(k).ok_or_else(|| format!("unknown_key:{k}"))?;
        inputs.push(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: vk,
                    wScan: 0,
                    dwFlags: Default::default(),
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        });
    }
    if !inputs.is_empty() {
        crate::killswitch::mark_synthetic_input();
        unsafe {
            SendInput(&inputs, std::mem::size_of::<INPUT>() as i32);
        }
    }
    Ok(())
}

/// Press a mouse button at `points[0]`, drag smoothly through every `(x, y)` point,
/// and release at the final point. Checks the global kill switch on every step and
/// always releases the button on exit or abort.
pub fn drag_path(
    points: &[(i32, i32)],
    button: &str,
    step_delay_ms: u64,
    dry_run: bool,
    aborted: bool,
) -> DragResult {
    let t0 = Instant::now();
    if aborted || crate::killswitch::global_is_aborted() {
        return DragResult {
            executed: false,
            dry_run,
            points_count: points.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "kill_switch_aborted".to_string(),
        };
    }
    if points.len() < 2 || points.len() > 512 {
        return DragResult {
            executed: false,
            dry_run,
            points_count: points.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "invalid_point_count".to_string(),
        };
    }
    if dry_run {
        return DragResult {
            executed: false,
            dry_run: true,
            points_count: points.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "dry_run_no_sendinput".to_string(),
        };
    }

    #[cfg(windows)]
    {
        ensure_dpi_aware();
        unsafe {
            use windows::Win32::UI::Input::KeyboardAndMouse::{
                SendInput, INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN,
                MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_MOVE,
                MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_VIRTUALDESK, MOUSEINPUT,
            };
            use windows::Win32::UI::WindowsAndMessaging::{
                GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
                SM_YVIRTUALSCREEN,
            };

            let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
            let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
            let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN).max(1);
            let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN).max(1);

            let to_abs = |x: i32, y: i32| -> (i32, i32) {
                let nx = (((x - vx) as f64) * 65535.0 / (vw as f64 - 1.0).max(1.0)).round() as i32;
                let ny = (((y - vy) as f64) * 65535.0 / (vh as f64 - 1.0).max(1.0)).round() as i32;
                (nx, ny)
            };

            let (down, up) = match button {
                "right" => (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle" => (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
                _ => (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            };

            let make_move = |x: i32, y: i32| -> INPUT {
                let (nx, ny) = to_abs(x, y);
                INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dx: nx,
                            dy: ny,
                            mouseData: 0,
                            dwFlags: MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                }
            };
            let make_btn = |flags| -> INPUT {
                INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dx: 0,
                            dy: 0,
                            mouseData: 0,
                            dwFlags: flags,
                            time: 0,
                            dwExtraInfo: 0,
                        },
                    },
                }
            };

            let size = std::mem::size_of::<INPUT>() as i32;
            let (x0, y0) = points[0];
            SendInput(&[make_move(x0, y0)], size);
            std::thread::sleep(std::time::Duration::from_millis(15));
            SendInput(&[make_btn(down)], size);

            let delay = step_delay_ms.min(50);
            let mut aborted_mid = false;
            let mut moved = 1usize;
            for &(px, py) in &points[1..] {
                if crate::killswitch::global_is_aborted() {
                    aborted_mid = true;
                    break;
                }
                SendInput(&[make_move(px, py)], size);
                moved += 1;
                if delay > 0 {
                    std::thread::sleep(std::time::Duration::from_millis(delay));
                }
            }

            // Always release mouse button so the OS never stays stuck in drag state.
            SendInput(&[make_btn(up)], size);

            DragResult {
                executed: !aborted_mid,
                dry_run: false,
                points_count: moved,
                inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
                reason: if aborted_mid {
                    "kill_switch_aborted_mid_drag".to_string()
                } else {
                    "drag_complete".to_string()
                },
            }
        }
    }
    #[cfg(not(windows))]
    {
        DragResult {
            executed: false,
            dry_run,
            points_count: points.len(),
            inject_ms: t0.elapsed().as_secs_f64() * 1000.0,
            reason: "non_windows_platform".to_string(),
        }
    }
}

/// Draw a temporary dry-run crosshair overlay excluded from screen capture.
/// Hard Condition #2: ALWAYS calls SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
/// BEFORE calling ShowWindow.
pub fn show_dry_run_crosshair(x: i32, y: i32, duration_ms: u64) -> Result<bool, String> {
    #[cfg(windows)]
    {
        ensure_dpi_aware();
        unsafe {
            use windows::core::PCWSTR;
            use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, WPARAM};
            use windows::Win32::Graphics::Gdi::{
                BeginPaint, CreatePen, CreateSolidBrush, DeleteObject, Ellipse, EndPaint, FillRect,
                GetStockObject, LineTo, MoveToEx, SelectObject, HOLLOW_BRUSH, PAINTSTRUCT, PS_SOLID,
            };
            use windows::Win32::System::LibraryLoader::GetModuleHandleW;
            use windows::Win32::UI::WindowsAndMessaging::{
                CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW,
                GetWindowDisplayAffinity, PeekMessageW, RegisterClassW, SetLayeredWindowAttributes,
                SetWindowDisplayAffinity, ShowWindow, TranslateMessage, LWA_COLORKEY, MSG, PM_REMOVE,
                SW_SHOWNOACTIVATE, WDA_EXCLUDEFROMCAPTURE, WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE,
                WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
            };

            const SIZE: i32 = 64;
            const HALF: i32 = SIZE / 2;

            unsafe extern "system" fn wnd_proc(
                hwnd: HWND,
                msg: u32,
                wparam: WPARAM,
                lparam: LPARAM,
            ) -> LRESULT {
                const WM_PAINT: u32 = 0x000F;
                if msg == WM_PAINT {
                    let mut ps = PAINTSTRUCT::default();
                    let hdc = BeginPaint(hwnd, &mut ps);
                    let bg = CreateSolidBrush(COLORREF(0x00000000));
                    FillRect(hdc, &ps.rcPaint, bg);
                    let _ = DeleteObject(bg);

                    let pen = CreatePen(PS_SOLID, 2, COLORREF(0x002828FF)); // BGR red
                    let old_pen = SelectObject(hdc, pen);
                    let hollow = GetStockObject(HOLLOW_BRUSH);
                    let old_brush = SelectObject(hdc, hollow);

                    let _ = Ellipse(hdc, 14, 14, SIZE - 14, SIZE - 14);
                    let _ = MoveToEx(hdc, 2, HALF, None);
                    let _ = LineTo(hdc, HALF - 6, HALF);
                    let _ = MoveToEx(hdc, HALF + 6, HALF, None);
                    let _ = LineTo(hdc, SIZE - 2, HALF);
                    let _ = MoveToEx(hdc, HALF, 2, None);
                    let _ = LineTo(hdc, HALF, HALF - 6);
                    let _ = MoveToEx(hdc, HALF, HALF + 6, None);
                    let _ = LineTo(hdc, HALF, SIZE - 2);

                    let _ = SelectObject(hdc, old_brush);
                    let _ = SelectObject(hdc, old_pen);
                    let _ = DeleteObject(pen);
                    let _ = EndPaint(hwnd, &ps);
                    return LRESULT(0);
                }
                DefWindowProcW(hwnd, msg, wparam, lparam)
            }

            let hinst: HINSTANCE = GetModuleHandleW(None)
                .map_err(|e| format!("GetModuleHandleW: {e}"))?
                .into();
            let class_name: Vec<u16> = "OpenSkydiveCrosshair\0".encode_utf16().collect();
            let wc = WNDCLASSW {
                lpfnWndProc: Some(wnd_proc),
                hInstance: hinst,
                lpszClassName: PCWSTR(class_name.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassW(&wc);

            let hwnd = CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                PCWSTR(class_name.as_ptr()),
                PCWSTR::null(),
                WS_POPUP,
                x - HALF,
                y - HALF,
                SIZE,
                SIZE,
                None,
                None,
                hinst,
                None,
            )
            .map_err(|e| format!("CreateWindowExW: {e}"))?;

            // Hard Condition #2: exclude self from capture BEFORE ShowWindow.
            SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
                .map_err(|e| format!("SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE): {e}"))?;
            let mut affinity: u32 = 0;
            let excluded = GetWindowDisplayAffinity(hwnd, &mut affinity).is_ok()
                && affinity == WDA_EXCLUDEFROMCAPTURE.0;

            let _ = SetLayeredWindowAttributes(hwnd, COLORREF(0x00000000), 255, LWA_COLORKEY);
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);

            let deadline = Instant::now() + std::time::Duration::from_millis(duration_ms);
            let mut msg = MSG::default();
            while Instant::now() < deadline {
                while PeekMessageW(&mut msg, hwnd, 0, 0, PM_REMOVE).as_bool() {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            let _ = DestroyWindow(hwnd);
            return Ok(excluded);
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (x, y, duration_ms);
        Ok(true)
    }
}

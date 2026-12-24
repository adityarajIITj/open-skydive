//! Native Rust Motion & Input VM.
//!
//! Executes smooth hardware-timed instruction streams (`move_to`, `click`, `scroll`,
//! `bezier`, `arc`, `polyline`, `type_burst`, `hotkey`, `key_down`, `key_up`, `sleep`)
//! with zero Python GIL jitter and lock-free mid-instruction abort / Human-First Yield.

use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
pub enum MotionOp {
    MoveTo { x: i32, y: i32, duration_ms: u64 },
    Click { x: i32, y: i32, button: String, clicks: u32, mods: Vec<String> },
    MouseDown { button: String },
    MouseUp { button: String },
    Scroll { x: i32, y: i32, delta_x: i32, delta_y: i32 },
    Bezier {
        p0: (f64, f64),
        p1: (f64, f64),
        p2: (f64, f64),
        p3: (f64, f64),
        steps: usize,
        button: String,
        step_delay_ms: u64,
    },
    Arc {
        cx: f64,
        cy: f64,
        rx: f64,
        ry: f64,
        start_deg: f64,
        end_deg: f64,
        steps: usize,
        button: String,
        step_delay_ms: u64,
    },
    Polyline { points: Vec<(i32, i32)>, button: String, step_delay_ms: u64 },
    TypeBurst { text: String },
    Hotkey { keys: Vec<String> },
    Sleep { ms: u64 },
}

#[derive(Debug, Clone)]
pub struct MotionResult {
    pub executed: bool,
    pub dry_run: bool,
    pub ops_run: usize,
    pub ops_total: usize,
    pub elapsed_ms: f64,
    pub status: String,
}

/// Sample a cubic Bezier curve into integer pixel points (pure math, cross-platform).
pub fn sample_cubic_bezier(
    p0: (f64, f64),
    p1: (f64, f64),
    p2: (f64, f64),
    p3: (f64, f64),
    steps: usize,
) -> Vec<(i32, i32)> {
    let n = steps.clamp(2, 256);
    let mut pts = Vec::with_capacity(n + 1);
    for i in 0..=n {
        let t = i as f64 / n as f64;
        let u = 1.0 - t;
        let x = u * u * u * p0.0 + 3.0 * u * u * t * p1.0 + 3.0 * u * t * t * p2.0 + t * t * t * p3.0;
        let y = u * u * u * p0.1 + 3.0 * u * u * t * p1.1 + 3.0 * u * t * t * p2.1 + t * t * t * p3.1;
        pts.push((x.round() as i32, y.round() as i32));
    }
    pts
}

/// Sample an elliptical/circular arc into integer pixel points (pure math, cross-platform).
pub fn sample_arc(
    cx: f64,
    cy: f64,
    rx: f64,
    ry: f64,
    start_deg: f64,
    end_deg: f64,
    steps: usize,
) -> Vec<(i32, i32)> {
    let n = steps.clamp(2, 256);
    let mut pts = Vec::with_capacity(n + 1);
    for i in 0..=n {
        let deg = start_deg + (end_deg - start_deg) * (i as f64 / n as f64);
        let rad = deg.to_radians();
        pts.push(((cx + rx * rad.cos()).round() as i32, (cy + ry * rad.sin()).round() as i32));
    }
    pts
}

#[cfg(windows)]
fn interrupted(aborted: bool) -> Option<&'static str> {
    if aborted || crate::killswitch::global_is_aborted() {
        return Some("aborted");
    }
    if crate::killswitch::global_is_yielded() {
        return Some("yielded");
    }
    None
}

#[cfg(windows)]
unsafe fn send_abs_move(x: i32, y: i32) {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_MOVE,
        MOUSEEVENTF_VIRTUALDESK, MOUSEINPUT,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
        SM_YVIRTUALSCREEN,
    };
    let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN).max(1);
    let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN).max(1);
    let nx = (((x - vx) as f64) * 65535.0 / (vw as f64 - 1.0).max(1.0)).round() as i32;
    let ny = (((y - vy) as f64) * 65535.0 / (vh as f64 - 1.0).max(1.0)).round() as i32;
    let inp = INPUT {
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
    };
    crate::killswitch::mark_synthetic_input();
    SendInput(&[inp], std::mem::size_of::<INPUT>() as i32);
}

#[cfg(windows)]
unsafe fn send_mouse_btn(button: &str, down: bool) {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP,
        MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP,
        MOUSEINPUT,
    };
    let flag = match (button.trim().to_ascii_lowercase().as_str(), down) {
        ("right", true) => MOUSEEVENTF_RIGHTDOWN,
        ("right", false) => MOUSEEVENTF_RIGHTUP,
        ("middle", true) => MOUSEEVENTF_MIDDLEDOWN,
        ("middle", false) => MOUSEEVENTF_MIDDLEUP,
        (_, true) => MOUSEEVENTF_LEFTDOWN,
        (_, false) => MOUSEEVENTF_LEFTUP,
    };
    let inp = INPUT {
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
    crate::killswitch::mark_synthetic_input();
    SendInput(&[inp], std::mem::size_of::<INPUT>() as i32);
}

#[cfg(windows)]
unsafe fn send_scroll(x: i32, y: i32, delta_x: i32, delta_y: i32) {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_HWHEEL, MOUSEEVENTF_WHEEL, MOUSEINPUT,
    };
    send_abs_move(x, y);
    let size = std::mem::size_of::<INPUT>() as i32;
    if delta_y != 0 {
        let inp = INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx: 0,
                    dy: 0,
                    mouseData: delta_y as u32,
                    dwFlags: MOUSEEVENTF_WHEEL,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        crate::killswitch::mark_synthetic_input();
        SendInput(&[inp], size);
    }
    if delta_x != 0 {
        let inp = INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx: 0,
                    dy: 0,
                    mouseData: delta_x as u32,
                    dwFlags: MOUSEEVENTF_HWHEEL,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        crate::killswitch::mark_synthetic_input();
        SendInput(&[inp], size);
    }
}

pub fn execute_motion_program(
    ops: &[MotionOp],
    dry_run: bool,
    aborted: bool,
) -> MotionResult {
    let t0 = Instant::now();
    let total = ops.len();
    if aborted || crate::killswitch::global_is_aborted() {
        return MotionResult {
            executed: false,
            dry_run,
            ops_run: 0,
            ops_total: total,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            status: "aborted".to_string(),
        };
    }
    if crate::killswitch::global_is_yielded() {
        return MotionResult {
            executed: false,
            dry_run,
            ops_run: 0,
            ops_total: total,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            status: "yielded".to_string(),
        };
    }
    if dry_run {
        return MotionResult {
            executed: false,
            dry_run: true,
            ops_run: total,
            ops_total: total,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            status: "dry_run_validated".to_string(),
        };
    }

    #[cfg(windows)]
    {
        crate::input::ensure_dpi_aware();
        let mut run = 0usize;
        let mut status = "completed".to_string();

        unsafe {
            use windows::Win32::Foundation::POINT;
            use windows::Win32::UI::WindowsAndMessaging::GetCursorPos;

            for op in ops {
                if let Some(reason) = interrupted(aborted) {
                    status = reason.to_string();
                    break;
                }
                match op {
                    MotionOp::MoveTo { x, y, duration_ms } => {
                        let dur = (*duration_ms).min(2000);
                        if dur == 0 {
                            send_abs_move(*x, *y);
                        } else {
                            let mut cur = POINT::default();
                            let _ = GetCursorPos(&mut cur);
                            let steps = ((dur / 8) as usize).max(2);
                            for i in 1..=steps {
                                if let Some(reason) = interrupted(aborted) {
                                    status = reason.to_string();
                                    break;
                                }
                                let t = i as f64 / steps as f64;
                                // Smoothstep ease-in-out
                                let e = t * t * (3.0 - 2.0 * t);
                                let px = cur.x as f64 + ((*x - cur.x) as f64) * e;
                                let py = cur.y as f64 + ((*y - cur.y) as f64) * e;
                                send_abs_move(px.round() as i32, py.round() as i32);
                                std::thread::sleep(Duration::from_millis(dur / steps as u64));
                            }
                        }
                    }
                    MotionOp::Click { x, y, button, clicks, mods } => {
                        if !mods.is_empty() {
                            let _ = crate::input::key_chord_down(mods);
                        }
                        send_abs_move(*x, *y);
                        let n = (*clicks).clamp(1, 3);
                        for _ in 0..n {
                            send_mouse_btn(button, true);
                            std::thread::sleep(Duration::from_millis(8));
                            send_mouse_btn(button, false);
                            std::thread::sleep(Duration::from_millis(12));
                        }
                        if !mods.is_empty() {
                            let _ = crate::input::release_modifiers();
                        }
                    }
                    MotionOp::MouseDown { button } => send_mouse_btn(button, true),
                    MotionOp::MouseUp { button } => send_mouse_btn(button, false),
                    MotionOp::Scroll { x, y, delta_x, delta_y } => {
                        send_scroll(*x, *y, *delta_x, *delta_y);
                    }
                    MotionOp::Bezier { p0, p1, p2, p3, steps, button, step_delay_ms } => {
                        let pts = sample_cubic_bezier(*p0, *p1, *p2, *p3, *steps);
                        let r = crate::input::drag_path(&pts, button, *step_delay_ms, false, false);
                        if !r.executed {
                            status = r.reason;
                            break;
                        }
                    }
                    MotionOp::Arc { cx, cy, rx, ry, start_deg, end_deg, steps, button, step_delay_ms } => {
                        let pts = sample_arc(*cx, *cy, *rx, *ry, *start_deg, *end_deg, *steps);
                        let r = crate::input::drag_path(&pts, button, *step_delay_ms, false, false);
                        if !r.executed {
                            status = r.reason;
                            break;
                        }
                    }
                    MotionOp::Polyline { points, button, step_delay_ms } => {
                        let r = crate::input::drag_path(points, button, *step_delay_ms, false, false);
                        if !r.executed {
                            status = r.reason;
                            break;
                        }
                    }
                    MotionOp::TypeBurst { text } => {
                        crate::killswitch::mark_synthetic_input();
                        let r = crate::input::type_text(text, false, false);
                        if !r.executed {
                            status = r.reason;
                            break;
                        }
                    }
                    MotionOp::Hotkey { keys } => {
                        crate::killswitch::mark_synthetic_input();
                        let r = crate::input::press_hotkey(keys, false, false);
                        if !r.executed {
                            status = r.reason;
                            break;
                        }
                    }
                    MotionOp::Sleep { ms } => {
                        let mut rem = (*ms).min(10_000);
                        while rem > 0 {
                            if let Some(reason) = interrupted(aborted) {
                                status = reason.to_string();
                                break;
                            }
                            let chunk = rem.min(10);
                            std::thread::sleep(Duration::from_millis(chunk));
                            rem -= chunk;
                        }
                    }
                }
                if status != "completed" {
                    break;
                }
                run += 1;
            }
            // Guarantee no stuck modifier or mouse button on exit/abort/yield.
            let _ = crate::input::release_modifiers();
        }

        MotionResult {
            executed: status == "completed",
            dry_run: false,
            ops_run: run,
            ops_total: total,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            status,
        }
    }
    #[cfg(not(windows))]
    {
        MotionResult {
            executed: false,
            dry_run: false,
            ops_run: 0,
            ops_total: total,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            status: "non_windows_platform".to_string(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bezier_hits_endpoints() {
        let pts = sample_cubic_bezier((0.0, 0.0), (50.0, 100.0), (150.0, 100.0), (200.0, 0.0), 16);
        assert_eq!(pts.len(), 17);
        assert_eq!(pts[0], (0, 0));
        assert_eq!(pts[16], (200, 0));
        assert!(pts[8].1 > 50);
    }

    #[test]
    fn arc_closes_full_circle() {
        let pts = sample_arc(100.0, 100.0, 50.0, 50.0, 0.0, 360.0, 32);
        assert_eq!(pts.len(), 33);
        assert_eq!(pts[0], (150, 100));
        assert_eq!(pts[32], (150, 100));
    }

    #[test]
    fn dry_run_validates_without_sending() {
        let res = execute_motion_program(&[MotionOp::Sleep { ms: 5 }, MotionOp::MoveTo { x: 10, y: 10, duration_ms: 0 }], true, false);
        assert!(res.dry_run && !res.executed && res.ops_run == 2 && res.status == "dry_run_validated");
    }
}

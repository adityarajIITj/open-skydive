//! Differential UIA Graph: compact structured accessibility tree + semantic deltas.
//!
//! Instead of sending the full UIA tree every turn (2,000+ tokens), computes only
//! added/removed/changed nodes against the previous snapshot (~10x fewer tokens).
//! Also generates weighted multi-anchor fingerprints for self-healing compiled skills.

use std::collections::HashMap;
use std::time::Instant;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UiaNode {
    pub id: u32,
    pub automation_id: String,
    pub name: String,
    pub control_type: String,
    pub parent_name: String,
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub is_enabled: bool,
    pub is_offscreen: bool,
    pub fingerprint: String,
}

#[derive(Debug, Clone)]
pub struct UiaSnapshot {
    pub window_title: String,
    pub hwnd: isize,
    pub nodes: Vec<UiaNode>,
    pub elapsed_ms: f64,
}

#[derive(Debug, Clone)]
pub struct UiaNodeChange {
    pub before: UiaNode,
    pub after: UiaNode,
    pub fields: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct UiaDiff {
    pub window_title: String,
    pub window_changed: bool,
    pub added: Vec<UiaNode>,
    pub removed: Vec<UiaNode>,
    pub changed: Vec<UiaNodeChange>,
    pub unchanged_count: usize,
    pub elapsed_ms: f64,
}

pub fn make_fingerprint(
    control_type: &str,
    automation_id: &str,
    name: &str,
    parent_name: &str,
) -> String {
    format!("{control_type}|{automation_id}|{name}|{parent_name}")
}

/// Pure diff function (also unit-tested cross-platform).
pub fn diff_snapshots(prev: Option<&UiaSnapshot>, curr: &UiaSnapshot) -> UiaDiff {
    let t0 = Instant::now();
    let Some(prev) = prev else {
        return UiaDiff {
            window_title: curr.window_title.clone(),
            window_changed: true,
            added: curr.nodes.clone(),
            removed: Vec::new(),
            changed: Vec::new(),
            unchanged_count: 0,
            elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
        };
    };

    let window_changed = prev.hwnd != curr.hwnd || prev.window_title != curr.window_title;
    let mut prev_map: HashMap<&str, &UiaNode> = HashMap::with_capacity(prev.nodes.len());
    for n in &prev.nodes {
        prev_map.entry(n.fingerprint.as_str()).or_insert(n);
    }

    let mut added = Vec::new();
    let mut changed = Vec::new();
    let mut unchanged = 0usize;

    for cn in &curr.nodes {
        if let Some(pn) = prev_map.remove(cn.fingerprint.as_str()) {
            let mut fields = Vec::new();
            if pn.is_enabled != cn.is_enabled {
                fields.push(format!("enabled:{}->{}", pn.is_enabled, cn.is_enabled));
            }
            if pn.is_offscreen != cn.is_offscreen {
                fields.push(format!("offscreen:{}->{}", pn.is_offscreen, cn.is_offscreen));
            }
            if (pn.left - cn.left).abs() > 4
                || (pn.top - cn.top).abs() > 4
                || (pn.right - cn.right).abs() > 4
                || (pn.bottom - cn.bottom).abs() > 4
            {
                fields.push(format!(
                    "rect:[{},{},{},{}]->[{},{},{},{}]",
                    pn.left, pn.top, pn.right, pn.bottom, cn.left, cn.top, cn.right, cn.bottom
                ));
            }
            if fields.is_empty() {
                unchanged += 1;
            } else {
                changed.push(UiaNodeChange {
                    before: pn.clone(),
                    after: cn.clone(),
                    fields,
                });
            }
        } else {
            added.push(cn.clone());
        }
    }

    let removed: Vec<UiaNode> = prev_map.into_values().cloned().collect();
    UiaDiff {
        window_title: curr.window_title.clone(),
        window_changed,
        added,
        removed,
        changed,
        unchanged_count: unchanged,
        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
    }
}

pub fn format_diff_compact(diff: &UiaDiff) -> String {
    let mut out = String::new();
    if diff.window_changed {
        out.push_str(&format!("@WINDOW \"{}\"\n", diff.window_title));
    }
    for n in &diff.added {
        out.push_str(&format!(
            "+ [#{}] {} \"{}\" [{},{},{},{}] en={}\n",
            n.id, n.control_type, n.name, n.left, n.top, n.right, n.bottom, n.is_enabled
        ));
    }
    for c in &diff.changed {
        out.push_str(&format!(
            "~ [#{}] {} \"{}\" {}\n",
            c.after.id,
            c.after.control_type,
            c.after.name,
            c.fields.join(", ")
        ));
    }
    for n in &diff.removed {
        out.push_str(&format!("- {} \"{}\"\n", n.control_type, n.name));
    }
    out.push_str(&format!("= unchanged: {}\n", diff.unchanged_count));
    out
}

pub struct UiaDiffEngine {
    last: Option<UiaSnapshot>,
}

impl Default for UiaDiffEngine {
    fn default() -> Self {
        Self::new()
    }
}

impl UiaDiffEngine {
    pub fn new() -> Self {
        Self { last: None }
    }

    pub fn capture_and_diff(&mut self, hwnd: Option<isize>, max_nodes: usize) -> Result<UiaDiff, String> {
        let snap = snapshot_window_uia(hwnd, max_nodes)?;
        let diff = diff_snapshots(self.last.as_ref(), &snap);
        self.last = Some(snap);
        Ok(diff)
    }

    pub fn reset(&mut self) {
        self.last = None;
    }

    pub fn last_snapshot(&self) -> Option<&UiaSnapshot> {
        self.last.as_ref()
    }
}

pub fn snapshot_window_uia(hwnd_opt: Option<isize>, max_nodes: usize) -> Result<UiaSnapshot, String> {
    let cap = max_nodes.clamp(1, 512);
    #[cfg(windows)]
    {
        let t0 = Instant::now();
        unsafe {
            use std::collections::VecDeque;
            use windows::Win32::Foundation::HWND;
            use windows::Win32::System::Com::{
                CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
            };
            use windows::Win32::UI::Accessibility::{
                CUIAutomation, IUIAutomation, IUIAutomationElement,
            };
            use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW};

            let hwnd = match hwnd_opt {
                Some(h) if h != 0 => HWND(h as *mut std::ffi::c_void),
                _ => GetForegroundWindow(),
            };
            if hwnd.0.is_null() {
                return Ok(UiaSnapshot {
                    window_title: String::new(),
                    hwnd: 0,
                    nodes: Vec::new(),
                    elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
                });
            }

            let mut tbuf = [0u16; 256];
            let tlen = GetWindowTextW(hwnd, &mut tbuf) as usize;
            let window_title = String::from_utf16_lossy(&tbuf[..tlen.min(tbuf.len())]);

            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let automation: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)
                    .map_err(|e| format!("CoCreateInstance(CUIAutomation): {e}"))?;
            let root: IUIAutomationElement = automation
                .ElementFromHandle(hwnd)
                .map_err(|e| format!("ElementFromHandle: {e}"))?;
            let walker = automation
                .ControlViewWalker()
                .map_err(|e| format!("ControlViewWalker: {e}"))?;

            let mut nodes = Vec::with_capacity(cap.min(128));
            let mut queue: VecDeque<(IUIAutomationElement, String, u8)> = VecDeque::new();
            queue.push_back((root, window_title.clone(), 0));
            let mut next_id = 1u32;

            while let Some((el, parent_name, depth)) = queue.pop_front() {
                if nodes.len() >= cap {
                    break;
                }
                let name = el.CurrentName().map(|b| b.to_string()).unwrap_or_default();
                let automation_id = el
                    .CurrentAutomationId()
                    .map(|b| b.to_string())
                    .unwrap_or_default();
                let control_type = el
                    .CurrentLocalizedControlType()
                    .map(|b| b.to_string())
                    .unwrap_or_default();
                let rect = el.CurrentBoundingRectangle().ok();
                let is_enabled = el.CurrentIsEnabled().map(|b| b.as_bool()).unwrap_or(true);
                let is_offscreen = el
                    .CurrentIsOffscreen()
                    .map(|b| b.as_bool())
                    .unwrap_or(false);

                if let Some(r) = rect {
                    let has_area = r.right > r.left && r.bottom > r.top;
                    if depth > 0 && has_area && (!name.is_empty() || !automation_id.is_empty()) {
                        let fp = make_fingerprint(&control_type, &automation_id, &name, &parent_name);
                        nodes.push(UiaNode {
                            id: next_id,
                            automation_id,
                            name: name.clone(),
                            control_type,
                            parent_name: parent_name.clone(),
                            left: r.left,
                            top: r.top,
                            right: r.right,
                            bottom: r.bottom,
                            is_enabled,
                            is_offscreen,
                            fingerprint: fp,
                        });
                        next_id += 1;
                    }
                }

                if depth < 8 && nodes.len() < cap {
                    let child_parent = if !name.is_empty() { name } else { parent_name };
                    if let Ok(first) = walker.GetFirstChildElement(&el) {
                        let mut cur = Some(first);
                        let mut siblings = 0usize;
                        while let Some(c) = cur {
                            if siblings >= 64 || nodes.len() + queue.len() >= cap * 2 {
                                break;
                            }
                            let next = walker.GetNextSiblingElement(&c).ok();
                            queue.push_back((c, child_parent.clone(), depth + 1));
                            cur = next;
                            siblings += 1;
                        }
                    }
                }
            }

            Ok(UiaSnapshot {
                window_title,
                hwnd: hwnd.0 as isize,
                nodes,
                elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            })
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (hwnd_opt, cap);
        Ok(UiaSnapshot {
            window_title: String::new(),
            hwnd: 0,
            nodes: Vec::new(),
            elapsed_ms: 0.0,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn node(id: u32, name: &str, enabled: bool) -> UiaNode {
        UiaNode {
            id,
            automation_id: name.to_lowercase(),
            name: name.to_string(),
            control_type: "button".to_string(),
            parent_name: "Dialog".to_string(),
            left: 10,
            top: 20,
            right: 110,
            bottom: 50,
            is_enabled: enabled,
            is_offscreen: false,
            fingerprint: make_fingerprint("button", &name.to_lowercase(), name, "Dialog"),
        }
    }

    #[test]
    fn diff_detects_added_removed_changed_and_unchanged() {
        let s1 = UiaSnapshot {
            window_title: "App".to_string(),
            hwnd: 1,
            nodes: vec![node(1, "OK", false), node(2, "Cancel", true), node(3, "Old", true)],
            elapsed_ms: 1.0,
        };
        let s2 = UiaSnapshot {
            window_title: "App".to_string(),
            hwnd: 1,
            nodes: vec![node(1, "OK", true), node(2, "Cancel", true), node(4, "Save", true)],
            elapsed_ms: 1.0,
        };
        let d = diff_snapshots(Some(&s1), &s2);
        assert!(!d.window_changed);
        assert_eq!(d.added.len(), 1);
        assert_eq!(d.added[0].name, "Save");
        assert_eq!(d.removed.len(), 1);
        assert_eq!(d.removed[0].name, "Old");
        assert_eq!(d.changed.len(), 1);
        assert_eq!(d.changed[0].after.name, "OK");
        assert_eq!(d.unchanged_count, 1);

        let text = format_diff_compact(&d);
        assert!(text.contains("+ [#4] button \"Save\""));
        assert!(text.contains("~ [#1] button \"OK\" enabled:false->true"));
        assert!(text.contains("- button \"Old\""));
    }
}

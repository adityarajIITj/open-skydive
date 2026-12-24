//! Tier-1 local snap: fast Windows UI Automation bounding-box hit test (< 1 ms, 0 VRAM).

use std::time::Instant;

#[derive(Debug, Clone)]
pub struct UiaHit {
    pub center_x: i32,
    pub center_y: i32,
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub name: String,
    pub control_type: String,
    pub elapsed_ms: f64,
}

pub fn hit_test(x: i32, y: i32) -> Result<Option<UiaHit>, String> {
    #[cfg(windows)]
    {
        let t0 = Instant::now();
        unsafe {
            use std::cell::RefCell;
            use windows::Win32::Foundation::POINT;
            use windows::Win32::System::Com::{
                CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
            };
            use windows::Win32::UI::Accessibility::{CUIAutomation, IUIAutomation};

            thread_local! {
                static CACHED_UIA: RefCell<Option<IUIAutomation>> = const { RefCell::new(None) };
            }

            let automation: IUIAutomation = CACHED_UIA.with(|cell| -> Result<IUIAutomation, String> {
                if let Some(existing) = cell.borrow().as_ref() {
                    return Ok(existing.clone());
                }
                // Initialize COM once per thread (ignore S_FALSE / RPC_E_CHANGED_MODE).
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
                let created: IUIAutomation =
                    CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)
                        .map_err(|e| format!("CoCreateInstance(CUIAutomation): {e}"))?;
                *cell.borrow_mut() = Some(created.clone());
                Ok(created)
            })?;

            let element = match automation.ElementFromPoint(POINT { x, y }) {
                Ok(el) => el,
                Err(_) => return Ok(None),
            };

            let rect = element
                .CurrentBoundingRectangle()
                .map_err(|e| format!("CurrentBoundingRectangle: {e}"))?;
            if x < rect.left || x > rect.right || y < rect.top || y > rect.bottom {
                return Ok(None);
            }
            if rect.right <= rect.left || rect.bottom <= rect.top {
                return Ok(None);
            }

            let name = element
                .CurrentName()
                .map(|b| b.to_string())
                .unwrap_or_default();
            let control_type = element
                .CurrentLocalizedControlType()
                .map(|b| b.to_string())
                .unwrap_or_default();

            let cx = rect.left + (rect.right - rect.left) / 2;
            let cy = rect.top + (rect.bottom - rect.top) / 2;
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;

            Ok(Some(UiaHit {
                center_x: cx,
                center_y: cy,
                left: rect.left,
                top: rect.top,
                right: rect.right,
                bottom: rect.bottom,
                name,
                control_type,
                elapsed_ms,
            }))
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (x, y);
        Ok(None)
    }
}

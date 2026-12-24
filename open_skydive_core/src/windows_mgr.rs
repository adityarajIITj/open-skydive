//! Complete Win32 window management, clipboard (text), and high-res region capture.

#[derive(Debug, Clone)]
pub struct WindowInfo {
    pub hwnd: isize,
    pub title: String,
    pub class_name: String,
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub pid: u32,
    pub is_minimized: bool,
    pub is_maximized: bool,
    pub is_foreground: bool,
}

#[cfg(windows)]
unsafe extern "system" fn enum_windows_cb(
    hwnd: windows::Win32::Foundation::HWND,
    lparam: windows::Win32::Foundation::LPARAM,
) -> windows::Win32::Foundation::BOOL {
    use windows::Win32::Foundation::{BOOL, RECT};
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClassNameW, GetForegroundWindow, GetWindowRect, GetWindowTextLengthW, GetWindowTextW,
        GetWindowThreadProcessId, IsIconic, IsWindowVisible, IsZoomed,
    };

    if !IsWindowVisible(hwnd).as_bool() {
        return BOOL(1);
    }
    let len = GetWindowTextLengthW(hwnd);
    if len <= 0 {
        return BOOL(1);
    }
    let mut title_buf = vec![0u16; (len as usize) + 1];
    let copied = GetWindowTextW(hwnd, &mut title_buf) as usize;
    let title = String::from_utf16_lossy(&title_buf[..copied.min(title_buf.len())]);
    if title.trim().is_empty() {
        return BOOL(1);
    }

    let mut cls_buf = [0u16; 128];
    let clen = GetClassNameW(hwnd, &mut cls_buf) as usize;
    let class_name = String::from_utf16_lossy(&cls_buf[..clen.min(cls_buf.len())]);

    let mut rect = RECT::default();
    let _ = GetWindowRect(hwnd, &mut rect);
    let mut pid: u32 = 0;
    GetWindowThreadProcessId(hwnd, Some(&mut pid));
    let fg = GetForegroundWindow();

    let out = &mut *(lparam.0 as *mut Vec<WindowInfo>);
    out.push(WindowInfo {
        hwnd: hwnd.0 as isize,
        title,
        class_name,
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
        pid,
        is_minimized: IsIconic(hwnd).as_bool(),
        is_maximized: IsZoomed(hwnd).as_bool(),
        is_foreground: fg.0 == hwnd.0,
    });
    BOOL(1)
}

pub fn list_windows() -> Vec<WindowInfo> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::LPARAM;
        use windows::Win32::UI::WindowsAndMessaging::EnumWindows;
        let mut out: Vec<WindowInfo> = Vec::new();
        let _ = EnumWindows(Some(enum_windows_cb), LPARAM(&mut out as *mut _ as isize));
        out
    }
    #[cfg(not(windows))]
    {
        Vec::new()
    }
}

pub fn focus_window(hwnd_val: isize) -> Result<bool, String> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::HWND;
        use windows::Win32::UI::WindowsAndMessaging::{
            IsIconic, IsWindow, SetForegroundWindow, ShowWindow, SW_RESTORE,
        };
        let hwnd = HWND(hwnd_val as *mut std::ffi::c_void);
        if !IsWindow(hwnd).as_bool() {
            return Err(format!("Invalid window handle: {hwnd_val}"));
        }
        if IsIconic(hwnd).as_bool() {
            let _ = ShowWindow(hwnd, SW_RESTORE);
        }
        Ok(SetForegroundWindow(hwnd).as_bool())
    }
    #[cfg(not(windows))]
    {
        let _ = hwnd_val;
        Err("non_windows_platform".to_string())
    }
}

pub fn manage_window(
    hwnd_val: isize,
    action: &str,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
) -> Result<bool, String> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
        use windows::Win32::UI::WindowsAndMessaging::{
            IsWindow, MoveWindow, PostMessageW, ShowWindow, SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE,
            WM_CLOSE,
        };
        let hwnd = HWND(hwnd_val as *mut std::ffi::c_void);
        if !IsWindow(hwnd).as_bool() {
            return Err(format!("Invalid window handle: {hwnd_val}"));
        }
        match action.trim().to_ascii_lowercase().as_str() {
            "minimize" => Ok(ShowWindow(hwnd, SW_MINIMIZE).as_bool()),
            "maximize" => Ok(ShowWindow(hwnd, SW_MAXIMIZE).as_bool()),
            "restore" => Ok(ShowWindow(hwnd, SW_RESTORE).as_bool()),
            "close" => Ok(PostMessageW(hwnd, WM_CLOSE, WPARAM(0), LPARAM(0)).is_ok()),
            "move_resize" => {
                if w <= 0 || h <= 0 {
                    return Err("move_resize requires positive width and height".to_string());
                }
                Ok(MoveWindow(hwnd, x, y, w, h, true).is_ok())
            }
            other => Err(format!("Unknown window action: {other}")),
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (hwnd_val, action, x, y, w, h);
        Err("non_windows_platform".to_string())
    }
}

#[cfg(windows)]
struct ClipboardGuard;

#[cfg(windows)]
impl Drop for ClipboardGuard {
    fn drop(&mut self) {
        unsafe {
            let _ = windows::Win32::System::DataExchange::CloseClipboard();
        }
    }
}

pub fn clipboard_get_text() -> Result<String, String> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::HGLOBAL;
        use windows::Win32::System::DataExchange::{GetClipboardData, OpenClipboard};
        use windows::Win32::System::Memory::{GlobalLock, GlobalUnlock};

        const CF_UNICODETEXT: u32 = 13;
        OpenClipboard(None).map_err(|e| format!("OpenClipboard: {e}"))?;
        let _guard = ClipboardGuard;

        let handle = match GetClipboardData(CF_UNICODETEXT) {
            Ok(h) => h,
            Err(_) => return Ok(String::new()),
        };
        let hglobal = HGLOBAL(handle.0);
        let ptr = GlobalLock(hglobal) as *const u16;
        if ptr.is_null() {
            return Ok(String::new());
        }
        let mut len = 0usize;
        // Safety cap: 4M UTF-16 code units (~8 MB) prevents runaway reads.
        while len < 4_000_000 && *ptr.add(len) != 0 {
            len += 1;
        }
        let text = String::from_utf16_lossy(std::slice::from_raw_parts(ptr, len));
        let _ = GlobalUnlock(hglobal);
        Ok(text)
    }
    #[cfg(not(windows))]
    {
        Err("non_windows_platform".to_string())
    }
}

pub fn clipboard_set_text(text: &str) -> Result<bool, String> {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::System::DataExchange::{
            EmptyClipboard, OpenClipboard, SetClipboardData,
        };
        use windows::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE};

        const CF_UNICODETEXT: u32 = 13;
        let wide: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
        let bytes = wide.len() * std::mem::size_of::<u16>();

        OpenClipboard(None).map_err(|e| format!("OpenClipboard: {e}"))?;
        let _guard = ClipboardGuard;
        EmptyClipboard().map_err(|e| format!("EmptyClipboard: {e}"))?;

        let hmem = GlobalAlloc(GMEM_MOVEABLE, bytes).map_err(|e| format!("GlobalAlloc: {e}"))?;
        let ptr = GlobalLock(hmem) as *mut u16;
        if ptr.is_null() {
            return Err("GlobalLock returned null".to_string());
        }
        std::ptr::copy_nonoverlapping(wide.as_ptr(), ptr, wide.len());
        let _ = GlobalUnlock(hmem);

        SetClipboardData(CF_UNICODETEXT, HANDLE(hmem.0))
            .map_err(|e| format!("SetClipboardData: {e}"))?;
        Ok(true)
    }
    #[cfg(not(windows))]
    {
        let _ = text;
        Err("non_windows_platform".to_string())
    }
}

/// Capture an arbitrary DPI-aware screen region `(x, y, w, h)` as tightly packed RGBA bytes.
pub fn capture_region_rgba(x: i32, y: i32, w: i32, h: i32) -> Result<Vec<u8>, String> {
    if w <= 0 || h <= 0 || w > 4096 || h > 4096 {
        return Err("Region dimensions must be in [1, 4096]".to_string());
    }
    #[cfg(windows)]
    {
        crate::input::ensure_dpi_aware();
        unsafe {
            use windows::Win32::Graphics::Gdi::{
                CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, GetDC, ReleaseDC,
                SelectObject, BitBlt, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
                SRCCOPY,
            };

            let screen_dc = GetDC(None);
            if screen_dc.is_invalid() {
                return Err("GetDC(NULL) failed".to_string());
            }
            let mem_dc = CreateCompatibleDC(screen_dc);
            if mem_dc.is_invalid() {
                ReleaseDC(None, screen_dc);
                return Err("CreateCompatibleDC failed".to_string());
            }

            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w,
                    biHeight: -h, // top-down
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            let mut bits: *mut std::ffi::c_void = std::ptr::null_mut();
            let hbmp = match CreateDIBSection(screen_dc, &bmi, DIB_RGB_COLORS, &mut bits, None, 0) {
                Ok(b) => b,
                Err(e) => {
                    let _ = DeleteDC(mem_dc);
                    ReleaseDC(None, screen_dc);
                    return Err(format!("CreateDIBSection: {e}"));
                }
            };
            if bits.is_null() {
                let _ = DeleteObject(hbmp);
                let _ = DeleteDC(mem_dc);
                ReleaseDC(None, screen_dc);
                return Err("CreateDIBSection returned null buffer".to_string());
            }

            let old = SelectObject(mem_dc, hbmp);
            let blt_ok = BitBlt(mem_dc, 0, 0, w, h, screen_dc, x, y, SRCCOPY).is_ok();
            let pixel_count = (w as usize) * (h as usize);
            let mut out = vec![0u8; pixel_count * 4];
            if blt_ok {
                let src = std::slice::from_raw_parts(bits as *const u8, pixel_count * 4);
                for i in 0..pixel_count {
                    let o = i * 4;
                    out[o] = src[o + 2]; // B -> R
                    out[o + 1] = src[o + 1];
                    out[o + 2] = src[o]; // R -> B
                    out[o + 3] = 255;
                }
            }

            SelectObject(mem_dc, old);
            let _ = DeleteObject(hbmp);
            let _ = DeleteDC(mem_dc);
            ReleaseDC(None, screen_dc);

            if !blt_ok {
                return Err("BitBlt failed (isolated desktop?)".to_string());
            }
            Ok(out)
        }
    }
    #[cfg(not(windows))]
    {
        let _ = (x, y);
        Err("non_windows_platform".to_string())
    }
}

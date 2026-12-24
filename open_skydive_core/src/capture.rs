//! Fixed-memory ping-pong 720p capture, luma diff gating, and TurboJPEG encoding.
//!
//! Hard Condition #4:
//! - 2x ping-pong RGBA buffers at 1280x720x4 (7,372,800 bytes ~= 7.04 MB total), overwritten in place.
//! - 2x pre-allocated JPEG scratch buffers (~90 KB each), reset with Vec::clear().

use std::time::Instant;

pub const DEFAULT_WIDTH: usize = 1280;
pub const DEFAULT_HEIGHT: usize = 720;
pub const JPEG_SCRATCH_BYTES: usize = 90 * 1024;

#[derive(Debug, Clone)]
pub struct EncodedFrame {
    pub frame_id: u64,
    pub diff: f32,
    pub jpeg: Vec<u8>,
    pub capture_ms: f64,
    pub encode_ms: f64,
}

#[derive(Debug, Clone, Copy)]
pub struct BufferStats {
    pub rgba_total_bytes: usize,
    pub jpeg_scratch_total_bytes: usize,
    pub frame_id: u64,
    pub last_diff: f32,
    pub active_slot: usize,
    pub width: usize,
    pub height: usize,
}

/// Compute mean absolute normalized luma difference [0.0, 1.0] between two RGBA frames.
pub fn luma_diff_rgba(prev: &[u8], curr: &[u8]) -> f32 {
    let len = prev.len().min(curr.len());
    if len < 4 {
        return 0.0;
    }
    let pixels = len / 4;
    // Fast integer approximation of Rec.601 luma: (77*R + 150*G + 29*B) >> 8
    let mut sum_abs: u64 = 0;
    let mut i = 0usize;
    while i + 3 < len {
        let ya = (77u32 * prev[i] as u32 + 150u32 * prev[i + 1] as u32 + 29u32 * prev[i + 2] as u32) >> 8;
        let yb = (77u32 * curr[i] as u32 + 150u32 * curr[i + 1] as u32 + 29u32 * curr[i + 2] as u32) >> 8;
        sum_abs += ya.abs_diff(yb) as u64;
        i += 4;
    }
    (sum_abs as f64 / (pixels as f64 * 255.0)) as f32
}

/// Extract a centered square RGBA patch from `src` (edge-clamped if near screen border).
pub fn extract_patch_rgba(
    src: &[u8],
    src_w: usize,
    src_h: usize,
    center_x: i32,
    center_y: i32,
    patch_size: usize,
) -> Vec<u8> {
    let mut out = vec![0u8; patch_size * patch_size * 4];
    if src.len() < src_w * src_h * 4 || src_w == 0 || src_h == 0 {
        return out;
    }
    let half = (patch_size as i32) / 2;
    let max_x = (src_w as i32) - 1;
    let max_y = (src_h as i32) - 1;
    for dy in 0..patch_size {
        let sy = (center_y - half + dy as i32).clamp(0, max_y) as usize;
        for dx in 0..patch_size {
            let sx = (center_x - half + dx as i32).clamp(0, max_x) as usize;
            let s_idx = (sy * src_w + sx) * 4;
            let d_idx = (dy * patch_size + dx) * 4;
            out[d_idx..d_idx + 4].copy_from_slice(&src[s_idx..s_idx + 4]);
        }
    }
    out
}

/// Downscale BGRA source frame to RGBA target buffer in place (fast slice-indexed nearest-neighbor).
fn downscale_bgra_to_rgba_in_place(
    src_bgra: &[u8],
    src_w: usize,
    src_h: usize,
    src_pitch: usize,
    dst_rgba: &mut [u8],
    dst_w: usize,
    dst_h: usize,
) {
    if src_w == 0 || src_h == 0 || dst_w == 0 || dst_h == 0 {
        return;
    }
    let x_lut: Vec<usize> = (0..dst_w).map(|dx| ((dx * src_w) / dst_w) * 4).collect();
    let dst_stride = dst_w * 4;
    let src_len = src_bgra.len();
    for dy in 0..dst_h {
        let sy = (dy * src_h) / dst_h;
        let row_base = sy * src_pitch;
        if row_base >= src_len {
            break;
        }
        let dst_row = &mut dst_rgba[dy * dst_stride..(dy + 1) * dst_stride];
        for (dx, &sx_off) in x_lut.iter().enumerate() {
            let s = row_base + sx_off;
            let d = dx * 4;
            if s + 3 < src_len {
                dst_row[d] = src_bgra[s + 2]; // R
                dst_row[d + 1] = src_bgra[s + 1]; // G
                dst_row[d + 2] = src_bgra[s]; // B
                dst_row[d + 3] = 255; // A
            }
        }
    }
}

/// Encode RGBA buffer into pre-allocated scratch Vec using TurboJPEG.
/// Always sizes the output slice to libjpeg-turbo's worst-case `compressed_buf_len`
/// before calling `compress_to_slice`, avoiding both buffer overruns AND
/// `compress_to_owned`/`tjFree` cross-CRT heap mismatches on Windows GNU builds.
fn encode_jpeg_turbo(
    rgba: &[u8],
    width: usize,
    height: usize,
    quality: i32,
    scratch: &mut Vec<u8>,
) -> Result<(), String> {
    let subsamp = turbojpeg::Subsamp::Sub2x2;
    let safe_len = turbojpeg::compressed_buf_len(width, height, subsamp)
        .map_err(|e| format!("turbojpeg compressed_buf_len: {e}"))?;
    let mut compressor = turbojpeg::Compressor::new().map_err(|e| format!("turbojpeg init: {e}"))?;
    compressor
        .set_quality(quality.clamp(1, 100))
        .map_err(|e| format!("turbojpeg quality: {e}"))?;
    compressor
        .set_subsamp(subsamp)
        .map_err(|e| format!("turbojpeg subsamp: {e}"))?;

    let image = turbojpeg::Image {
        pixels: rgba,
        width,
        pitch: width * 4,
        height,
        format: turbojpeg::PixelFormat::RGBA,
    };
    scratch.clear();
    scratch.resize(safe_len, 0);
    let written = compressor
        .compress_to_slice(image, scratch.as_mut_slice())
        .map_err(|e| format!("turbojpeg compress_to_slice: {e}"))?;
    scratch.truncate(written);
    Ok(())
}

#[cfg(windows)]
mod dxgi {
    use super::downscale_bgra_to_rgba_in_place;
    use windows::core::Interface;
    use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL_11_0};
    use windows::Win32::Graphics::Direct3D11::{
        D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D, D3D11_CPU_ACCESS_READ,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAPPED_SUBRESOURCE, D3D11_MAP_READ, D3D11_SDK_VERSION,
        D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
    };
    use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
    use windows::Win32::Graphics::Dxgi::{
        CreateDXGIFactory1, IDXGIFactory1, IDXGIOutput1, IDXGIOutputDuplication,
        DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO,
    };
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, GetDC, ReleaseDC,
        SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HBITMAP, HDC, SRCCOPY,
    };
    use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN};

    pub struct DxgiDuplicator {
        device: ID3D11Device,
        context: ID3D11DeviceContext,
        duplication: IDXGIOutputDuplication,
        staging: Option<ID3D11Texture2D>,
        src_w: usize,
        src_h: usize,
    }

    impl DxgiDuplicator {
        pub fn new() -> Result<Self, String> {
            unsafe {
                let factory: IDXGIFactory1 =
                    CreateDXGIFactory1().map_err(|e| format!("CreateDXGIFactory1: {e}"))?;
                let mut last_err = String::from("No DXGI output found");
                let mut adapter_idx = 0u32;

                while let Ok(adapter) = factory.EnumAdapters1(adapter_idx) {
                    adapter_idx += 1;
                    let mut output_idx = 0u32;
                    while let Ok(output) = adapter.EnumOutputs(output_idx) {
                        output_idx += 1;
                        let mut device: Option<ID3D11Device> = None;
                        let mut context: Option<ID3D11DeviceContext> = None;
                        let feature_levels = [D3D_FEATURE_LEVEL_11_0];
                        if let Err(e) = D3D11CreateDevice(
                            &adapter,
                            D3D_DRIVER_TYPE_UNKNOWN,
                            None,
                            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                            Some(&feature_levels),
                            D3D11_SDK_VERSION,
                            Some(&mut device),
                            None,
                            Some(&mut context),
                        ) {
                            last_err = format!("D3D11CreateDevice(adapter={}): {e}", adapter_idx - 1);
                            continue;
                        }
                        let (Some(device), Some(context)) = (device, context) else {
                            continue;
                        };
                        let output1: IDXGIOutput1 = match output.cast() {
                            Ok(o) => o,
                            Err(e) => {
                                last_err = format!("cast IDXGIOutput1: {e}");
                                continue;
                            }
                        };
                        match output1.DuplicateOutput(&device) {
                            Ok(duplication) => {
                                return Ok(Self {
                                    device,
                                    context,
                                    duplication,
                                    staging: None,
                                    src_w: 0,
                                    src_h: 0,
                                });
                            }
                            Err(e) => {
                                last_err = format!("DuplicateOutput(adapter={}): {e}", adapter_idx - 1);
                            }
                        }
                    }
                }
                Err(last_err)
            }
        }

        /// Capture desktop frame directly into `dst_rgba` (no full-frame heap allocation).
        /// Returns `Ok(true)` if a new frame was copied, `Ok(false)` on timeout.
        pub fn capture_into(
            &mut self,
            dst_rgba: &mut [u8],
            dst_w: usize,
            dst_h: usize,
            timeout_ms: u32,
        ) -> Result<bool, String> {
            unsafe {
                let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
                let mut resource = None;
                let hr = self
                    .duplication
                    .AcquireNextFrame(timeout_ms, &mut frame_info, &mut resource);
                if let Err(e) = hr {
                    if e.code() == DXGI_ERROR_WAIT_TIMEOUT {
                        return Ok(false);
                    }
                    if e.code() == DXGI_ERROR_ACCESS_LOST {
                        return Err("DXGI_ERROR_ACCESS_LOST".to_string());
                    }
                    return Err(format!("AcquireNextFrame: {e}"));
                }

                let res = match resource {
                    Some(r) => r,
                    None => {
                        let _ = self.duplication.ReleaseFrame();
                        return Ok(false);
                    }
                };

                let result = (|| -> Result<bool, String> {
                    let texture: ID3D11Texture2D = res.cast().map_err(|e| format!("cast texture: {e}"))?;
                    let mut desc = D3D11_TEXTURE2D_DESC::default();
                    texture.GetDesc(&mut desc);
                    let sw = desc.Width as usize;
                    let sh = desc.Height as usize;
                    if desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM {
                        return Err(format!("Unsupported DXGI format: {:?}", desc.Format));
                    }

                    if self.staging.is_none() || self.src_w != sw || self.src_h != sh {
                        let staging_desc = D3D11_TEXTURE2D_DESC {
                            Width: desc.Width,
                            Height: desc.Height,
                            MipLevels: 1,
                            ArraySize: 1,
                            Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                            SampleDesc: desc.SampleDesc,
                            Usage: D3D11_USAGE_STAGING,
                            BindFlags: 0,
                            CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
                            MiscFlags: 0,
                        };
                        let mut st = None;
                        self.device
                            .CreateTexture2D(&staging_desc, None, Some(&mut st))
                            .map_err(|e| format!("CreateTexture2D staging: {e}"))?;
                        self.staging = st;
                        self.src_w = sw;
                        self.src_h = sh;
                    }

                    let staging = self.staging.as_ref().ok_or("missing staging texture")?;
                    self.context.CopyResource(staging, &texture);

                    let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
                    self.context
                        .Map(staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))
                        .map_err(|e| format!("Map staging: {e}"))?;

                    if mapped.pData.is_null() {
                        self.context.Unmap(staging, 0);
                        return Err("DXGI Map returned null pData".to_string());
                    }
                    let total_bytes = (mapped.RowPitch as usize).saturating_mul(sh);
                    let src_slice = std::slice::from_raw_parts(mapped.pData as *const u8, total_bytes);
                    downscale_bgra_to_rgba_in_place(
                        src_slice,
                        sw,
                        sh,
                        mapped.RowPitch as usize,
                        dst_rgba,
                        dst_w,
                        dst_h,
                    );
                    self.context.Unmap(staging, 0);
                    Ok(true)
                })();

                let _ = self.duplication.ReleaseFrame();
                result
            }
        }
    }

    /// Reusable GDI BitBlt fallback for hybrid-GPU laptops where DXGI DuplicateOutput returns 0x887A0004.
    pub struct GdiCapturer {
        mem_dc: HDC,
        bitmap: HBITMAP,
        bits: *mut u8,
        src_w: usize,
        src_h: usize,
    }

    unsafe impl Send for GdiCapturer {}

    impl GdiCapturer {
        pub fn new() -> Result<Self, String> {
            unsafe {
                let w = GetSystemMetrics(SM_CXSCREEN).max(1) as usize;
                let h = GetSystemMetrics(SM_CYSCREEN).max(1) as usize;
                let screen_dc = GetDC(None);
                let mem_dc = CreateCompatibleDC(screen_dc);
                if mem_dc.is_invalid() {
                    let _ = ReleaseDC(None, screen_dc);
                    return Err("CreateCompatibleDC failed".to_string());
                }
                let bmi = BITMAPINFO {
                    bmiHeader: BITMAPINFOHEADER {
                        biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                        biWidth: w as i32,
                        biHeight: -(h as i32), // top-down DIB
                        biPlanes: 1,
                        biBitCount: 32,
                        biCompression: BI_RGB.0,
                        ..Default::default()
                    },
                    ..Default::default()
                };
                let mut bits: *mut std::ffi::c_void = std::ptr::null_mut();
                let bitmap = CreateDIBSection(screen_dc, &bmi, DIB_RGB_COLORS, &mut bits, None, 0)
                    .map_err(|e| {
                        let _ = DeleteDC(mem_dc);
                        let _ = ReleaseDC(None, screen_dc);
                        format!("CreateDIBSection: {e}")
                    })?;
                if bits.is_null() {
                    let _ = DeleteObject(bitmap);
                    let _ = DeleteDC(mem_dc);
                    let _ = ReleaseDC(None, screen_dc);
                    return Err("CreateDIBSection returned null buffer".to_string());
                }
                let _ = SelectObject(mem_dc, bitmap);
                let _ = ReleaseDC(None, screen_dc);
                Ok(Self {
                    mem_dc,
                    bitmap,
                    bits: bits as *mut u8,
                    src_w: w,
                    src_h: h,
                })
            }
        }

        pub fn capture_into(&mut self, dst_rgba: &mut [u8], dst_w: usize, dst_h: usize) -> Result<bool, String> {
            unsafe {
                let screen_dc = GetDC(None);
                let ok = BitBlt(
                    self.mem_dc,
                    0,
                    0,
                    self.src_w as i32,
                    self.src_h as i32,
                    screen_dc,
                    0,
                    0,
                    SRCCOPY,
                )
                .is_ok();
                let _ = ReleaseDC(None, screen_dc);
                if !ok {
                    return Err("BitBlt failed".to_string());
                }
                let pitch = self.src_w * 4;
                let src_slice = std::slice::from_raw_parts(self.bits, pitch * self.src_h);
                downscale_bgra_to_rgba_in_place(src_slice, self.src_w, self.src_h, pitch, dst_rgba, dst_w, dst_h);
                Ok(true)
            }
        }
    }

    impl Drop for GdiCapturer {
        fn drop(&mut self) {
            unsafe {
                if !self.bitmap.is_invalid() {
                    let _ = DeleteObject(self.bitmap);
                }
                if !self.mem_dc.is_invalid() {
                    let _ = DeleteDC(self.mem_dc);
                }
            }
        }
    }
}

pub struct CaptureEngine {
    width: usize,
    height: usize,
    jpeg_quality: i32,
    // 2x ping-pong RGBA buffers (~7.04 MB total at 1280x720x4), overwritten in place.
    rgba_buffers: [Vec<u8>; 2],
    // 2x pre-allocated JPEG scratch buffers (~90 KB each), reset via Vec::clear().
    jpeg_buffers: [Vec<u8>; 2],
    active_slot: usize,
    has_previous: bool,
    frame_id: u64,
    last_diff: f32,
    #[cfg(windows)]
    duplicator: Option<dxgi::DxgiDuplicator>,
    #[cfg(windows)]
    gdi_fallback: Option<dxgi::GdiCapturer>,
    #[cfg(windows)]
    dxgi_disabled: bool,
}

impl CaptureEngine {
    pub fn new(width: usize, height: usize, jpeg_quality: i32) -> Self {
        let frame_bytes = width * height * 4;
        // Size each JPEG scratch buffer once to libjpeg-turbo's worst-case output length so
        // compress_to_slice never overflows and never reallocates across frames.
        let safe_jpeg_cap = turbojpeg::compressed_buf_len(width, height, turbojpeg::Subsamp::Sub2x2)
            .unwrap_or(JPEG_SCRATCH_BYTES)
            .max(JPEG_SCRATCH_BYTES);
        Self {
            width,
            height,
            jpeg_quality: jpeg_quality.clamp(1, 100),
            rgba_buffers: [vec![0u8; frame_bytes], vec![0u8; frame_bytes]],
            jpeg_buffers: [
                Vec::with_capacity(safe_jpeg_cap),
                Vec::with_capacity(safe_jpeg_cap),
            ],
            active_slot: 0,
            has_previous: false,
            frame_id: 0,
            last_diff: 0.0,
            #[cfg(windows)]
            duplicator: None,
            #[cfg(windows)]
            gdi_fallback: None,
            #[cfg(windows)]
            dxgi_disabled: false,
        }
    }

    pub fn buffer_stats(&self) -> BufferStats {
        BufferStats {
            rgba_total_bytes: self.rgba_buffers[0].capacity() + self.rgba_buffers[1].capacity(),
            jpeg_scratch_total_bytes: self.jpeg_buffers[0].capacity() + self.jpeg_buffers[1].capacity(),
            frame_id: self.frame_id,
            last_diff: self.last_diff,
            active_slot: self.active_slot,
            width: self.width,
            height: self.height,
        }
    }

    /// Overwrite the inactive ping-pong buffer with `rgba`, run luma diff gate, and JPEG encode.
    pub fn process_rgba_frame(
        &mut self,
        rgba: &[u8],
        diff_threshold: f32,
        capture_ms: f64,
    ) -> Result<Option<EncodedFrame>, String> {
        let expected = self.width * self.height * 4;
        if rgba.len() != expected {
            return Err(format!("Expected {expected} RGBA bytes, got {}", rgba.len()));
        }
        let next_slot = 1 - self.active_slot;
        self.rgba_buffers[next_slot].copy_from_slice(rgba);
        self.finalize_slot(next_slot, diff_threshold, capture_ms)
    }

    /// Capture from Windows DXGI Desktop Duplication (with automatic GDI BitBlt fallback)
    /// directly into the inactive ping-pong buffer.
    pub fn capture_if_changed(
        &mut self,
        diff_threshold: f32,
        timeout_ms: u32,
    ) -> Result<Option<EncodedFrame>, String> {
        #[cfg(windows)]
        {
            let t0 = Instant::now();
            let next_slot = 1 - self.active_slot;
            let got = if !self.dxgi_disabled {
                if self.duplicator.is_none() {
                    match dxgi::DxgiDuplicator::new() {
                        Ok(dup) => self.duplicator = Some(dup),
                        Err(_) => self.dxgi_disabled = true,
                    }
                }
                if let Some(dup) = self.duplicator.as_mut() {
                    match dup.capture_into(&mut self.rgba_buffers[next_slot], self.width, self.height, timeout_ms) {
                        Ok(v) => v,
                        Err(msg) if msg == "DXGI_ERROR_ACCESS_LOST" => {
                            self.duplicator = None;
                            return Ok(None);
                        }
                        Err(_) => {
                            self.duplicator = None;
                            self.dxgi_disabled = true;
                            false
                        }
                    }
                } else {
                    false
                }
            } else {
                false
            };

            let got = if self.dxgi_disabled {
                if self.gdi_fallback.is_none() {
                    self.gdi_fallback = Some(dxgi::GdiCapturer::new()?);
                }
                if let Some(gdi) = self.gdi_fallback.as_mut() {
                    gdi.capture_into(&mut self.rgba_buffers[next_slot], self.width, self.height)?
                } else {
                    return Err("GDI capture fallback failed to initialize".to_string());
                }
            } else {
                got
            };

            if !got {
                return Ok(None);
            }
            let capture_ms = t0.elapsed().as_secs_f64() * 1000.0;
            self.finalize_slot(next_slot, diff_threshold, capture_ms)
        }
        #[cfg(not(windows))]
        {
            let _ = (diff_threshold, timeout_ms);
            Ok(None)
        }
    }

    fn finalize_slot(
        &mut self,
        next_slot: usize,
        diff_threshold: f32,
        capture_ms: f64,
    ) -> Result<Option<EncodedFrame>, String> {
        let diff = if self.has_previous {
            luma_diff_rgba(&self.rgba_buffers[self.active_slot], &self.rgba_buffers[next_slot])
        } else {
            1.0 // Always emit the first frame.
        };
        self.last_diff = diff;

        if self.has_previous && diff < diff_threshold {
            return Ok(None);
        }

        self.active_slot = next_slot;
        self.has_previous = true;
        self.frame_id += 1;

        let t_enc = Instant::now();
        let slot = self.active_slot;
        encode_jpeg_turbo(
            &self.rgba_buffers[slot],
            self.width,
            self.height,
            self.jpeg_quality,
            &mut self.jpeg_buffers[slot],
        )?;
        let encode_ms = t_enc.elapsed().as_secs_f64() * 1000.0;

        Ok(Some(EncodedFrame {
            frame_id: self.frame_id,
            diff,
            jpeg: self.jpeg_buffers[slot].clone(),
            capture_ms,
            encode_ms,
        }))
    }

    pub fn grab_patch(&self, center_x: i32, center_y: i32, patch_size: usize) -> Vec<u8> {
        extract_patch_rgba(
            &self.rgba_buffers[self.active_slot],
            self.width,
            self.height,
            center_x,
            center_y,
            patch_size,
        )
    }

    pub fn active_frame_view(&self) -> (&[u8], usize, usize) {
        (&self.rgba_buffers[self.active_slot], self.width, self.height)
    }
}

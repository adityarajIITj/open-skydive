//! PyO3 native extension exports for open-skydive (GIL released on heavy calls).

pub mod capture;
pub mod events;
pub mod input;
pub mod killswitch;
pub mod motion_vm;
pub mod uia;
pub mod uia_diff;
pub mod windows_mgr;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

#[pyclass(name = "EncodedFrame")]
#[derive(Clone)]
pub struct PyEncodedFrame {
    #[pyo3(get)]
    pub frame_id: u64,
    #[pyo3(get)]
    pub diff: f32,
    #[pyo3(get)]
    pub capture_ms: f64,
    #[pyo3(get)]
    pub encode_ms: f64,
    jpeg_data: Vec<u8>,
}

#[pymethods]
impl PyEncodedFrame {
    #[getter]
    fn jpeg_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, &self.jpeg_data)
    }
}

#[pyclass(name = "UiaHit")]
#[derive(Clone)]
pub struct PyUiaHit {
    #[pyo3(get)]
    pub center_x: i32,
    #[pyo3(get)]
    pub center_y: i32,
    #[pyo3(get)]
    pub left: i32,
    #[pyo3(get)]
    pub top: i32,
    #[pyo3(get)]
    pub right: i32,
    #[pyo3(get)]
    pub bottom: i32,
    #[pyo3(get)]
    pub name: String,
    #[pyo3(get)]
    pub control_type: String,
    #[pyo3(get)]
    pub elapsed_ms: f64,
}

#[pyclass(name = "ClickResult")]
#[derive(Clone)]
pub struct PyClickResult {
    #[pyo3(get)]
    pub executed: bool,
    #[pyo3(get)]
    pub dry_run: bool,
    #[pyo3(get)]
    pub x: i32,
    #[pyo3(get)]
    pub y: i32,
    #[pyo3(get)]
    pub drift: Option<f32>,
    #[pyo3(get)]
    pub inject_ms: f64,
    #[pyo3(get)]
    pub reason: String,
}

#[pyclass(name = "TypeResult")]
#[derive(Clone)]
pub struct PyTypeResult {
    #[pyo3(get)]
    pub executed: bool,
    #[pyo3(get)]
    pub dry_run: bool,
    #[pyo3(get)]
    pub chars_count: usize,
    #[pyo3(get)]
    pub inject_ms: f64,
    #[pyo3(get)]
    pub reason: String,
}

#[pyclass(name = "HotkeyResult")]
#[derive(Clone)]
pub struct PyHotkeyResult {
    #[pyo3(get)]
    pub executed: bool,
    #[pyo3(get)]
    pub dry_run: bool,
    #[pyo3(get)]
    pub keys_count: usize,
    #[pyo3(get)]
    pub inject_ms: f64,
    #[pyo3(get)]
    pub reason: String,
}

#[pyclass(name = "DragResult")]
#[derive(Clone)]
pub struct PyDragResult {
    #[pyo3(get)]
    pub executed: bool,
    #[pyo3(get)]
    pub dry_run: bool,
    #[pyo3(get)]
    pub points_count: usize,
    #[pyo3(get)]
    pub inject_ms: f64,
    #[pyo3(get)]
    pub reason: String,
}

#[pyclass(name = "OsEvent")]
#[derive(Clone)]
pub struct PyOsEvent {
    #[pyo3(get)]
    pub seq: u64,
    #[pyo3(get)]
    pub kind: String,
    #[pyo3(get)]
    pub hwnd: isize,
    #[pyo3(get)]
    pub title: String,
    #[pyo3(get)]
    pub class_name: String,
    #[pyo3(get)]
    pub timestamp_ms: u64,
}

#[pyclass(name = "WindowInfo")]
#[derive(Clone)]
pub struct PyWindowInfo {
    #[pyo3(get)]
    pub hwnd: isize,
    #[pyo3(get)]
    pub title: String,
    #[pyo3(get)]
    pub class_name: String,
    #[pyo3(get)]
    pub left: i32,
    #[pyo3(get)]
    pub top: i32,
    #[pyo3(get)]
    pub right: i32,
    #[pyo3(get)]
    pub bottom: i32,
    #[pyo3(get)]
    pub pid: u32,
    #[pyo3(get)]
    pub is_minimized: bool,
    #[pyo3(get)]
    pub is_maximized: bool,
    #[pyo3(get)]
    pub is_foreground: bool,
}

#[pyclass(name = "UiaNode")]
#[derive(Clone)]
pub struct PyUiaNode {
    #[pyo3(get)]
    pub id: u32,
    #[pyo3(get)]
    pub automation_id: String,
    #[pyo3(get)]
    pub name: String,
    #[pyo3(get)]
    pub control_type: String,
    #[pyo3(get)]
    pub parent_name: String,
    #[pyo3(get)]
    pub left: i32,
    #[pyo3(get)]
    pub top: i32,
    #[pyo3(get)]
    pub right: i32,
    #[pyo3(get)]
    pub bottom: i32,
    #[pyo3(get)]
    pub is_enabled: bool,
    #[pyo3(get)]
    pub is_offscreen: bool,
    #[pyo3(get)]
    pub fingerprint: String,
}

impl From<uia_diff::UiaNode> for PyUiaNode {
    fn from(n: uia_diff::UiaNode) -> Self {
        Self {
            id: n.id,
            automation_id: n.automation_id,
            name: n.name,
            control_type: n.control_type,
            parent_name: n.parent_name,
            left: n.left,
            top: n.top,
            right: n.right,
            bottom: n.bottom,
            is_enabled: n.is_enabled,
            is_offscreen: n.is_offscreen,
            fingerprint: n.fingerprint,
        }
    }
}

#[pyclass(name = "UiaDiffResult")]
#[derive(Clone)]
pub struct PyUiaDiffResult {
    #[pyo3(get)]
    pub window_title: String,
    #[pyo3(get)]
    pub window_changed: bool,
    #[pyo3(get)]
    pub added: Vec<PyUiaNode>,
    #[pyo3(get)]
    pub removed: Vec<PyUiaNode>,
    #[pyo3(get)]
    pub changed_count: usize,
    #[pyo3(get)]
    pub unchanged_count: usize,
    #[pyo3(get)]
    pub compact_text: String,
    #[pyo3(get)]
    pub elapsed_ms: f64,
}

#[pyclass(name = "MotionResult")]
#[derive(Clone)]
pub struct PyMotionResult {
    #[pyo3(get)]
    pub executed: bool,
    #[pyo3(get)]
    pub dry_run: bool,
    #[pyo3(get)]
    pub ops_run: usize,
    #[pyo3(get)]
    pub ops_total: usize,
    #[pyo3(get)]
    pub elapsed_ms: f64,
    #[pyo3(get)]
    pub status: String,
}

#[pyclass(name = "OsEventWatcher")]
pub struct PyOsEventWatcher {
    inner: events::OsEventWatcher,
}

#[pymethods]
impl PyOsEventWatcher {
    #[new]
    fn new() -> PyResult<Self> {
        Ok(Self {
            inner: events::OsEventWatcher::start().map_err(PyRuntimeError::new_err)?,
        })
    }

    #[pyo3(signature = (max_count = 32))]
    fn poll(&self, max_count: usize) -> Vec<PyOsEvent> {
        self.inner
            .poll(max_count)
            .into_iter()
            .map(|e| PyOsEvent {
                seq: e.seq,
                kind: e.kind,
                hwnd: e.hwnd,
                title: e.title,
                class_name: e.class_name,
                timestamp_ms: e.timestamp_ms,
            })
            .collect()
    }

    fn clear(&self) {
        self.inner.clear();
    }

    fn stop(&mut self) {
        self.inner.stop();
    }
}

#[pyclass(name = "HumanYieldMonitor")]
pub struct PyHumanYieldMonitor {
    inner: events::HumanYieldMonitor,
}

#[pymethods]
impl PyHumanYieldMonitor {
    #[new]
    #[pyo3(signature = (move_threshold_px = 18, grace_ms = 120))]
    fn new(move_threshold_px: i32, grace_ms: u64) -> PyResult<Self> {
        Ok(Self {
            inner: events::HumanYieldMonitor::start(move_threshold_px, grace_ms)
                .map_err(PyRuntimeError::new_err)?,
        })
    }

    fn is_yielded(&self) -> bool {
        self.inner.is_yielded()
    }

    fn reset(&self) {
        self.inner.reset();
    }

    fn stop(&mut self) {
        self.inner.stop();
    }
}

#[pyclass(name = "UiaDiffEngine")]
pub struct PyUiaDiffEngine {
    inner: uia_diff::UiaDiffEngine,
}

#[pymethods]
impl PyUiaDiffEngine {
    #[new]
    fn new() -> Self {
        Self {
            inner: uia_diff::UiaDiffEngine::new(),
        }
    }

    #[pyo3(signature = (hwnd = None, max_nodes = 160))]
    fn capture_and_diff(&mut self, py: Python<'_>, hwnd: Option<isize>, max_nodes: usize) -> PyResult<PyUiaDiffResult> {
        let res = py
            .detach(|| self.inner.capture_and_diff(hwnd, max_nodes))
            .map_err(PyRuntimeError::new_err)?;
        let compact_text = uia_diff::format_diff_compact(&res);
        Ok(PyUiaDiffResult {
            window_title: res.window_title,
            window_changed: res.window_changed,
            added: res.added.into_iter().map(PyUiaNode::from).collect(),
            removed: res.removed.into_iter().map(PyUiaNode::from).collect(),
            changed_count: res.changed.len(),
            unchanged_count: res.unchanged_count,
            compact_text,
            elapsed_ms: res.elapsed_ms,
        })
    }

    fn reset(&mut self) {
        self.inner.reset();
    }
}

#[pyclass(name = "CaptureEngine", unsendable)]
pub struct PyCaptureEngine {
    inner: capture::CaptureEngine,
}

#[pymethods]
impl PyCaptureEngine {
    #[new]
    #[pyo3(signature = (width = 1280, height = 720, jpeg_quality = 72))]
    fn new(width: usize, height: usize, jpeg_quality: i32) -> Self {
        Self {
            inner: capture::CaptureEngine::new(width, height, jpeg_quality),
        }
    }

    #[pyo3(signature = (diff_threshold = 0.015, timeout_ms = 16))]
    fn capture_if_changed(
        &mut self,
        py: Python<'_>,
        diff_threshold: f32,
        timeout_ms: u32,
    ) -> PyResult<Option<PyEncodedFrame>> {
        let res = py.detach(|| self.inner.capture_if_changed(diff_threshold, timeout_ms));
        match res {
            Ok(Some(f)) => Ok(Some(PyEncodedFrame {
                frame_id: f.frame_id,
                diff: f.diff,
                capture_ms: f.capture_ms,
                encode_ms: f.encode_ms,
                jpeg_data: f.jpeg,
            })),
            Ok(None) => Ok(None),
            Err(e) => Err(PyRuntimeError::new_err(e)),
        }
    }

    #[pyo3(signature = (rgba, diff_threshold = 0.015, capture_ms = 0.0))]
    fn process_rgba_frame(
        &mut self,
        py: Python<'_>,
        rgba: &[u8],
        diff_threshold: f32,
        capture_ms: f64,
    ) -> PyResult<Option<PyEncodedFrame>> {
        let res = py.detach(|| self.inner.process_rgba_frame(rgba, diff_threshold, capture_ms));
        match res {
            Ok(Some(f)) => Ok(Some(PyEncodedFrame {
                frame_id: f.frame_id,
                diff: f.diff,
                capture_ms: f.capture_ms,
                encode_ms: f.encode_ms,
                jpeg_data: f.jpeg,
            })),
            Ok(None) => Ok(None),
            Err(e) => Err(PyRuntimeError::new_err(e)),
        }
    }

    fn grab_patch<'py>(
        &self,
        py: Python<'py>,
        center_x: i32,
        center_y: i32,
        patch_size: usize,
    ) -> Bound<'py, PyBytes> {
        let (buf, w, h) = self.inner.active_frame_view();
        let bytes = py.detach(|| capture::extract_patch_rgba(buf, w, h, center_x, center_y, patch_size));
        PyBytes::new(py, &bytes)
    }

    fn buffer_stats(&self) -> (usize, usize, u64, f32, usize, usize, usize) {
        let s = self.inner.buffer_stats();
        (
            s.rgba_total_bytes,
            s.jpeg_scratch_total_bytes,
            s.frame_id,
            s.last_diff,
            s.active_slot,
            s.width,
            s.height,
        )
    }
}

#[pyclass(name = "KillSwitch")]
pub struct PyKillSwitch {
    inner: killswitch::KillSwitch,
}

#[pymethods]
impl PyKillSwitch {
    #[new]
    #[pyo3(signature = (double_tap_esc = true))]
    fn new(double_tap_esc: bool) -> PyResult<Self> {
        let inner = killswitch::KillSwitch::start(double_tap_esc)
            .map_err(PyRuntimeError::new_err)?;
        Ok(Self { inner })
    }

    fn is_aborted(&self) -> bool {
        self.inner.is_aborted()
    }

    fn pending_cleared_count(&self) -> u64 {
        self.inner.pending_cleared_count()
    }

    fn trigger_abort(&self, py: Python<'_>) -> f64 {
        py.detach(|| self.inner.trigger_abort())
    }

    fn reset(&self) {
        self.inner.reset();
    }

    fn stop(&mut self, py: Python<'_>) {
        py.detach(|| self.inner.stop());
    }
}

#[pyfunction]
fn ensure_dpi_aware() -> bool {
    input::ensure_dpi_aware()
}

#[pyfunction]
fn release_modifiers(py: Python<'_>) -> PyResult<()> {
    py.detach(input::release_modifiers)
        .map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn patch_drift_rgba(py: Python<'_>, expected: &[u8], current: &[u8]) -> f32 {
    py.detach(|| input::patch_drift_rgba(expected, current))
}

#[pyfunction]
fn uia_hit_test(py: Python<'_>, x: i32, y: i32) -> PyResult<Option<PyUiaHit>> {
    let res = py.detach(|| uia::hit_test(x, y));
    match res {
        Ok(Some(h)) => Ok(Some(PyUiaHit {
            center_x: h.center_x,
            center_y: h.center_y,
            left: h.left,
            top: h.top,
            right: h.right,
            bottom: h.bottom,
            name: h.name,
            control_type: h.control_type,
            elapsed_ms: h.elapsed_ms,
        })),
        Ok(None) => Ok(None),
        Err(e) => Err(PyRuntimeError::new_err(e)),
    }
}

#[pyfunction]
#[pyo3(signature = (
    x,
    y,
    button = "left",
    double = false,
    expected_patch = None,
    current_patch = None,
    drift_threshold = 0.04,
    dry_run = true,
    aborted = false
))]
#[allow(clippy::too_many_arguments)]
fn send_click(
    py: Python<'_>,
    x: i32,
    y: i32,
    button: &str,
    double: bool,
    expected_patch: Option<&[u8]>,
    current_patch: Option<&[u8]>,
    drift_threshold: f32,
    dry_run: bool,
    aborted: bool,
) -> PyClickResult {
    let res = py.detach(|| {
        input::send_click(
            x,
            y,
            button,
            double,
            expected_patch,
            current_patch,
            drift_threshold,
            dry_run,
            aborted,
        )
    });
    PyClickResult {
        executed: res.executed,
        dry_run: res.dry_run,
        x: res.x,
        y: res.y,
        drift: res.drift,
        inject_ms: res.inject_ms,
        reason: res.reason,
    }
}

#[pyfunction]
#[pyo3(signature = (text, dry_run = true, aborted = false))]
fn type_text(py: Python<'_>, text: &str, dry_run: bool, aborted: bool) -> PyTypeResult {
    let res = py.detach(|| input::type_text(text, dry_run, aborted));
    PyTypeResult {
        executed: res.executed,
        dry_run: res.dry_run,
        chars_count: res.chars_count,
        inject_ms: res.inject_ms,
        reason: res.reason,
    }
}

#[pyfunction]
#[pyo3(signature = (keys, dry_run = true, aborted = false))]
fn press_hotkey(py: Python<'_>, keys: Vec<String>, dry_run: bool, aborted: bool) -> PyHotkeyResult {
    let res = py.detach(|| input::press_hotkey(&keys, dry_run, aborted));
    PyHotkeyResult {
        executed: res.executed,
        dry_run: res.dry_run,
        keys_count: res.keys_count,
        inject_ms: res.inject_ms,
        reason: res.reason,
    }
}

#[pyfunction]
fn screen_size() -> (i32, i32) {
    input::screen_size()
}

#[pyfunction]
#[pyo3(signature = (points, button = "left", step_delay_ms = 8, dry_run = true, aborted = false))]
fn drag_path(
    py: Python<'_>,
    points: Vec<(i32, i32)>,
    button: &str,
    step_delay_ms: u64,
    dry_run: bool,
    aborted: bool,
) -> PyDragResult {
    let res = py.detach(|| input::drag_path(&points, button, step_delay_ms, dry_run, aborted));
    PyDragResult {
        executed: res.executed,
        dry_run: res.dry_run,
        points_count: res.points_count,
        inject_ms: res.inject_ms,
        reason: res.reason,
    }
}

#[pyfunction]
#[pyo3(signature = (x, y, duration_ms = 250))]
fn show_dry_run_crosshair(py: Python<'_>, x: i32, y: i32, duration_ms: u64) -> PyResult<bool> {
    py.detach(|| input::show_dry_run_crosshair(x, y, duration_ms))
        .map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn list_windows() -> Vec<PyWindowInfo> {
    windows_mgr::list_windows()
        .into_iter()
        .map(|w| PyWindowInfo {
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

#[pyfunction]
fn focus_window(hwnd: isize) -> PyResult<bool> {
    windows_mgr::focus_window(hwnd).map_err(PyRuntimeError::new_err)
}

#[pyfunction]
#[pyo3(signature = (hwnd, action, x = 0, y = 0, w = 0, h = 0))]
fn manage_window(hwnd: isize, action: &str, x: i32, y: i32, w: i32, h: i32) -> PyResult<bool> {
    windows_mgr::manage_window(hwnd, action, x, y, w, h).map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn clipboard_get_text() -> PyResult<String> {
    windows_mgr::clipboard_get_text().map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn clipboard_set_text(text: &str) -> PyResult<bool> {
    windows_mgr::clipboard_set_text(text).map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn capture_region_rgba<'py>(
    py: Python<'py>,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
) -> PyResult<Bound<'py, PyBytes>> {
    let data = py
        .detach(|| windows_mgr::capture_region_rgba(x, y, w, h))
        .map_err(PyRuntimeError::new_err)?;
    Ok(PyBytes::new(py, &data))
}

#[pyfunction]
#[pyo3(signature = (p0, p1, p2, p3, steps = 24))]
fn sample_bezier(
    p0: (f64, f64),
    p1: (f64, f64),
    p2: (f64, f64),
    p3: (f64, f64),
    steps: usize,
) -> Vec<(i32, i32)> {
    motion_vm::sample_cubic_bezier(p0, p1, p2, p3, steps)
}

#[pyfunction]
#[pyo3(signature = (cx, cy, rx, ry, start_deg = 0.0, end_deg = 360.0, steps = 48))]
fn sample_arc(
    cx: f64,
    cy: f64,
    rx: f64,
    ry: f64,
    start_deg: f64,
    end_deg: f64,
    steps: usize,
) -> Vec<(i32, i32)> {
    motion_vm::sample_arc(cx, cy, rx, ry, start_deg, end_deg, steps)
}

fn parse_motion_op(obj: &Bound<'_, pyo3::types::PyDict>) -> PyResult<motion_vm::MotionOp> {
    let kind: String = obj
        .get_item("op")?
        .ok_or_else(|| PyRuntimeError::new_err("MotionOp missing 'op' key"))?
        .extract()?;
    match kind.as_str() {
        "move_to" => Ok(motion_vm::MotionOp::MoveTo {
            x: obj.get_item("x")?.ok_or_else(|| PyRuntimeError::new_err("move_to missing x"))?.extract()?,
            y: obj.get_item("y")?.ok_or_else(|| PyRuntimeError::new_err("move_to missing y"))?.extract()?,
            duration_ms: obj.get_item("duration_ms")?.map(|v| v.extract().unwrap_or(0)).unwrap_or(0),
        }),
        "click" => Ok(motion_vm::MotionOp::Click {
            x: obj.get_item("x")?.ok_or_else(|| PyRuntimeError::new_err("click missing x"))?.extract()?,
            y: obj.get_item("y")?.ok_or_else(|| PyRuntimeError::new_err("click missing y"))?.extract()?,
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
            clicks: obj.get_item("clicks")?.map(|v| v.extract().unwrap_or(1)).unwrap_or(1),
            mods: obj.get_item("mods")?.map(|v| v.extract().unwrap_or_default()).unwrap_or_default(),
        }),
        "mouse_down" => Ok(motion_vm::MotionOp::MouseDown {
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
        }),
        "mouse_up" => Ok(motion_vm::MotionOp::MouseUp {
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
        }),
        "scroll" => Ok(motion_vm::MotionOp::Scroll {
            x: obj.get_item("x")?.ok_or_else(|| PyRuntimeError::new_err("scroll missing x"))?.extract()?,
            y: obj.get_item("y")?.ok_or_else(|| PyRuntimeError::new_err("scroll missing y"))?.extract()?,
            delta_x: obj.get_item("delta_x")?.map(|v| v.extract().unwrap_or(0)).unwrap_or(0),
            delta_y: obj.get_item("delta_y")?.map(|v| v.extract().unwrap_or(0)).unwrap_or(0),
        }),
        "bezier" => Ok(motion_vm::MotionOp::Bezier {
            p0: obj.get_item("p0")?.ok_or_else(|| PyRuntimeError::new_err("bezier missing p0"))?.extract()?,
            p1: obj.get_item("p1")?.ok_or_else(|| PyRuntimeError::new_err("bezier missing p1"))?.extract()?,
            p2: obj.get_item("p2")?.ok_or_else(|| PyRuntimeError::new_err("bezier missing p2"))?.extract()?,
            p3: obj.get_item("p3")?.ok_or_else(|| PyRuntimeError::new_err("bezier missing p3"))?.extract()?,
            steps: obj.get_item("steps")?.map(|v| v.extract().unwrap_or(24)).unwrap_or(24),
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
            step_delay_ms: obj.get_item("step_delay_ms")?.map(|v| v.extract().unwrap_or(4)).unwrap_or(4),
        }),
        "arc" => Ok(motion_vm::MotionOp::Arc {
            cx: obj.get_item("cx")?.ok_or_else(|| PyRuntimeError::new_err("arc missing cx"))?.extract()?,
            cy: obj.get_item("cy")?.ok_or_else(|| PyRuntimeError::new_err("arc missing cy"))?.extract()?,
            rx: obj.get_item("rx")?.ok_or_else(|| PyRuntimeError::new_err("arc missing rx"))?.extract()?,
            ry: obj.get_item("ry")?.ok_or_else(|| PyRuntimeError::new_err("arc missing ry"))?.extract()?,
            start_deg: obj.get_item("start_deg")?.map(|v| v.extract().unwrap_or(0.0)).unwrap_or(0.0),
            end_deg: obj.get_item("end_deg")?.map(|v| v.extract().unwrap_or(360.0)).unwrap_or(360.0),
            steps: obj.get_item("steps")?.map(|v| v.extract().unwrap_or(48)).unwrap_or(48),
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
            step_delay_ms: obj.get_item("step_delay_ms")?.map(|v| v.extract().unwrap_or(4)).unwrap_or(4),
        }),
        "polyline" => Ok(motion_vm::MotionOp::Polyline {
            points: obj.get_item("points")?.ok_or_else(|| PyRuntimeError::new_err("polyline missing points"))?.extract()?,
            button: obj.get_item("button")?.map(|v| v.extract().unwrap_or_else(|_| "left".to_string())).unwrap_or_else(|| "left".to_string()),
            step_delay_ms: obj.get_item("step_delay_ms")?.map(|v| v.extract().unwrap_or(4)).unwrap_or(4),
        }),
        "type_burst" => Ok(motion_vm::MotionOp::TypeBurst {
            text: obj.get_item("text")?.ok_or_else(|| PyRuntimeError::new_err("type_burst missing text"))?.extract()?,
        }),
        "hotkey" => Ok(motion_vm::MotionOp::Hotkey {
            keys: obj.get_item("keys")?.ok_or_else(|| PyRuntimeError::new_err("hotkey missing keys"))?.extract()?,
        }),
        "sleep" => Ok(motion_vm::MotionOp::Sleep {
            ms: obj.get_item("ms")?.ok_or_else(|| PyRuntimeError::new_err("sleep missing ms"))?.extract()?,
        }),
        other => Err(PyRuntimeError::new_err(format!("Unknown motion op: {other}"))),
    }
}

#[pyfunction]
#[pyo3(signature = (ops, dry_run = true, aborted = false))]
fn run_motion_program(
    py: Python<'_>,
    ops: Vec<Bound<'_, pyo3::types::PyDict>>,
    dry_run: bool,
    aborted: bool,
) -> PyResult<PyMotionResult> {
    let mut parsed = Vec::with_capacity(ops.len());
    for d in &ops {
        parsed.push(parse_motion_op(d)?);
    }
    let res = py.detach(|| motion_vm::execute_motion_program(&parsed, dry_run, aborted));
    Ok(PyMotionResult {
        executed: res.executed,
        dry_run: res.dry_run,
        ops_run: res.ops_run,
        ops_total: res.ops_total,
        elapsed_ms: res.elapsed_ms,
        status: res.status,
    })
}

#[pyfunction]
fn is_yielded() -> bool {
    killswitch::global_is_yielded()
}

#[pyfunction]
fn set_yielded(val: bool) {
    killswitch::set_global_yielded(val);
}

#[pymodule]
fn open_skydive_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyEncodedFrame>()?;
    m.add_class::<PyUiaHit>()?;
    m.add_class::<PyClickResult>()?;
    m.add_class::<PyTypeResult>()?;
    m.add_class::<PyHotkeyResult>()?;
    m.add_class::<PyDragResult>()?;
    m.add_class::<PyOsEvent>()?;
    m.add_class::<PyWindowInfo>()?;
    m.add_class::<PyUiaNode>()?;
    m.add_class::<PyUiaDiffResult>()?;
    m.add_class::<PyMotionResult>()?;
    m.add_class::<PyOsEventWatcher>()?;
    m.add_class::<PyHumanYieldMonitor>()?;
    m.add_class::<PyUiaDiffEngine>()?;
    m.add_class::<PyCaptureEngine>()?;
    m.add_class::<PyKillSwitch>()?;
    m.add_function(wrap_pyfunction!(ensure_dpi_aware, m)?)?;
    m.add_function(wrap_pyfunction!(release_modifiers, m)?)?;
    m.add_function(wrap_pyfunction!(patch_drift_rgba, m)?)?;
    m.add_function(wrap_pyfunction!(uia_hit_test, m)?)?;
    m.add_function(wrap_pyfunction!(screen_size, m)?)?;
    m.add_function(wrap_pyfunction!(send_click, m)?)?;
    m.add_function(wrap_pyfunction!(type_text, m)?)?;
    m.add_function(wrap_pyfunction!(press_hotkey, m)?)?;
    m.add_function(wrap_pyfunction!(drag_path, m)?)?;
    m.add_function(wrap_pyfunction!(show_dry_run_crosshair, m)?)?;
    m.add_function(wrap_pyfunction!(list_windows, m)?)?;
    m.add_function(wrap_pyfunction!(focus_window, m)?)?;
    m.add_function(wrap_pyfunction!(manage_window, m)?)?;
    m.add_function(wrap_pyfunction!(clipboard_get_text, m)?)?;
    m.add_function(wrap_pyfunction!(clipboard_set_text, m)?)?;
    m.add_function(wrap_pyfunction!(capture_region_rgba, m)?)?;
    m.add_function(wrap_pyfunction!(sample_bezier, m)?)?;
    m.add_function(wrap_pyfunction!(sample_arc, m)?)?;
    m.add_function(wrap_pyfunction!(run_motion_program, m)?)?;
    m.add_function(wrap_pyfunction!(is_yielded, m)?)?;
    m.add_function(wrap_pyfunction!(set_yielded, m)?)?;
    Ok(())
}

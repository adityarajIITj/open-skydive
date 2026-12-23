//! PyO3 native extension exports for open-skydive (GIL released on heavy calls).

pub mod capture;
pub mod input;
pub mod killswitch;
pub mod uia;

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

#[pymodule]
fn open_skydive_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyEncodedFrame>()?;
    m.add_class::<PyUiaHit>()?;
    m.add_class::<PyClickResult>()?;
    m.add_class::<PyTypeResult>()?;
    m.add_class::<PyHotkeyResult>()?;
    m.add_class::<PyDragResult>()?;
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
    Ok(())
}

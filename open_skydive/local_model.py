"""Local Tier-2 grounding model manager & stateless ONNX inference worker.

Uses `onnx-community/OmniParser-v2.0_icon_detect` (YOLO11-m icon/UI detector exported to ONNX)
because it fits cleanly in 4 GB VRAM (GTX 1650 class) and tight system RAM budgets while
meeting the 150 ms single-pass timeout budget.

Hard Condition #8:
- Runs ONE stateless forward pass on a 256x256 crop around Gemini's rough (x, y) anchor.
- Zero chat history or retries inside the local worker.
- Weights are cached outside the git repo under %LOCALAPPDATA%\\open-skydive\\models\\.
"""

from __future__ import annotations

import argparse
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from open_skydive.anchor_snap import LocalSnapPrediction

DEFAULT_REPO_ID = "onnx-community/OmniParser-v2.0_icon_detect"
DEFAULT_FILENAME = "onnx/model.onnx"
DEFAULT_MODEL_SLUG = "omniparser-v2-icon-detect"


@dataclass(frozen=True, slots=True)
class LocalModelSpec:
    slug: str = DEFAULT_MODEL_SLUG
    repo_id: str = DEFAULT_REPO_ID
    filename: str = DEFAULT_FILENAME
    input_size: int = 640
    license_name: str = "AGPL-3.0"


DEFAULT_SPEC = LocalModelSpec()


def default_models_root() -> Path:
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "open-skydive" / "models"
    return Path.home() / ".cache" / "open-skydive" / "models"


def model_dir(spec: LocalModelSpec = DEFAULT_SPEC) -> Path:
    return default_models_root() / spec.slug


def model_path(spec: LocalModelSpec = DEFAULT_SPEC) -> Path:
    return model_dir(spec) / Path(spec.filename).name


def is_installed(spec: LocalModelSpec = DEFAULT_SPEC) -> bool:
    p = model_path(spec)
    return p.is_file() and p.stat().st_size > 1024


def install_model(spec: LocalModelSpec = DEFAULT_SPEC, *, force: bool = False) -> Path:
    """Download the ONNX model weights into %LOCALAPPDATA%\\open-skydive\\models\\."""
    target_dir = model_dir(spec)
    target_path = model_path(spec)
    if target_path.is_file() and target_path.stat().st_size > 1024 and not force:
        return target_path

    from huggingface_hub import hf_hub_download

    target_dir.mkdir(parents=True, exist_ok=True)
    downloaded = Path(
        hf_hub_download(
            repo_id=spec.repo_id,
            filename=spec.filename,
            force_download=force,
        )
    )
    shutil.copy2(downloaded, target_path)
    return target_path


def remove_model(spec: LocalModelSpec = DEFAULT_SPEC) -> bool:
    """Delete the cached model directory. Returns True if anything was removed."""
    d = model_dir(spec)
    if d.exists():
        shutil.rmtree(d)
        return True
    return False


def model_status(spec: LocalModelSpec = DEFAULT_SPEC) -> dict[str, Any]:
    p = model_path(spec)
    installed = is_installed(spec)
    return {
        "slug": spec.slug,
        "repo_id": spec.repo_id,
        "license": spec.license_name,
        "path": str(p),
        "installed": installed,
        "size_mb": round(p.stat().st_size / (1024 * 1024), 2) if installed else 0.0,
    }


def decode_yolo_candidates(
    raw_output: Any,
    *,
    input_size: int,
    crop_w: int,
    crop_h: int,
    min_score: float = 0.05,
) -> list[tuple[float, float, float]]:
    """Decode common YOLO ONNX output shapes into (cx, cy, confidence) in crop pixels."""
    import numpy as np

    arr = np.asarray(raw_output, dtype=np.float32)
    if arr.ndim == 3 and arr.shape[0] == 1:
        arr = arr[0]
    if arr.ndim != 2:
        return []

    # Case 1: end-to-end NMS output [N, 6] => [x1, y1, x2, y2, score, class_id]
    if arr.shape[1] == 6 and arr.shape[0] <= 1000:
        sx = crop_w / float(input_size)
        sy = crop_h / float(input_size)
        out: list[tuple[float, float, float]] = []
        for row in arr:
            score = float(row[4])
            if score < min_score:
                continue
            cx = ((float(row[0]) + float(row[2])) * 0.5) * sx
            cy = ((float(row[1]) + float(row[3])) * 0.5) * sy
            out.append((cx, cy, score))
        return out

    # Case 2: raw YOLOv8/v11 output [4+C, N] (transpose to [N, 4+C])
    if (arr.shape[0] < arr.shape[1] and arr.shape[0] <= 128) or (arr.shape[0] == 5 and arr.shape[1] != 5):
        arr = arr.T

    if arr.shape[1] < 5:
        return []

    boxes_xywh = arr[:, :4]
    scores_mat = arr[:, 4:]
    scores = scores_mat.max(axis=1) if scores_mat.shape[1] > 1 else scores_mat[:, 0]
    keep = np.flatnonzero(scores >= min_score)
    if keep.size == 0:
        return []

    # Detect normalized [0, 1] vs pixel [0, input_size] coords.
    max_coord = float(boxes_xywh[keep].max())
    if max_coord <= 1.5:
        sx = float(crop_w)
        sy = float(crop_h)
    else:
        sx = crop_w / float(input_size)
        sy = crop_h / float(input_size)

    return [
        (float(boxes_xywh[i, 0]) * sx, float(boxes_xywh[i, 1]) * sy, float(scores[i]))
        for i in keep
    ]


class OmniParserIconGrounder:
    """Stateless single-pass local grounder backed by OmniParser-v2.0 icon_detect ONNX."""

    def __init__(
        self,
        spec: LocalModelSpec = DEFAULT_SPEC,
        *,
        onnx_path: str | Path | None = None,
        auto_install: bool = True,
        prefer_cuda: bool = True,
        max_snap_px: float = 48.0,
        session: Any = None,
    ) -> None:
        self.spec = spec
        self.max_snap_px = max_snap_px
        self.last_inference_ms: float | None = None
        self.output_shapes: list[tuple[int, ...]] = []

        if session is not None:
            self._session = session
            self._input_name = session.get_inputs()[0].name
            self.active_provider = "mock"
            return

        import onnxruntime as ort

        resolved = Path(onnx_path) if onnx_path is not None else model_path(spec)
        if not resolved.is_file():
            if not auto_install:
                raise FileNotFoundError(
                    f"Local grounding model not installed at {resolved}. "
                    "Run `python -m open_skydive.local_model install`."
                )
            resolved = install_model(spec)

        if prefer_cuda and hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception:
                pass

        available = ort.get_available_providers()
        providers: list[Any] = []
        if prefer_cuda and "CUDAExecutionProvider" in available:
            providers.append(
                (
                    "CUDAExecutionProvider",
                    {
                        "cudnn_conv_algo_search": "HEURISTIC",
                        "arena_extend_strategy": "kSameAsRequested",
                    },
                )
            )
        if "DmlExecutionProvider" in available:
            providers.append("DmlExecutionProvider")
        providers.append("CPUExecutionProvider")

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if "DmlExecutionProvider" in available and not (prefer_cuda and "CUDAExecutionProvider" in available):
            sess_opts.enable_mem_pattern = False
            sess_opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        else:
            sess_opts.intra_op_num_threads = 4
        self._session = ort.InferenceSession(str(resolved), sess_options=sess_opts, providers=providers)
        self._input_name = self._session.get_inputs()[0].name
        active = self._session.get_providers()
        self.active_provider = active[0] if active else "unknown"
        self.output_shapes = [tuple(o.shape) for o in self._session.get_outputs()]

    def _preprocess(self, crop_rgba: bytes, width: int, height: int):
        import numpy as np

        img = Image.frombytes("RGBA", (width, height), crop_rgba).convert("RGB")
        target = self.spec.input_size
        if img.size != (target, target):
            img = img.resize((target, target), Image.Resampling.BILINEAR)
        arr = np.asarray(img, dtype=np.float32) * (1.0 / 255.0)
        return np.transpose(arr, (2, 0, 1))[np.newaxis, ...]

    def warmup(self) -> float:
        """Run one dummy pass; gracefully fall back to CPUExecutionProvider on CUDA OOM."""
        blank = bytes([128, 128, 128, 255]) * (256 * 256)
        t0 = time.perf_counter()
        try:
            self.predict(blank, 256, 256, "warmup")
        except Exception as exc:
            if "CUDA" in str(exc) or "memory" in str(exc).lower():
                import onnxruntime as ort

                sess_opts = ort.SessionOptions()
                sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess_opts.intra_op_num_threads = 4
                self._session = ort.InferenceSession(
                    str(model_path(self.spec)),
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                self._input_name = self._session.get_inputs()[0].name
                self.active_provider = "CPUExecutionProvider"
                self.predict(blank, 256, 256, "warmup")
            else:
                raise
        return (time.perf_counter() - t0) * 1000.0

    def predict(self, crop_rgba: bytes, width: int, height: int, label: str) -> LocalSnapPrediction:
        """Run one stateless forward pass and return offset relative to crop center."""
        del label  # Pure detector does not use text embeddings; AnchorSnapResolver applies radius & conf gates.
        import math

        inp = self._preprocess(crop_rgba, width, height)
        t0 = time.perf_counter()
        outputs = self._session.run(None, {self._input_name: inp})
        self.last_inference_ms = (time.perf_counter() - t0) * 1000.0

        candidates = decode_yolo_candidates(
            outputs[0],
            input_size=self.spec.input_size,
            crop_w=width,
            crop_h=height,
            min_score=0.05,
        )
        if not candidates:
            return LocalSnapPrediction(dx=0.0, dy=0.0, confidence=0.0)

        center_x = width * 0.5
        center_y = height * 0.5
        best_dx = 0.0
        best_dy = 0.0
        best_conf = 0.0
        best_score = -1.0

        for cx, cy, conf in candidates:
            dx = cx - center_x
            dy = cy - center_y
            dist = math.hypot(dx, dy)
            # Favor high-confidence detections close to Gemini's anchor inside the snap radius.
            proximity = max(0.0, 1.0 - (dist / max(1.0, self.max_snap_px * 1.5)))
            rank = conf * (0.6 + 0.4 * proximity)
            if rank > best_score:
                best_score = rank
                best_dx = dx
                best_dy = dy
                best_conf = conf

        return LocalSnapPrediction(dx=best_dx, dy=best_dy, confidence=best_conf)


def _main() -> int:
    parser = argparse.ArgumentParser(description="Manage local grounding model for open-skydive")
    parser.add_argument("command", choices=("status", "install", "benchmark", "remove"))
    parser.add_argument("--force", action="store_true", help="Re-download model weights")
    args = parser.parse_args()

    if args.command == "status":
        print(model_status())
        return 0
    if args.command == "install":
        p = install_model(force=args.force)
        print(f"Installed: {p} ({p.stat().st_size / (1024 * 1024):.2f} MB)")
        return 0
    if args.command == "remove":
        removed = remove_model()
        print("Removed cached model." if removed else "Model not installed.")
        return 0
    if args.command == "benchmark":
        grounder = OmniParserIconGrounder(auto_install=True)
        warm_ms = grounder.warmup()
        crop = bytes([60, 120, 200, 255]) * (256 * 256)
        runs = []
        for _ in range(5):
            pred = grounder.predict(crop, 256, 256, "icon")
            runs.append(grounder.last_inference_ms or 0.0)
        avg_ms = sum(runs) / len(runs)
        print(
            {
                "provider": grounder.active_provider,
                "output_shapes": grounder.output_shapes,
                "warmup_ms": round(warm_ms, 2),
                "runs_ms": [round(r, 2) for r in runs],
                "avg_ms": round(avg_ms, 2),
                "sample_pred": pred,
            }
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())

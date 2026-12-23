"""In-process CUDA vision-language model manager (`Qwen3-VL-2B-Instruct-ONNX`, INT4).

Runs 100% inside open-skydive via `onnxruntime-genai-cuda` — NO Ollama, NO llama-server,
NO external daemon, and ZERO API keys. Reuses the CUDA 13 + cuDNN 9 wheels already
installed in `.venv`.

Weights are cached outside the git repo under:
  %LOCALAPPDATA%\\open-skydive\\models\\qwen3-vl-2b-cuda-int4\\
"""

from __future__ import annotations

import argparse
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_VLM_REPO = "onnx-community/Qwen3-VL-2B-Instruct-ONNX"
DEFAULT_VLM_SUBDIR = "onnxruntime/cuda/cuda-int4-rtn-block-32"
DEFAULT_VLM_SLUG = "qwen3-vl-2b-cuda-int4"
DEFAULT_VLM_LICENSE = "Apache-2.0"


@dataclass(frozen=True, slots=True)
class LocalVlmSpec:
    slug: str = DEFAULT_VLM_SLUG
    repo_id: str = DEFAULT_VLM_REPO
    subdir: str = DEFAULT_VLM_SUBDIR
    license_name: str = DEFAULT_VLM_LICENSE


DEFAULT_VLM_SPEC = LocalVlmSpec()


def default_models_root() -> Path:
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "open-skydive" / "models"
    return Path.home() / ".cache" / "open-skydive" / "models"


def vlm_root_dir(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> Path:
    return default_models_root() / spec.slug


def vlm_model_dir(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> Path:
    return vlm_root_dir(spec) / spec.subdir


def is_vlm_installed(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> bool:
    d = vlm_model_dir(spec)
    return (
        (d / "genai_config.json").is_file()
        and (d / "text.onnx").is_file()
        and (d / "vision.onnx").is_file()
        and (d / "text.onnx.data").is_file()
    )


def vlm_size_mb(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> float:
    d = vlm_model_dir(spec)
    if not d.exists():
        return 0.0
    total = sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 2)


def vlm_status(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> dict[str, Any]:
    installed = is_vlm_installed(spec)
    return {
        "slug": spec.slug,
        "repo_id": spec.repo_id,
        "subdir": spec.subdir,
        "license": spec.license_name,
        "path": str(vlm_model_dir(spec)),
        "installed": installed,
        "size_mb": vlm_size_mb(spec) if installed else 0.0,
    }


def install_vlm_model(spec: LocalVlmSpec = DEFAULT_VLM_SPEC, *, force: bool = False) -> Path:
    """Download the INT4 CUDA ONNX files directly into %LOCALAPPDATA%\\open-skydive\\models\\."""
    if is_vlm_installed(spec) and not force:
        return vlm_model_dir(spec)

    from huggingface_hub import snapshot_download

    root = vlm_root_dir(spec)
    root.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=spec.repo_id,
        allow_patterns=[f"{spec.subdir}/*"],
        local_dir=str(root),
        force_download=force,
    )
    return vlm_model_dir(spec)


def remove_vlm_model(spec: LocalVlmSpec = DEFAULT_VLM_SPEC) -> bool:
    root = vlm_root_dir(spec)
    if root.exists():
        shutil.rmtree(root)
        return True
    return False


def _downscale_for_vlm(image_bytes: bytes, max_w: int = 640, max_h: int = 360) -> bytes:
    """Keep VLM vision tokens small so 4 GB GPUs stay well under VRAM limits."""
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if img.width <= max_w and img.height <= max_h:
        return image_bytes
    img.thumbnail((max_w, max_h), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    return buf.getvalue()


def format_qwen3_vl_prompt(system_prompt: str, user_prompt: str) -> str:
    """Format a single-turn multimodal Qwen3-VL chat prompt."""
    return (
        f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
        f"<|im_start|>user\n<|vision_start|><|image_pad|><|vision_end|>{user_prompt}<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


_DLL_DIR_HANDLES: list[Any] = []


def _register_cuda_dll_dirs() -> None:
    """Expose venv-bundled CUDA/cuDNN and onnxruntime_genai DLL folders to Win32 loader."""
    import sys

    if sys.platform != "win32":
        return
    sp = Path(sys.prefix) / "Lib" / "site-packages"
    candidates = [sp / "onnxruntime_genai", sp / "onnxruntime" / "capi"]
    nvidia_dir = sp / "nvidia"
    if nvidia_dir.is_dir():
        candidates.extend(nvidia_dir.glob("*/bin"))
    current_path = os.environ.get("PATH", "")
    added: list[str] = []
    for d in candidates:
        if d.is_dir():
            resolved = str(d.resolve())
            if resolved not in current_path:
                added.append(resolved)
            try:
                _DLL_DIR_HANDLES.append(os.add_dll_directory(resolved))
            except OSError:
                pass
    if added:
        os.environ["PATH"] = os.pathsep.join(added) + os.pathsep + current_path


class Qwen3VlLocalEngine:
    """Thread-safe in-process CUDA engine powered by onnxruntime-genai (zero external server)."""

    def __init__(
        self,
        spec: LocalVlmSpec = DEFAULT_VLM_SPEC,
        *,
        model_path: str | Path | None = None,
        auto_install: bool = False,
        max_new_tokens: int = 128,
    ) -> None:
        self.spec = spec
        self.max_new_tokens = max_new_tokens
        self._lock = threading.Lock()
        self.last_latency_ms: float | None = None
        self.last_tokens: int = 0
        self.last_tok_per_s: float = 0.0

        _register_cuda_dll_dirs()
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception:
                pass

        import onnxruntime_genai as og

        self._og = og
        self.cuda_available = bool(og.is_cuda_available())

        resolved = Path(model_path) if model_path is not None else vlm_model_dir(spec)
        if not (resolved / "genai_config.json").is_file():
            if not auto_install:
                raise FileNotFoundError(
                    f"Local VLM not installed at {resolved}. "
                    "Run `python -m open_skydive.local_vlm_model install`."
                )
            resolved = install_vlm_model(spec)

        self.model_dir = resolved
        self._model = og.Model(str(resolved))
        self._processor = self._model.create_multimodal_processor()
        self._tokenizer = og.Tokenizer(self._model)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes,
        *,
        max_new_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> str:
        """Run one in-process multimodal generation directly on raw JPEG/PNG bytes."""
        og = self._og
        limit = max_new_tokens if max_new_tokens is not None else self.max_new_tokens
        prompt = format_qwen3_vl_prompt(system_prompt, user_prompt)
        compact_bytes = _downscale_for_vlm(image_bytes, max_w=640, max_h=360)

        t0 = time.perf_counter()
        chunks: list[str] = []
        gen_tokens = 0
        with self._lock:
            images = None
            inputs = None
            params = None
            generator = None
            stream = None
            try:
                images = og.Images.open_bytes(compact_bytes)
                inputs = self._processor(prompt, images=images)

                params = og.GeneratorParams(self._model)
                # Note: max_length in ORT GenAI includes prompt tokens.
                prompt_len = int(inputs["input_ids"].shape()[1]) if hasattr(inputs["input_ids"], "shape") else 256
                search_opts: dict[str, Any] = {
                    "max_length": max(prompt_len + limit, 64),
                    "do_sample": temperature > 0.0,
                }
                if temperature > 0.0:
                    search_opts["temperature"] = float(temperature)
                params.set_search_options(**search_opts)

                generator = og.Generator(self._model, params)
                generator.set_inputs(inputs)
                stream = self._processor.create_stream()

                while not generator.is_done() and gen_tokens < limit:
                    generator.generate_next_token()
                    new_tok = generator.get_next_tokens()[0]
                    chunks.append(stream.decode(new_tok))
                    gen_tokens += 1
            finally:
                # Explicitly release GPU KV-cache & tensor buffers between turns.
                del stream, generator, params, inputs, images

        elapsed_s = max(1e-6, time.perf_counter() - t0)
        self.last_latency_ms = elapsed_s * 1000.0
        self.last_tokens = gen_tokens
        self.last_tok_per_s = gen_tokens / elapsed_s
        return "".join(chunks).strip()


def _main() -> int:
    parser = argparse.ArgumentParser(description="Manage in-process Qwen3-VL-2B CUDA INT4 model")
    parser.add_argument("command", choices=("status", "install", "benchmark", "remove"))
    parser.add_argument("--force", action="store_true", help="Re-download model files")
    args = parser.parse_args()

    if args.command == "status":
        print(vlm_status())
        return 0
    if args.command == "install":
        p = install_vlm_model(force=args.force)
        print(f"Installed: {p} ({vlm_size_mb():.2f} MB)")
        return 0
    if args.command == "remove":
        print("Removed cached VLM." if remove_vlm_model() else "Local VLM not installed.")
        return 0
    if args.command == "benchmark":
        import io

        from PIL import Image, ImageDraw

        # Create a small synthetic UI image in memory with a labeled Save button.
        img = Image.new("RGB", (640, 360), (30, 34, 42))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((240, 150, 400, 210), radius=8, fill=(79, 140, 255))
        draw.text((295, 173), "Save", fill=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75)
        jpeg = buf.getvalue()

        t_load = time.perf_counter()
        engine = Qwen3VlLocalEngine(auto_install=False, max_new_tokens=64)
        load_s = time.perf_counter() - t_load

        reply = engine.generate(
            'Respond ONLY with JSON: {"tool":"click_anchor","x":<int>,"y":<int>,"label":"<2-3 words>"}',
            "Click the blue Save button.",
            jpeg,
            max_new_tokens=64,
        )
        print(
            {
                "cuda_available": engine.cuda_available,
                "load_s": round(load_s, 2),
                "latency_ms": round(engine.last_latency_ms or 0.0, 1),
                "tokens": engine.last_tokens,
                "tok_per_s": round(engine.last_tok_per_s, 2),
                "reply": reply,
            }
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_main())

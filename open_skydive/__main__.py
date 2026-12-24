"""CLI entrypoint for open-skydive: diagnostics, capture soak test, and dry-run live loop.

Usage:
  python -m open_skydive --check
  python -m open_skydive --soak-seconds 30
  python -m open_skydive                 # dry_run = true by default
  python -m open_skydive --live-clicks   # explicit opt-in to SendInput
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any

from open_skydive.anchor_snap import AnchorSnapResolver, UiaHit
from open_skydive.audio import AudioPipeline
from open_skydive.audio_io import AudioDeviceBridge
from open_skydive.config import AppConfig, load_config
from open_skydive.keys import get_api_key, install_log_redactor
from open_skydive.local_model import OmniParserIconGrounder, is_installed, model_status
from open_skydive.loop import AgentLoop, CapturedFrame
from open_skydive.providers import create_provider
from open_skydive.providers.gemini_live import GEMINI_GENERATE_BASE, format_quota_diagnostic

logger = logging.getLogger("open_skydive")


class NativeCaptureAdapter:
    """Adapts Rust open_skydive_core.CaptureEngine to FrameSourceProtocol."""

    def __init__(self, core: Any, width: int, height: int, jpeg_quality: int) -> None:
        self._engine = core.CaptureEngine(width, height, jpeg_quality)

    def grab_if_changed(self, diff_threshold: float) -> CapturedFrame | None:
        enc = self._engine.capture_if_changed(diff_threshold, 16)
        if enc is None:
            return None
        return CapturedFrame(
            frame_id=enc.frame_id,
            jpeg_bytes=enc.jpeg_bytes,
            diff=enc.diff,
            capture_ms=enc.capture_ms,
            encode_ms=enc.encode_ms,
        )

    def grab_crop_256(self, x: int, y: int) -> bytes | None:
        return self._engine.grab_patch(x, y, 256)

    def grab_patch_64(self, x: int, y: int) -> bytes | None:
        return self._engine.grab_patch(x, y, 64)

    def buffer_stats(self) -> tuple[int, int, int, float, int, int, int]:
        return self._engine.buffer_stats()


class NativeUiaAdapter:
    """Adapts Rust open_skydive_core.uia_hit_test to UiaResolverProtocol."""

    def __init__(self, core: Any) -> None:
        self._core = core

    def hit_test(self, x: int, y: int) -> UiaHit | None:
        hit = self._core.uia_hit_test(x, y)
        if hit is None:
            return None
        return UiaHit(
            center_x=hit.center_x,
            center_y=hit.center_y,
            left=hit.left,
            top=hit.top,
            right=hit.right,
            bottom=hit.bottom,
            name=hit.name,
            control_type=hit.control_type,
            elapsed_ms=hit.elapsed_ms,
        )


class NativeInputAdapter:
    """Executes dry-run crosshair overlays (default) or live DPI-aware SendInput clicks."""

    def __init__(self, core: Any, kill_switch: Any) -> None:
        self._core = core
        self._kill_switch = kill_switch

    def click(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        double: bool = False,
        dry_run: bool = True,
        label: str = "",
    ) -> float:
        del label
        if dry_run:
            t0 = time.perf_counter()
            self._core.show_dry_run_crosshair(x, y, 250)
            return (time.perf_counter() - t0) * 1000.0
        res = self._core.send_click(
            x,
            y,
            button=button,
            double=double,
            dry_run=False,
            aborted=self._kill_switch.is_aborted(),
        )
        return float(res.inject_ms)

    def type_text(self, text: str, *, dry_run: bool = True) -> float:
        res = self._core.type_text(
            text,
            dry_run=dry_run,
            aborted=self._kill_switch.is_aborted(),
        )
        return float(res.inject_ms)

    def press_hotkey(self, keys: list[str], *, dry_run: bool = True) -> float:
        res = self._core.press_hotkey(
            keys,
            dry_run=dry_run,
            aborted=self._kill_switch.is_aborted(),
        )
        return float(res.inject_ms)

    def screen_size(self) -> tuple[int, int]:
        return tuple(self._core.screen_size())

    def drag_path(
        self,
        points: list[tuple[int, int]],
        *,
        button: str = "left",
        step_delay_ms: int = 8,
        dry_run: bool = True,
    ) -> float:
        res = self._core.drag_path(
            points,
            button=button,
            step_delay_ms=step_delay_ms,
            dry_run=dry_run,
            aborted=self._kill_switch.is_aborted(),
        )
        return float(res.inject_ms)


def _probe_gemini_quota(model: str) -> dict[str, Any]:
    """Opt-in lightweight quota probe returning active vs limit:0 without leaking keys."""
    import json
    import urllib.error
    import urllib.request

    key = get_api_key("gemini", allow_ci_env=False)
    if not key:
        return {"status": "missing_key", "model": model}
    url = f"{GEMINI_GENERATE_BASE}/{model}:generateContent?key={key}"
    body = json.dumps({"contents": [{"role": "user", "parts": [{"text": "ping"}]}]}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            return {"status": "active", "http_status": resp.status, "model": model}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        return {
            "status": "limit_0_or_rate_limited" if exc.code == 429 else f"http_{exc.code}",
            "http_status": exc.code,
            "model": model,
            "diagnostic": format_quota_diagnostic(exc.code, detail, model=model),
        }
    except Exception as exc:
        return {"status": "error", "model": model, "diagnostic": str(exc)}


def run_diagnostics(cfg: AppConfig, *, probe_quota: bool = False) -> int:
    """Run offline readiness checks (`open-skydive doctor` / `--check`) without printing secrets."""
    import open_skydive_core as core

    dpi_ok = core.ensure_dpi_aware()
    excluded = core.show_dry_run_crosshair(200, 200, 80)

    ks = core.KillSwitch(double_tap_esc=cfg.safety.double_tap_esc)
    try:
        abort_ms = ks.trigger_abort()
        aborted = ks.is_aborted()
        ks.reset()
    finally:
        ks.stop()

    hit_cold = core.uia_hit_test(100, 100)
    hit_warm = core.uia_hit_test(100, 100)
    creds = {
        p: bool(get_api_key(p, allow_ci_env=False))
        for p in ("gemini", "openai", "anthropic", "groq", "openrouter", "hf")
    }
    local_info = model_status()
    audio_info: dict[str, Any] = {"available": False}
    try:
        import sounddevice as sd

        devs = sd.query_devices()
        audio_info = {"available": True, "device_count": len(devs), "default_io": list(sd.default.device)}
    except Exception as exc:
        audio_info = {"available": False, "error": str(exc)}

    report: dict[str, Any] = {
        "dpi_aware_v2": dpi_ok,
        "overlay_excluded_from_capture": excluded,
        "killswitch_abort_ms": round(abort_ms, 4),
        "killswitch_aborted_flag": aborted,
        "uia_cold_ms": round(hit_cold.elapsed_ms, 2) if hit_cold else None,
        "uia_warm_ms": round(hit_warm.elapsed_ms, 2) if hit_warm else None,
        "provider": cfg.models.provider,
        "api_key_in_credential_manager": creds.get(cfg.models.provider, False),
        "credentials_present": creds,
        "dry_run_default": cfg.safety.dry_run,
        "live_model": cfg.models.active_live_model,
        "escalation_model": cfg.models.escalation_model,
        "fallback_stt_model": cfg.models.fallback_stt_model,
        "fallback_vision_model": cfg.models.fallback_vision_model,
        "grounding_mode": cfg.models.grounding_mode,
        "audio": audio_info,
        "local_model": local_info,
    }
    if probe_quota:
        report["quota_probe"] = _probe_gemini_quota(cfg.models.escalation_model)
    print(report)
    return 0


def run_capture_soak(cfg: AppConfig, seconds: float) -> int:
    """Verify fixed Rust buffer memory and DXGI capture stability over `seconds`."""
    import open_skydive_core as core

    core.ensure_dpi_aware()
    engine = core.CaptureEngine(cfg.stream.width, cfg.stream.height, cfg.stream.jpeg_quality)
    rgba0, jpeg0, *_ = engine.buffer_stats()

    tracemalloc.start()
    snap_start = tracemalloc.take_snapshot()
    t0 = time.monotonic()
    deadline = t0 + max(1.0, seconds)
    frames = 0
    errors = 0
    encode_times: list[float] = []
    capture_times: list[float] = []

    while time.monotonic() < deadline:
        try:
            enc = engine.capture_if_changed(cfg.stream.luma_diff_threshold, 100)
            if enc is not None:
                frames += 1
                capture_times.append(enc.capture_ms)
                encode_times.append(enc.encode_ms)
        except Exception as exc:
            errors += 1
            if errors == 1:
                logger.warning("DXGI capture unavailable (%s); falling back to synthetic soak", exc)
            synthetic = bytes([int((time.monotonic() * 50) % 255), 80, 120, 255]) * (
                cfg.stream.width * cfg.stream.height
            )
            enc = engine.process_rgba_frame(synthetic, cfg.stream.luma_diff_threshold, 0.0)
            if enc is not None:
                frames += 1
                encode_times.append(enc.encode_ms)
        time.sleep(0.25)

    snap_end = tracemalloc.take_snapshot()
    tracemalloc.stop()
    rgba1, jpeg1, fid, last_diff, *_ = engine.buffer_stats()
    top_diff = sum(d.size_diff for d in snap_end.compare_to(snap_start, "lineno"))

    print(
        {
            "elapsed_s": round(time.monotonic() - t0, 2),
            "frames_emitted": frames,
            "frame_id": fid,
            "dxgi_errors": errors,
            "rgba_capacity_start": rgba0,
            "rgba_capacity_end": rgba1,
            "jpeg_capacity_start": jpeg0,
            "jpeg_capacity_end": jpeg1,
            "buffers_unchanged": (rgba0 == rgba1 and jpeg0 == jpeg1),
            "python_heap_diff_bytes": top_diff,
            "avg_capture_ms": round(sum(capture_times) / len(capture_times), 2) if capture_times else 0.0,
            "avg_encode_ms": round(sum(encode_times) / len(encode_times), 2) if encode_times else 0.0,
            "last_diff": round(last_diff, 4),
        }
    )
    return 0


async def _run_live(cfg: AppConfig, *, enable_audio: bool = True) -> int:
    import open_skydive_core as core

    # Hard Condition #3: DPI awareness before reading monitor bounds or injecting coordinates.
    core.ensure_dpi_aware()
    ks = core.KillSwitch(double_tap_esc=cfg.safety.double_tap_esc)
    capture = NativeCaptureAdapter(core, cfg.stream.width, cfg.stream.height, cfg.stream.jpeg_quality)

    local_grounder = None
    if cfg.models.provider == "local_vlm":
        # Avoid 4 GB VRAM contention: Qwen3-VL-2B uses ~3.8 GB, so rely on zero-VRAM Tier-1 UIA.
        logger.info("Skipping OmniParser CUDA load for provider='local_vlm' (using Tier-1 UIA at 0 VRAM).")
    elif cfg.models.grounding_mode == "local" and is_installed():
        local_grounder = OmniParserIconGrounder(auto_install=False, max_snap_px=cfg.grounding.max_snap_px)
        warm_ms = local_grounder.warmup()
        logger.info("Local grounder ready (%s, warmup=%.1f ms)", local_grounder.active_provider, warm_ms)
    elif cfg.models.grounding_mode == "local":
        logger.warning("Local grounding model not installed; run `python -m open_skydive.local_model install`.")

    audio = AudioPipeline(
        vad_barge_in=cfg.audio.vad_barge_in,
        playback_rate_hz=cfg.audio.playback_rate_hz,
    )
    provider = create_provider(
        cfg.models,
        on_audio_out=lambda pcm: audio.speaker.enqueue(pcm),
    )
    resolver = AnchorSnapResolver(
        cfg.grounding,
        uia_resolver=NativeUiaAdapter(core),
        local_grounder=local_grounder,
        grounding_mode=cfg.models.grounding_mode,
    )
    loop = AgentLoop(
        cfg,
        provider=provider,
        resolver=resolver,
        audio=audio,
        frame_source=capture,
        kill_switch=ks,
        input_executor=NativeInputAdapter(core, ks),
    )

    mode = "DRY-RUN (crosshair only)" if cfg.safety.dry_run else "LIVE SendInput"
    logger.info("Starting open-skydive in %s mode (kill hotkey=%s)", mode, cfg.safety.kill_hotkey)

    async def _poll_loop() -> None:
        interval = 1.0 / max(1.0, cfg.stream.max_fps * 2.0)
        while loop._running:
            try:
                await loop.poll_capture_once()
            except Exception as exc:
                logger.warning("Capture poll error: %s", exc)
            await asyncio.sleep(interval)

    audio_bridge: AudioDeviceBridge | None = None
    try:
        await loop.start()
        if enable_audio:
            audio_bridge = AudioDeviceBridge(
                audio,
                on_mic_chunk=loop.ingest_audio_chunk,
                sample_rate_hz=cfg.audio.sample_rate_hz,
                playback_rate_hz=cfg.audio.playback_rate_hz,
                chunk_samples=cfg.audio.chunk_samples,
            )
            try:
                audio_bridge.start(asyncio.get_running_loop())
                logger.info("Audio streams active (%d Hz in / %d Hz out)", cfg.audio.sample_rate_hz, cfg.audio.playback_rate_hz)
            except Exception as exc:
                logger.warning("Audio device unavailable (%s); continuing with video-only stream", exc)
                audio_bridge = None

        sender_task = asyncio.create_task(loop.run_video_sender(), name="video-sender")
        poller_task = asyncio.create_task(_poll_loop(), name="capture-poller")
        await asyncio.gather(sender_task, poller_task)
    except KeyboardInterrupt:
        await loop.stop("keyboard_interrupt")
    finally:
        if audio_bridge is not None:
            audio_bridge.stop()
        await loop.stop("shutdown")
        ks.stop()
        logger.info("Session ended (reason=%s, traces=%d)", loop.stop_reason, len(loop.trace_ring))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_log_redactor()

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    is_doctor = bool(raw_argv and raw_argv[0] == "doctor")
    is_doctor_v2 = bool(raw_argv and raw_argv[0] == "doctor-v2")
    is_mcp_server = bool(raw_argv and raw_argv[0] == "mcp-server")
    is_gui = bool(raw_argv and raw_argv[0] == "gui")
    if is_doctor or is_doctor_v2 or is_mcp_server or is_gui:
        raw_argv = raw_argv[1:]

    parser = argparse.ArgumentParser(description="open-skydive: BYOK Windows direct-stream desktop agent")
    parser.add_argument("--config", type=Path, default=None, help="Path to non-secret config.toml")
    parser.add_argument(
        "--provider",
        choices=("mock", "free_combo", "local_vlm", "groq", "gemini", "openai", "anthropic"),
        default=None,
        help="Override models.provider (mock | free_combo | local_vlm | groq | gemini | openai | anthropic)",
    )
    parser.add_argument("--check", action="store_true", help="Run offline readiness diagnostics and exit")
    parser.add_argument("--probe-quota", action="store_true", help="With doctor/--check, test Gemini quota status")
    parser.add_argument("--soak-seconds", type=float, default=0.0, help="Run capture fixed-memory soak test")
    parser.add_argument(
        "--live-clicks",
        action="store_true",
        help="Explicitly disable dry_run and allow SendInput mouse clicks",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Run without opening microphone/speaker streams",
    )
    args = parser.parse_args(raw_argv)

    cfg = load_config(args.config)
    if args.provider is not None:
        cfg.models.provider = args.provider
        cfg.validate()
    if args.live_clicks:
        cfg.safety.dry_run = False

    if is_gui:
        from open_skydive.gui import launch_gui

        return launch_gui(cfg)
    if is_doctor_v2:
        import json as _json
        from open_skydive.v2_doctor import run_v2_doctor

        print(_json.dumps(run_v2_doctor(), indent=2))
        return 0
    if is_mcp_server:
        from open_skydive.capabilities import CapabilityGrant
        from open_skydive.mcp_bridge import McpServer

        server = McpServer(grant=CapabilityGrant({"ui_read", "net"}), dry_run=cfg.safety.dry_run)
        server.serve_stdio()
        return 0
    if is_doctor or args.check:
        return run_diagnostics(cfg, probe_quota=args.probe_quota)
    if args.soak_seconds > 0:
        return run_capture_soak(cfg, args.soak_seconds)

    try:
        return asyncio.run(_run_live(cfg, enable_audio=not args.no_audio))
    except Exception as exc:
        logger.error("Startup failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

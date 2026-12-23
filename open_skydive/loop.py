"""Decoupled asyncio orchestrator with depth-1 drop-oldest video & deque(maxlen=32) trace log."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

from open_skydive.anchor_snap import AnchorSnapResolver, ResolutionResult
from open_skydive.audio import AudioPipeline
from open_skydive.config import AppConfig
from open_skydive.keys import install_log_redactor
from open_skydive.providers.base import LiveProvider, ToolCall
from open_skydive.safety import classify_action

logger = logging.getLogger(__name__)

# Dynamic, zero-hardcode Windows app discovery & launcher.
_SHELL_META_RE = re.compile(r"[&|;`<>\r\n]")
_APP_PATHS_SUBKEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"


def _find_in_app_paths_registry(name: str) -> str | None:
    """Resolve executables registered in Windows App Paths (how Win+R resolves chrome, winword, etc.)."""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None
    candidates = (name, f"{name}.exe") if not name.lower().endswith(".exe") else (name,)
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for cand in candidates:
            try:
                with winreg.OpenKey(hive, rf"{_APP_PATHS_SUBKEY}\{cand}") as key:
                    val, _ = winreg.QueryValueEx(key, None)
                    if isinstance(val, str) and val.strip():
                        cleaned = val.strip().strip('"')
                        if Path(cleaned).exists():
                            return cleaned
            except OSError:
                continue
    return None


def _find_start_menu_shortcut(query: str) -> str | None:
    """Search user & machine Start Menu shortcuts (.lnk) for the best match to `query`."""
    q = query.strip().lower()
    if not q:
        return None
    tokens = [t for t in re.split(r"[\s_\-]+", q) if t]
    roots = [
        Path(p) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        for p in (os.environ.get("APPDATA"), os.environ.get("PROGRAMDATA"))
        if p
    ]
    exact: list[Path] = []
    prefix: list[Path] = []
    partial: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.lower()
                if "uninstall" in stem:
                    continue
                if stem == q:
                    exact.append(lnk)
                elif stem.startswith(q):
                    prefix.append(lnk)
                elif tokens and all(t in stem for t in tokens):
                    partial.append(lnk)
        except OSError:
            continue
    for bucket in (exact, prefix, partial):
        if bucket:
            # Prefer shortest clean name (e.g. "Google Chrome" over "Google Chrome Beta").
            bucket.sort(key=lambda p: len(p.stem))
            return str(bucket[0])
    return None


def _find_in_start_apps(query: str) -> str | None:
    """Resolve any installed Win32/Store/UWP app dynamically via Windows Get-StartApps."""
    if os.name != "nt":
        return None
    q = query.strip().lower()
    if not q:
        return None
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            timeout=6.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        raw = json.loads(proc.stdout)
        entries = raw if isinstance(raw, list) else [raw]
    except Exception:
        return None

    tokens = [t for t in re.split(r"[\s_\-]+", q) if t]
    exact: list[tuple[str, str]] = []
    prefix: list[tuple[str, str]] = []
    partial: list[tuple[str, str]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name", "")).strip()
        appid = str(item.get("AppID", "")).strip()
        if not name or not appid:
            continue
        nl = name.lower()
        if "uninstall" in nl:
            continue
        if nl == q:
            exact.append((name, appid))
        elif nl.startswith(q):
            prefix.append((name, appid))
        elif tokens and all(t in nl for t in tokens):
            partial.append((name, appid))

    for bucket in (exact, prefix, partial):
        if bucket:
            bucket.sort(key=lambda pair: len(pair[0]))
            return f"shell:AppsFolder\\{bucket[0][1]}"
    return None


def _resolve_app_target(app: str) -> str | None:
    """Resolve any app name, protocol URI, or URL dynamically with zero hardcoded paths."""
    raw = app.strip().strip('"')
    if not raw or _SHELL_META_RE.search(raw):
        return None
    low = raw.lower()
    if low.startswith(("http://", "https://", "ms-settings:")):
        return raw
    # 1. Explicit existing file path
    if Path(raw).is_file():
        return raw
    # 2. PATH lookup
    for cand in (raw, f"{raw}.exe"):
        found = shutil.which(cand)
        if found:
            return found
    # 3. Windows App Paths registry (Win+R aliases like chrome, winword, etc.)
    reg_hit = _find_in_app_paths_registry(raw)
    if reg_hit:
        return reg_hit
    # 4. Windows StartApps (covers all UWP/Store apps like Paint, Settings, Calculator, Terminal)
    app_hit = _find_in_start_apps(raw)
    if app_hit:
        return app_hit
    # 5. Start Menu shortcut scan fallback
    lnk_hit = _find_start_menu_shortcut(raw)
    if lnk_hit:
        return lnk_hit
    return None


def _launch_app_dynamic(app: str) -> tuple[bool, str | None]:
    """Launch any installed Windows app, Start Menu shortcut, or URL dynamically."""
    cleaned = app.strip().strip('"')
    if not cleaned or _SHELL_META_RE.search(cleaned):
        return False, "invalid app name"
    target = _resolve_app_target(cleaned)
    if target is None:
        # Final fallback: let Windows ShellExecute resolve registered URI/App Paths aliases.
        if hasattr(os, "startfile"):
            try:
                os.startfile(cleaned)  # type: ignore[attr-defined]
                return True, None
            except OSError as exc:
                return False, f"could not find app {cleaned!r}: {exc}"
        return False, f"could not find app {cleaned!r}"
    if (
        target.lower().endswith(".lnk")
        or "://" in target
        or target.lower().startswith(("ms-settings:", "shell:"))
    ):
        if hasattr(os, "startfile"):
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                return True, target
            except OSError as exc:
                return False, str(exc)
        return False, "os.startfile unavailable"
    try:
        subprocess.Popen([target], shell=False)
        return True, target
    except OSError as exc:
        if hasattr(os, "startfile"):
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                return True, target
            except OSError as exc2:
                return False, str(exc2)
        return False, str(exc)


def _scale_points_to_screen(raw_pts: list[Any], w: int, h: int) -> list[tuple[int, int]]:
    """Convert normalized [0..1] (or pixel >1) points to clamped integer screen pixels."""
    out: list[tuple[int, int]] = []
    for p in raw_pts:
        x, y = float(p[0]), float(p[1])
        px = int(round(x * w)) if 0.0 <= x <= 1.0 else int(round(x))
        py = int(round(y * h)) if 0.0 <= y <= 1.0 else int(round(y))
        out.append((max(0, min(w - 1, px)), max(0, min(h - 1, py))))
    return out


def _build_shape_points(args: dict[str, Any], w: int, h: int) -> list[tuple[int, int]]:
    """Generate smooth pixel polyline points for a geometric shape on the primary screen."""
    shape = str(args.get("shape", "circle")).lower()
    cx = float(args.get("cx", 0.5)) * w
    cy = float(args.get("cy", 0.55)) * h
    if shape == "circle":
        rad = float(args.get("rx", 0.12)) * min(w, h)
        rx = ry = rad
    else:
        rx = float(args.get("rx", 0.12)) * w
        ry = float(args.get("ry", 0.12)) * h

    def _clamp(px: float, py: float) -> tuple[int, int]:
        return (max(0, min(w - 1, int(round(px)))), max(0, min(h - 1, int(round(py)))))

    if shape in ("circle", "ellipse"):
        steps = 48
        return [
            _clamp(cx + rx * math.cos(2.0 * math.pi * i / steps), cy + ry * math.sin(2.0 * math.pi * i / steps))
            for i in range(steps + 1)
        ]
    if shape == "rectangle":
        return [
            _clamp(cx - rx, cy - ry),
            _clamp(cx + rx, cy - ry),
            _clamp(cx + rx, cy + ry),
            _clamp(cx - rx, cy + ry),
            _clamp(cx - rx, cy - ry),
        ]
    if shape == "triangle":
        return [
            _clamp(cx, cy - ry),
            _clamp(cx + rx, cy + ry),
            _clamp(cx - rx, cy + ry),
            _clamp(cx, cy - ry),
        ]
    # line
    return [_clamp(cx - rx, cy), _clamp(cx + rx, cy)]


@dataclass(slots=True)
class CapturedFrame:
    frame_id: int
    jpeg_bytes: bytes
    diff: float
    capture_ms: float
    encode_ms: float
    captured_at: float = field(default_factory=time.monotonic)


@dataclass(slots=True)
class StageTraceEntry:
    """Metadata-only ring buffer record (NEVER stores raw frame or audio bytes)."""

    frame_id: int
    capture_ms: float
    encode_ms: float
    ws_rtt_ms: float | None
    inject_ms: float
    local_overhead_ms: float
    action_json: str = "{}"
    timestamp: float = field(default_factory=time.time)


class KillSwitchProtocol(Protocol):
    def is_aborted(self) -> bool: ...
    def reset(self) -> None: ...


class InputExecutorProtocol(Protocol):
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
        """Execute click (or dry-run crosshair overlay) and return inject_ms."""


class FrameSourceProtocol(Protocol):
    def grab_if_changed(self, diff_threshold: float) -> CapturedFrame | None: ...

    def grab_crop_256(self, x: int, y: int) -> bytes | None: ...

    def grab_patch_64(self, x: int, y: int) -> bytes | None: ...


class LatestFrameSlot:
    """Depth-1 drop-oldest slot for video frames."""

    def __init__(self) -> None:
        self._latest: CapturedFrame | None = None
        self._event = asyncio.Event()
        self.dropped_count: int = 0

    def put(self, frame: CapturedFrame) -> None:
        if self._latest is not None:
            self.dropped_count += 1
        self._latest = frame
        self._event.set()

    async def get(self) -> CapturedFrame:
        while self._latest is None:
            await self._event.wait()
        frame = self._latest
        self._latest = None
        self._event.clear()
        return frame

    def peek_latest(self) -> CapturedFrame | None:
        return self._latest

    def clear(self) -> None:
        self._latest = None
        self._event.clear()


ConfirmDestructiveFn = Callable[[str, str, ToolCall], Awaitable[bool]]


class AgentLoop:
    """Coordinates capture, audio/VAD barge-in, Gemini Live, anchor-snap, and safety gates."""

    def __init__(
        self,
        config: AppConfig,
        *,
        provider: LiveProvider,
        resolver: AnchorSnapResolver,
        audio: AudioPipeline | None = None,
        frame_source: FrameSourceProtocol | None = None,
        kill_switch: KillSwitchProtocol | None = None,
        input_executor: InputExecutorProtocol | None = None,
        confirm_destructive: ConfirmDestructiveFn | None = None,
    ) -> None:
        install_log_redactor(logger)
        self.config = config
        self.provider = provider
        self.resolver = resolver
        self.audio = audio if audio is not None else AudioPipeline(vad_barge_in=config.audio.vad_barge_in)
        self.frame_source = frame_source
        self.kill_switch = kill_switch
        self.input_executor = input_executor
        self.confirm_destructive = confirm_destructive

        # Hard Condition #4: metadata-only trace ring buffer (max 32 entries, never raw frames).
        self.trace_ring: deque[StageTraceEntry] = deque(maxlen=32)
        self.video_slot = LatestFrameSlot()

        self._running = False
        self._stop_event = asyncio.Event()
        self._session_started_at: float | None = None
        self._last_activity_at: float | None = None
        self._last_frame_jpeg: bytes | None = None
        self._last_frame_meta: tuple[int, float, float] = (0, 0.0, 0.0)
        self.stop_reason: str | None = None
        self.escalations_triggered: int = 0

        self.provider.on_tool_call(self.handle_tool_call)

    def _is_aborted(self) -> bool:
        return self.kill_switch is not None and self.kill_switch.is_aborted()

    def _check_session_caps(self, now: float) -> str | None:
        if self._is_aborted():
            return "kill_switch_aborted"
        if self._session_started_at is not None:
            elapsed_min = (now - self._session_started_at) / 60.0
            if elapsed_min >= self.config.safety.max_session_minutes:
                return f"max_session_minutes_reached ({elapsed_min:.1f})"
        est_cost = getattr(self.provider, "estimated_cost_usd", 0.0)
        if est_cost >= self.config.safety.max_session_usd:
            return f"max_session_usd_reached (${est_cost:.4f})"
        return None

    async def start(self) -> None:
        self._running = True
        self._stop_event.clear()
        self._session_started_at = time.monotonic()
        self._last_activity_at = self._session_started_at
        await self.provider.connect()

    async def stop(self, reason: str = "manual_stop") -> None:
        self.stop_reason = self.stop_reason or reason
        self._running = False
        self._stop_event.set()
        self.audio.speaker.flush()
        self.video_slot.clear()
        await self.provider.close()

    async def run_video_sender(self) -> None:
        """Consumes depth-1 latest-frame slot and sends to provider at most max_fps."""
        min_interval = 1.0 / self.config.stream.max_fps
        last_sent = 0.0
        while self._running and not self._stop_event.is_set():
            now_check = time.monotonic()
            cap = self._check_session_caps(now_check)
            if cap is not None:
                await self.stop(cap)
                return

            # Pause video streaming after idle_pause_seconds without audio/frame activity.
            if (
                self._last_activity_at is not None
                and self.config.stream.idle_pause_seconds > 0
                and (now_check - self._last_activity_at) >= self.config.stream.idle_pause_seconds
            ):
                await asyncio.sleep(0.25)
                continue

            try:
                frame = await asyncio.wait_for(self.video_slot.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue

            now = time.monotonic()
            wait_s = min_interval - (now - last_sent)
            if wait_s > 0:
                await asyncio.sleep(wait_s)
                # Drop older frame if a newer one arrived while waiting.
                newer = self.video_slot.peek_latest()
                if newer is not None:
                    frame = await self.video_slot.get()

            self._last_frame_jpeg = frame.jpeg_bytes
            self._last_frame_meta = (frame.frame_id, frame.capture_ms, frame.encode_ms)
            await self.provider.send_frame(frame.jpeg_bytes, frame.frame_id)
            last_sent = time.monotonic()
            self._last_activity_at = last_sent

            self.record_trace(
                frame_id=frame.frame_id,
                capture_ms=frame.capture_ms,
                encode_ms=frame.encode_ms,
                ws_rtt_ms=getattr(self.provider, "last_ws_rtt_ms", None),
                inject_ms=0.0,
                action={"event": "frame_sent", "diff": round(frame.diff, 4)},
            )

    async def poll_capture_once(self) -> CapturedFrame | None:
        """Poll the frame source once and push into the depth-1 latest-frame slot."""
        if self.frame_source is None or self._is_aborted():
            return None
        frame = self.frame_source.grab_if_changed(self.config.stream.luma_diff_threshold)
        if frame is not None:
            self.video_slot.put(frame)
            self._last_frame_jpeg = frame.jpeg_bytes
            self._last_frame_meta = (frame.frame_id, frame.capture_ms, frame.encode_ms)
        return frame

    async def ingest_audio_chunk(self, pcm_chunk: bytes) -> bool:
        """Ingest 20 ms mic PCM chunk; flush speaker on barge-in and forward to provider."""
        if self._is_aborted():
            return False
        _, did_barge_in = self.audio.ingest_mic_chunk(pcm_chunk)
        self._last_activity_at = time.monotonic()
        await self.provider.send_audio(pcm_chunk)
        return did_barge_in

    async def handle_tool_call(self, call: ToolCall) -> dict[str, Any]:
        """Resolve an anchor tool call through safety, kill switch, and anchor-snap gates."""
        t0 = time.perf_counter()
        frame_id, cap_ms, enc_ms = self._last_frame_meta

        if self._is_aborted():
            resp = {"status": "aborted", "reason": "kill_switch_active"}
            self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
            return resp

        cap_reason = self._check_session_caps(time.monotonic())
        if cap_reason is not None:
            await self.stop(cap_reason)
            resp = {"status": "stopped", "reason": cap_reason}
            self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
            return resp

        label = str(call.args.get("label", ""))
        window = str(call.args.get("window", ""))
        safety_text = str(call.args.get("text", ""))
        if call.name == "press_hotkey":
            keys = call.args.get("keys") or []
            safety_text = "+".join(str(k).strip().lower() for k in keys if str(k).strip())
        elif call.name == "open_app":
            safety_text = str(call.args.get("app", ""))
        elif call.name == "run_shell":
            safety_text = str(call.args.get("command", ""))
        safety_res = classify_action(
            label=label,
            action_type=call.name,
            text=safety_text,
            window_title=window,
        )
        if safety_res.destructive and self.config.safety.require_confirm_destructive:
            approved = False
            if self.confirm_destructive is not None:
                approved = await self.confirm_destructive(
                    safety_res.category or "destructive",
                    safety_res.reason or "Destructive action requires confirmation",
                    call,
                )
            if not approved:
                resp = {
                    "status": "blocked_destructive",
                    "category": safety_res.category,
                    "reason": safety_res.reason,
                }
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

        if call.name != "click_anchor":
            if call.name == "type_text":
                text = str(call.args.get("text", ""))
                if call.args.get("press_enter") and not text.endswith("\n"):
                    text = text + "\n"
                inject_ms = 0.0
                if self.input_executor is not None and hasattr(self.input_executor, "type_text"):
                    inject_ms = float(
                        self.input_executor.type_text(text, dry_run=self.config.safety.dry_run)
                    )
                resp = {
                    "status": "dry_run_type" if self.config.safety.dry_run else "typed",
                    "action": "type_text",
                    "chars_count": len(text),
                    "press_enter": bool(call.args.get("press_enter", False)),
                }
                self._record_action_trace(frame_id, cap_ms, enc_ms, inject_ms, t0, resp)
                return resp

            if call.name == "press_hotkey":
                keys = [str(k).strip().lower() for k in (call.args.get("keys") or []) if str(k).strip()]
                inject_ms = 0.0
                if self.input_executor is not None and hasattr(self.input_executor, "press_hotkey"):
                    inject_ms = float(
                        self.input_executor.press_hotkey(keys, dry_run=self.config.safety.dry_run)
                    )
                resp = {
                    "status": "dry_run_hotkey" if self.config.safety.dry_run else "hotkey_sent",
                    "action": "press_hotkey",
                    "keys": keys,
                }
                self._record_action_trace(frame_id, cap_ms, enc_ms, inject_ms, t0, resp)
                return resp

            if call.name == "open_app":
                app = str(call.args.get("app", "")).strip()
                launched = False
                detail: str | None = None
                if not self.config.safety.dry_run:
                    launched, detail = _launch_app_dynamic(app)
                resp = {
                    "status": (
                        "dry_run_open_app"
                        if self.config.safety.dry_run
                        else ("opened" if launched else "launch_failed")
                    ),
                    "action": "open_app",
                    "app": app,
                }
                if launched and detail:
                    resp["resolved"] = detail
                elif not launched and detail:
                    resp["error"] = detail
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

            if call.name == "run_shell":
                cmd = str(call.args.get("command", "")).strip()
                if self.config.safety.dry_run:
                    resp = {"status": "dry_run_shell", "action": "run_shell", "command": cmd}
                    self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                    return resp
                try:
                    proc = await asyncio.to_thread(
                        subprocess.run,
                        ["powershell.exe", "-NoProfile", "-Command", cmd],
                        capture_output=True,
                        text=True,
                        timeout=15.0,
                        check=False,
                    )
                    out = (proc.stdout or proc.stderr or "").strip()[:400]
                    resp = {
                        "status": "shell_ok" if proc.returncode == 0 else "shell_error",
                        "action": "run_shell",
                        "returncode": proc.returncode,
                        "output": out,
                    }
                except Exception as exc:
                    resp = {"status": "shell_error", "action": "run_shell", "error": str(exc)}
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

            if call.name in ("drag_path", "draw_shape"):
                w, h = (1280, 720)
                if self.input_executor is not None and hasattr(self.input_executor, "screen_size"):
                    try:
                        w, h = self.input_executor.screen_size()
                    except Exception:
                        pass
                if call.name == "draw_shape":
                    pts = _build_shape_points(call.args, w, h)
                else:
                    pts = _scale_points_to_screen(list(call.args.get("points") or []), w, h)
                button = str(call.args.get("button", "left"))
                inject_ms = 0.0
                if self.input_executor is not None and hasattr(self.input_executor, "drag_path"):
                    inject_ms = float(
                        self.input_executor.drag_path(pts, button=button, dry_run=self.config.safety.dry_run)
                    )
                resp = {
                    "status": f"dry_run_{call.name}" if self.config.safety.dry_run else "drag_complete",
                    "action": call.name,
                    "points_count": len(pts),
                }
                self._record_action_trace(frame_id, cap_ms, enc_ms, inject_ms, t0, resp)
                return resp

            if call.name == "draw_paths":
                w, h = (1280, 720)
                if self.input_executor is not None and hasattr(self.input_executor, "screen_size"):
                    try:
                        w, h = self.input_executor.screen_size()
                    except Exception:
                        pass
                raw_paths = list(call.args.get("paths") or [])
                button = str(call.args.get("button", "left"))
                step_delay_ms = max(0, min(20, int(call.args.get("step_delay_ms", 4))))
                total_inject = 0.0
                drawn = 0
                aborted_mid = False
                for raw_pts in raw_paths:
                    if self._is_aborted():
                        aborted_mid = True
                        break
                    pts = _scale_points_to_screen(list(raw_pts), w, h)
                    if len(pts) < 2:
                        continue
                    if self.input_executor is not None and hasattr(self.input_executor, "drag_path"):
                        total_inject += float(
                            self.input_executor.drag_path(
                                pts,
                                button=button,
                                step_delay_ms=step_delay_ms,
                                dry_run=self.config.safety.dry_run,
                            )
                        )
                    drawn += 1
                resp = {
                    "status": (
                        "aborted"
                        if aborted_mid
                        else ("dry_run_draw_paths" if self.config.safety.dry_run else "drag_complete")
                    ),
                    "action": "draw_paths",
                    "strokes_drawn": drawn,
                    "total_strokes": len(raw_paths),
                }
                self._record_action_trace(frame_id, cap_ms, enc_ms, total_inject, t0, resp)
                return resp

            if call.name == "wait":
                ms = max(50, min(5000, int(call.args.get("ms", 1000))))
                if not self.config.safety.dry_run:
                    await asyncio.sleep(ms / 1000.0)
                resp = {"status": "dry_run_wait" if self.config.safety.dry_run else "waited", "ms": ms}
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

            if call.name == "sequence":
                raw_steps = list(call.args.get("steps") or [])
                results: list[dict[str, Any]] = []
                overall = "dry_run_sequence" if self.config.safety.dry_run else "sequence_complete"
                for idx, step in enumerate(raw_steps):
                    if self._is_aborted():
                        overall = "aborted"
                        break
                    sc = ToolCall(
                        call_id=f"{call.call_id}-{idx}",
                        name=str(step["name"]),
                        args=dict(step.get("args") or {}),
                        received_ms=time.perf_counter() * 1000.0,
                    )
                    r = await self.handle_tool_call(sc)
                    results.append(r)
                    st = str(r.get("status", ""))
                    if st in ("aborted", "blocked_destructive", "launch_failed", "stopping", "stopped"):
                        overall = st
                        break
                resp = {"status": overall, "action": "sequence", "steps_run": len(results), "results": results}
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

            if call.name == "done":
                resp = {"status": "done", "action": "done", "message": str(call.args.get("message", "done"))}
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                return resp

            if call.name == "stop_agent":
                reason = str(call.args.get("reason", "agent_requested")).strip() or "agent_requested"
                resp = {"status": "stopping", "action": "stop_agent", "reason": reason}
                self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
                await self.stop(f"agent_requested: {reason}")
                return resp

            resp = {
                "status": "dry_run" if self.config.safety.dry_run else "queued",
                "action": call.name,
            }
            self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
            return resp

        anchor_x = int(call.args.get("x", 0))
        anchor_y = int(call.args.get("y", 0))
        button = str(call.args.get("button", "left"))
        double = bool(call.args.get("double", False))

        crop_256 = self.frame_source.grab_crop_256(anchor_x, anchor_y) if self.frame_source else None
        patch_before = self.frame_source.grab_patch_64(anchor_x, anchor_y) if self.frame_source else None
        patch_after = self.frame_source.grab_patch_64(anchor_x, anchor_y) if self.frame_source else None

        res: ResolutionResult = await self.resolver.resolve(
            anchor_x=anchor_x,
            anchor_y=anchor_y,
            label=label,
            window=window,
            crop_256_rgba=crop_256,
            expected_patch_64_rgba=patch_before,
            current_patch_64_rgba=patch_after,
        )

        if not res.can_click:
            if res.recovery_crop_png is not None:
                await self.provider.send_recovery_crop(call.call_id, res.recovery_crop_png, res.reason)
            if res.escalate and self._last_frame_jpeg is not None:
                self.escalations_triggered += 1
                try:
                    plan = await self.provider.escalate(
                        frame_jpeg=self._last_frame_jpeg,
                        goal=f"Resolve target {label!r} in window {window!r}",
                        model=self.config.models.escalation_model,
                        context={"anchor": [anchor_x, anchor_y], "reason": res.reason},
                    )
                    resp = {
                        "status": res.status,
                        "reason": res.reason,
                        "escalated_to": plan.model,
                        "steps": plan.steps,
                    }
                except Exception as exc:
                    logger.warning("Escalation to %s failed: %s", self.config.models.escalation_model, exc)
                    resp = {
                        "status": res.status,
                        "reason": res.reason,
                        "escalation_error": str(exc),
                        "attempts_on_target": res.attempts_on_target,
                    }
            else:
                resp = {
                    "status": res.status,
                    "reason": res.reason,
                    "attempts_on_target": res.attempts_on_target,
                }
            self._record_action_trace(frame_id, cap_ms, enc_ms, 0.0, t0, resp)
            return resp

        inject_ms = 0.0
        if self.input_executor is not None:
            inject_ms = self.input_executor.click(
                res.x,
                res.y,
                button=button,
                double=double,
                dry_run=self.config.safety.dry_run,
                label=label,
            )

        resp = {
            "status": "dry_run_click" if self.config.safety.dry_run else "clicked",
            "resolution": res.status,
            "x": res.x,
            "y": res.y,
            "snap_distance_px": round(res.snap_distance_px, 2),
            "confidence": round(res.confidence, 3),
        }
        self._record_action_trace(frame_id, cap_ms, enc_ms, inject_ms, t0, resp)
        return resp

    def record_trace(
        self,
        *,
        frame_id: int,
        capture_ms: float,
        encode_ms: float,
        ws_rtt_ms: float | None,
        inject_ms: float,
        action: dict[str, Any],
        local_overhead_ms: float | None = None,
    ) -> StageTraceEntry:
        overhead = local_overhead_ms if local_overhead_ms is not None else (capture_ms + encode_ms + inject_ms)
        entry = StageTraceEntry(
            frame_id=frame_id,
            capture_ms=round(capture_ms, 3),
            encode_ms=round(encode_ms, 3),
            ws_rtt_ms=round(ws_rtt_ms, 3) if ws_rtt_ms is not None else None,
            inject_ms=round(inject_ms, 3),
            local_overhead_ms=round(overhead, 3),
            action_json=json.dumps(action, separators=(",", ":")),
        )
        self.trace_ring.append(entry)
        return entry

    def _record_action_trace(
        self,
        frame_id: int,
        capture_ms: float,
        encode_ms: float,
        inject_ms: float,
        t0: float,
        resp: dict[str, Any],
    ) -> None:
        total_ms = (time.perf_counter() - t0) * 1000.0
        self.record_trace(
            frame_id=frame_id,
            capture_ms=capture_ms,
            encode_ms=encode_ms,
            ws_rtt_ms=getattr(self.provider, "last_ws_rtt_ms", None),
            inject_ms=inject_ms,
            local_overhead_ms=total_ms,
            action=resp,
        )

    def dump_traces(self) -> list[dict[str, Any]]:
        """Export the bounded metadata-only trace ring buffer."""
        return [asdict(entry) for entry in self.trace_ring]

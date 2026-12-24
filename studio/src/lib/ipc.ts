import { invoke } from "@tauri-apps/api/core";
import type {
  MotionResult,
  OsEvent,
  SystemStatus,
  UiaDiffResult,
  WindowInfo,
} from "../types";

export const isTauriRuntime = (): boolean =>
  typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

async function call<T>(cmd: string, args?: Record<string, unknown>, fallback?: () => T): Promise<T> {
  if (isTauriRuntime()) {
    return invoke<T>(cmd, args);
  }
  if (fallback) return fallback();
  throw new Error(`Command ${cmd} requires Tauri desktop runtime`);
}

export const ipc = {
  getSystemStatus: (): Promise<SystemStatus> =>
    call("get_system_status", undefined, () => ({
      dpi_v2: true,
      capture_excluded: true,
      aborted: false,
      yielded: false,
      screen_w: 1920,
      screen_h: 1080,
      is_tauri: false,
    })),

  listWindows: (): Promise<WindowInfo[]> =>
    call("list_windows", undefined, () => [
      { hwnd: 101, title: "Visual Studio Code", class_name: "Chrome_WidgetWin_1", left: 0, top: 0, right: 1280, bottom: 720, pid: 4120, is_minimized: false, is_maximized: false, is_foreground: true },
      { hwnd: 204, title: "Paint", class_name: "MSPaintApp", left: 120, top: 80, right: 1180, bottom: 760, pid: 8832, is_minimized: false, is_maximized: false, is_foreground: false },
      { hwnd: 309, title: "Windows Terminal", class_name: "CASCADIA_HOSTING_WINDOW_CLASS", left: 200, top: 140, right: 1080, bottom: 680, pid: 5510, is_minimized: true, is_maximized: false, is_foreground: false },
    ]),

  focusWindow: (hwnd: number): Promise<boolean> =>
    call("focus_window", { hwnd }, () => true),

  manageWindow: (hwnd: number, action: string, x = 0, y = 0, w = 0, h = 0): Promise<boolean> =>
    call("manage_window", { hwnd, action, x, y, w, h }, () => true),

  pollOsEvents: (maxCount = 24): Promise<OsEvent[]> =>
    call("poll_os_events", { maxCount }, () => []),

  captureUiaDiff: (hwnd?: number, maxNodes = 160): Promise<UiaDiffResult> =>
    call("capture_uia_diff", { hwnd: hwnd ?? null, maxNodes }, () => ({
      window_title: "Paint (preview)",
      window_changed: true,
      added_count: 3,
      removed_count: 0,
      changed_count: 1,
      unchanged_count: 42,
      elapsed_ms: 4.2,
      compact_text:
        '@WINDOW "Paint"\n+ [#12] button "Brushes" [320,86,388,136] en=true\n+ [#13] button "Shapes" [402,86,472,136] en=true\n+ [#14] canvas "Canvas" [140,180,1140,700] en=true\n~ [#4] button "Save" enabled:false->true\n= unchanged: 42\n',
    })),

  runMotionDryRun: (kind: "bezier" | "arc" | "scroll" | "click", dryRun: boolean): Promise<MotionResult> =>
    call("run_motion_program", { kind, dryRun }, () => ({
      executed: !dryRun,
      dry_run: dryRun,
      ops_run: kind === "bezier" ? 24 : 32,
      ops_total: kind === "bezier" ? 24 : 32,
      elapsed_ms: dryRun ? 0.14 : 182.4,
      status: dryRun ? "dry_run_validated" : "completed",
    })),

  triggerAbort: (): Promise<number> =>
    call("trigger_abort", undefined, () => 0.042),

  resetAbort: (): Promise<void> =>
    call("reset_abort", undefined, () => undefined),

  setYielded: (val: boolean): Promise<void> =>
    call("set_yielded", { val }, () => undefined),

  getKeyPresence: (providers: string[]): Promise<Record<string, boolean>> =>
    call("get_key_presence", { providers }, () => ({
      groq: true,
      openrouter: true,
      gemini: true,
      openai: false,
      anthropic: false,
      hf: false,
    })),

  saveApiKey: (provider: string, value: string): Promise<boolean> =>
    call("save_api_key", { provider, value }, () => value.trim().length > 0),

  deleteApiKey: (provider: string): Promise<boolean> =>
    call("delete_api_key", { provider }, () => true),

  clipboardGet: (): Promise<string> =>
    call("clipboard_get_text", undefined, () => "(preview mode)"),

  clipboardSet: (text: string): Promise<boolean> =>
    call("clipboard_set_text", { text }, () => true),
};

export type NavTab = "stage" | "models" | "skills" | "inspector" | "settings";
export type AgentState = "idle" | "running" | "yielded" | "aborted";

export interface SystemStatus {
  dpi_v2: boolean;
  capture_excluded: boolean;
  aborted: boolean;
  yielded: boolean;
  screen_w: number;
  screen_h: number;
  is_tauri: boolean;
}

export interface WindowInfo {
  hwnd: number;
  title: string;
  class_name: string;
  left: number;
  top: number;
  right: number;
  bottom: number;
  pid: number;
  is_minimized: boolean;
  is_maximized: boolean;
  is_foreground: boolean;
}

export interface OsEvent {
  seq: number;
  kind: string;
  hwnd: number;
  title: string;
  class_name: string;
  timestamp_ms: number;
}

export interface UiaDiffResult {
  window_title: string;
  window_changed: boolean;
  added_count: number;
  removed_count: number;
  changed_count: number;
  unchanged_count: number;
  compact_text: string;
  elapsed_ms: number;
}

export interface MotionResult {
  executed: boolean;
  dry_run: boolean;
  ops_run: number;
  ops_total: number;
  elapsed_ms: number;
  status: string;
}

export interface ActivityEntry {
  id: number;
  time: string;
  kind: "cmd" | "heard" | "event" | "uia" | "motion" | "ok" | "warn" | "err";
  text: string;
}

export interface SettingsState {
  theme: "obsidian" | "graphite" | "midnight";
  accent: string;
  blurPx: number;
  reducedMotion: boolean;
  dryRun: boolean;
  autoYield: boolean;
  autoCalibrateVad: boolean;
  bargeIn: boolean;
  startMinimized: boolean;
  mcpServerEnabled: boolean;
  webSearchEnabled: boolean;
  maxSessionMinutes: number;
  maxSessionUsd: number;
}

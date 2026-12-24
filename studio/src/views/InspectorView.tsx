import { useState } from "react";
import { AppWindow, GitCompare, Maximize2, Minimize2, Move, RefreshCw, X } from "lucide-react";
import { ipc } from "../lib/ipc";
import type { UiaDiffResult, WindowInfo } from "../types";

interface Props {
  dryRun: boolean;
  onLog: (msg: string, kind?: "uia" | "motion" | "ok" | "err") => void;
}

export function InspectorView({ dryRun, onLog }: Props) {
  const [windows, setWindows] = useState<WindowInfo[]>([]);
  const [diff, setDiff] = useState<UiaDiffResult | null>(null);

  const loadWindows = async () => {
    try {
      const list = await ipc.listWindows();
      setWindows(list);
      onLog(`Listed ${list.length} active top-level windows.`, "ok");
    } catch (e) {
      onLog(`list_windows failed: ${String(e)}`, "err");
    }
  };

  const runDiff = async (hwnd?: number) => {
    try {
      const d = await ipc.captureUiaDiff(hwnd);
      setDiff(d);
      onLog(`UIA diff: +${d.added_count} ~${d.changed_count} -${d.removed_count} (${d.elapsed_ms.toFixed(1)} ms)`, "uia");
    } catch (e) {
      onLog(`capture_uia_diff failed: ${String(e)}`, "err");
    }
  };

  const testMotion = async (kind: "bezier" | "arc" | "scroll" | "click") => {
    try {
      const r = await ipc.runMotionDryRun(kind, dryRun);
      onLog(`Motion VM [${kind}]: ${r.status} · ${r.ops_run}/${r.ops_total} ops in ${r.elapsed_ms.toFixed(2)} ms`, "motion");
    } catch (e) {
      onLog(`Motion VM failed: ${String(e)}`, "err");
    }
  };

  return (
    <div className="grid grid-cols-12 gap-4">
      <div className="col-span-12 lg:col-span-6 glass rounded-2xl p-4 flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-wider text-[#8292ab] flex items-center gap-2">
            <AppWindow className="w-4 h-4 text-[#5e8bff]" />
            Windows Manager
          </span>
          <button
            onClick={() => void loadWindows()}
            className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white/8 hover:bg-white/14 text-xs text-white cursor-pointer"
          >
            <RefreshCw className="w-3 h-3" />
            Refresh
          </button>
        </div>

        <div className="space-y-2 max-h-[300px] overflow-y-auto">
          {windows.length === 0 && (
            <div className="text-xs text-[#6d7f9a] py-6 text-center">Click Refresh to enumerate real Win32 windows</div>
          )}
          {windows.map((w) => (
            <div key={w.hwnd} className="rounded-xl bg-[#090d14]/75 border border-white/6 px-3 py-2 flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-xs font-medium text-white truncate">{w.title}</div>
                <div className="mono text-[10px] text-[#6d7f9a]">
                  hwnd={w.hwnd} · {w.right - w.left}x{w.bottom - w.top}
                  {w.is_foreground ? " · FG" : ""}
                </div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <button onClick={() => void runDiff(w.hwnd)} title="UIA Diff" className="p-1.5 rounded-lg bg-white/6 hover:bg-[#5e8bff]/25 text-[#9dbaff] cursor-pointer"><GitCompare className="w-3 h-3" /></button>
                <button onClick={() => void ipc.focusWindow(w.hwnd)} title="Focus" className="p-1.5 rounded-lg bg-white/6 hover:bg-white/14 text-[#dce5f5] cursor-pointer"><Move className="w-3 h-3" /></button>
                <button onClick={() => void ipc.manageWindow(w.hwnd, "minimize")} title="Minimize" className="p-1.5 rounded-lg bg-white/6 hover:bg-white/14 text-[#dce5f5] cursor-pointer"><Minimize2 className="w-3 h-3" /></button>
                <button onClick={() => void ipc.manageWindow(w.hwnd, "maximize")} title="Maximize" className="p-1.5 rounded-lg bg-white/6 hover:bg-white/14 text-[#dce5f5] cursor-pointer"><Maximize2 className="w-3 h-3" /></button>
                <button onClick={() => void ipc.manageWindow(w.hwnd, "close")} title="Close" className="p-1.5 rounded-lg bg-white/6 hover:bg-[#ff5c66]/25 text-[#ff7c84] cursor-pointer"><X className="w-3 h-3" /></button>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="col-span-12 lg:col-span-6 space-y-4">
        <div className="glass rounded-2xl p-4">
          <div className="flex items-center justify-between mb-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-[#8292ab]">
              Differential UIA Graph
            </span>
            <button
              onClick={() => void runDiff()}
              className="px-2.5 py-1 rounded-lg bg-[#5e8bff] hover:bg-[#739cff] text-xs font-semibold text-white cursor-pointer"
            >
              Diff Active Window
            </button>
          </div>
          <pre className="mono text-[11px] bg-[#06090e] border border-white/8 rounded-xl p-3 overflow-x-auto max-h-[190px] text-[#a7f3d0] whitespace-pre-wrap">
            {diff ? diff.compact_text : "No UIA snapshot yet — click Diff Active Window."}
          </pre>
        </div>

        <div className="glass rounded-2xl p-4">
          <div className="flex items-center justify-between mb-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-[#8292ab]">
              Motion VM ({dryRun ? "Dry-Run" : "Live"})
            </span>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            {(["bezier", "arc", "scroll", "click"] as const).map((k) => (
              <button
                key={k}
                onClick={() => void testMotion(k)}
                className="py-2 rounded-xl bg-white/6 hover:bg-[#5e8bff]/25 border border-white/10 text-xs font-semibold text-[#dce5f5] capitalize cursor-pointer transition-colors"
              >
                Test {k}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

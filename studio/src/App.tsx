import { useEffect, useState } from "react";
import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import {
  Activity,
  Bot,
  Cpu,
  OctagonX,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings,
  Sparkles,
  Workflow,
} from "lucide-react";
import { BeamButton } from "./components/BeamButton";
import { CommandPalette } from "./components/CommandPalette";
import { MiniHud } from "./components/MiniHud";
import { Title3D } from "./components/Title3D";
import { WarpFieldCanvas } from "./components/WarpFieldCanvas";
import { ipc } from "./lib/ipc";
import type { ActivityEntry, AgentState, NavTab, SettingsState, SystemStatus } from "./types";
import { InspectorView } from "./views/InspectorView";
import { ModelsView } from "./views/ModelsView";
import { SettingsView } from "./views/SettingsView";
import { SkillsView } from "./views/SkillsView";
import { StageView } from "./views/StageView";

const NAV_ITEMS: { id: NavTab; label: string; icon: typeof Activity }[] = [
  { id: "stage", label: "Live Stage", icon: Activity },
  { id: "models", label: "Models & Keys", icon: Cpu },
  { id: "skills", label: "Skills & Auto", icon: Workflow },
  { id: "inspector", label: "OS Inspector", icon: Bot },
  { id: "settings", label: "Settings", icon: Settings },
];

const nowStamp = () =>
  new Date().toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });

export default function App() {
  const [tab, setTab] = useState<NavTab>("stage");
  const [collapsed, setCollapsed] = useState(false);
  const [state, setState] = useState<AgentState>("idle");
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [showHud, setShowHud] = useState(false);
  const [sys, setSys] = useState<SystemStatus>({
    dpi_v2: true,
    capture_excluded: true,
    aborted: false,
    yielded: false,
    screen_w: 1920,
    screen_h: 1080,
    is_tauri: false,
  });
  const [settings, setSettings] = useState<SettingsState>({
    theme: "obsidian",
    accent: "#98a4f7",
    blurPx: 20,
    reducedMotion: false,
    dryRun: true,
    autoYield: true,
    autoCalibrateVad: true,
    bargeIn: true,
    startMinimized: false,
    mcpServerEnabled: false,
    webSearchEnabled: true,
    maxSessionMinutes: 15,
    maxSessionUsd: 0.5,
  });
  const [activity, setActivity] = useState<ActivityEntry[]>([
    { id: 1, time: nowStamp(), kind: "ok", text: "open-skydive v2 studio ready · Ctrl+K opens Command Palette" },
    { id: 2, time: nowStamp(), kind: "uia", text: "Differential UIA Graph & Motion VM wired (dry-run default)" },
  ]);

  const pushLog = (text: string, kind: ActivityEntry["kind"] = "event") => {
    setActivity((prev) => [{ id: Date.now() + Math.random(), time: nowStamp(), kind, text }, ...prev].slice(0, 80));
  };

  useEffect(() => {
    document.documentElement.style.setProperty("--accent", settings.accent);
    document.documentElement.style.setProperty("--blur", `${settings.blurPx}px`);
  }, [settings.accent, settings.blurPx]);

  useEffect(() => {
    void ipc.getSystemStatus().then((s) => {
      setSys(s);
      if (s.aborted) setState("aborted");
      else if (s.yielded) setState("yielded");
    });
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleAbort = async () => {
    const ms = await ipc.triggerAbort();
    setState("aborted");
    pushLog(`ABORT triggered in ${ms.toFixed(3)} ms — keys & mouse buttons released`, "err");
  };

  const handleStart = async () => {
    await ipc.resetAbort();
    await ipc.setYielded(false);
    setState("running");
    pushLog(`Runtime started (${settings.dryRun ? "DRY-RUN" : "LIVE INPUT"})`, "ok");
  };

  const handleStop = () => {
    setState("idle");
    pushLog("Runtime stopped cleanly.", "warn");
  };

  const handleYieldToggle = async () => {
    const next = state !== "yielded";
    await ipc.setYielded(next);
    setState(next ? "yielded" : "running");
    pushLog(next ? "Human-First Yield active — cursor control paused." : "Resumed runtime.", next ? "warn" : "ok");
  };

  const handleInspectUia = async () => {
    const d = await ipc.captureUiaDiff();
    pushLog(`UIA diff "${d.window_title}": +${d.added_count} ~${d.changed_count} -${d.removed_count} (${d.elapsed_ms.toFixed(1)} ms)`, "uia");
  };

  const stateMeta = {
    idle: { label: "IDLE", color: "#8292ab", bg: "rgba(130,146,171,0.14)" },
    running: { label: "RUNNING", color: "#2dd480", bg: "rgba(45,212,128,0.14)" },
    yielded: { label: "YIELDED", color: "#f6b33d", bg: "rgba(246,179,61,0.16)" },
    aborted: { label: "ABORTED", color: "#ff5c66", bg: "rgba(255,92,102,0.18)" },
  }[state];

  return (
    <MotionConfig reducedMotion={settings.reducedMotion ? "always" : "user"}>
      <WarpFieldCanvas speed={state === "running" ? 15.0 : 4.5} />
      <div className="relative z-10 h-screen w-screen flex overflow-hidden p-3 gap-3">
        {/* Sidebar */}
        <motion.aside
          animate={{ width: collapsed ? 68 : 222 }}
          transition={{ type: "spring", stiffness: 360, damping: 34 }}
          className="glass rounded-2xl flex flex-col p-3 shrink-0"
        >
          <div className="flex items-center justify-between px-1.5 mb-5">
            <div className="flex items-center gap-2.5 overflow-hidden">
              <span
                className="w-3 h-3 rounded-full shrink-0"
                style={{ background: settings.accent, boxShadow: `0 0 14px ${settings.accent}` }}
              />
              {!collapsed && (
                <div className="leading-tight">
                  <div className="text-sm font-bold tracking-tight text-white">open-skydive</div>
                  <div className="mono text-[9px] text-[#74849d]">v2 STUDIO</div>
                </div>
              )}
            </div>
            <button
              onClick={() => setCollapsed((v) => !v)}
              className="p-1.5 rounded-lg hover:bg-white/8 text-[#8292ab] cursor-pointer"
            >
              {collapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
            </button>
          </div>

          <nav className="flex-1 space-y-1">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => setTab(item.id)}
                  className={`relative w-full flex items-center gap-3 px-2.5 py-2.5 rounded-xl text-sm font-medium transition-colors cursor-pointer ${
                    active ? "text-white" : "text-[#8292ab] hover:text-[#dbe5f5]"
                  }`}
                >
                  {active && (
                    <motion.span
                      layoutId="nav-pill"
                      transition={{ type: "spring", stiffness: 460, damping: 34 }}
                      className="absolute inset-0 rounded-xl border border-white/15"
                      style={{ background: `linear-gradient(135deg, ${settings.accent}33, rgba(255,255,255,0.05))` }}
                    />
                  )}
                  <Icon className="w-4 h-4 relative z-10 shrink-0" />
                  {!collapsed && <span className="relative z-10 truncate">{item.label}</span>}
                </button>
              );
            })}
          </nav>

          <button
            onClick={() => setShowHud((v) => !v)}
            className="mt-2 w-full flex items-center justify-center gap-2 py-2 rounded-xl bg-white/6 hover:bg-white/12 text-xs text-[#cbd7ea] border border-white/10 transition-colors cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5" />
            {!collapsed && (showHud ? "Hide Mini HUD" : "Mini HUD")}
          </button>
        </motion.aside>

        {/* Main Column */}
        <div className="flex-1 flex flex-col gap-3 min-w-0">
          {/* Top Bar */}
          <header className="glass rounded-2xl px-4 py-1.5 flex items-center justify-between gap-3">
            <div className="flex items-center gap-3 min-w-0">
              <Title3D text="open-skydive" width={205} height={44} />
              <span className="hidden xl:inline text-xs font-medium text-[#8b94b3] border-l border-white/10 pl-3">
                {NAV_ITEMS.find((n) => n.id === tab)?.label}
              </span>
              <span
                className="mono text-[10px] font-semibold px-2.5 py-0.5 rounded-full"
                style={{ color: stateMeta.color, background: stateMeta.bg }}
              >
                ● {stateMeta.label}
              </span>
              {!sys.is_tauri && (
                <span className="mono text-[10px] px-2 py-0.5 rounded-full bg-white/6 text-[#8292ab]">
                  UI PREVIEW
                </span>
              )}
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <button
                onClick={() => setPaletteOpen(true)}
                className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-white/6 hover:bg-white/12 border border-white/10 text-xs text-[#9cb0cb] cursor-pointer transition-colors"
              >
                <Search className="w-3.5 h-3.5" />
                <span className="hidden sm:inline">Command</span>
                <span className="mono text-[10px] px-1.5 py-0.2 rounded bg-black/40">Ctrl+K</span>
              </button>

              <span className="mono hidden md:inline-flex items-center text-[10px] px-2.5 py-1 rounded-full bg-[#2dd480]/12 text-[#49e396]">
                {sys.capture_excluded ? "● HIDDEN" : "○ VISIBLE"}
              </span>

              <button
                onClick={() => setSettings((s) => ({ ...s, dryRun: !s.dryRun }))}
                className={`mono text-[10px] font-semibold px-2.5 py-1 rounded-full cursor-pointer transition-colors ${
                  settings.dryRun
                    ? "bg-[#f6b33d]/18 text-[#ffd27f]"
                    : "bg-[#2dd480]/18 text-[#49e396]"
                }`}
              >
                {settings.dryRun ? "● DRY-RUN" : "● LIVE"}
              </button>

              <BeamButton tone="danger" speed={2.6} onClick={() => void handleAbort()}>
                <OctagonX className="w-3.5 h-3.5 text-[#ff5c66]" />
                ABORT
              </BeamButton>
            </div>
          </header>

          {/* Animated View Stage */}
          <main className="flex-1 overflow-y-auto pr-0.5 min-h-0">
            <AnimatePresence mode="wait">
              <motion.div
                key={tab}
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -6 }}
                transition={{ duration: 0.18, ease: "easeOut" }}
                className="h-full"
              >
                {tab === "stage" && (
                  <StageView
                    state={state}
                    dryRun={settings.dryRun}
                    activity={activity}
                    onStart={() => void handleStart()}
                    onStop={handleStop}
                    onYieldToggle={() => void handleYieldToggle()}
                    onCommand={(cmd) => pushLog(`> ${cmd}`, "cmd")}
                    onInspectUia={() => void handleInspectUia()}
                  />
                )}
                {tab === "models" && <ModelsView onLog={pushLog} />}
                {tab === "skills" && <SkillsView onLog={pushLog} />}
                {tab === "inspector" && <InspectorView dryRun={settings.dryRun} onLog={pushLog} />}
                {tab === "settings" && (
                  <SettingsView
                    settings={settings}
                    onChange={(patch) => setSettings((s) => ({ ...s, ...patch }))}
                  />
                )}
              </motion.div>
            </AnimatePresence>
          </main>
        </div>

        <CommandPalette
          open={paletteOpen}
          onClose={() => setPaletteOpen(false)}
          onNavigate={setTab}
          onAbort={() => void handleAbort()}
          onToggleDryRun={() => setSettings((s) => ({ ...s, dryRun: !s.dryRun }))}
          onToggleHud={() => setShowHud((v) => !v)}
          dryRun={settings.dryRun}
        />

        <AnimatePresence>
          {showHud && (
            <MiniHud
              state={state}
              stepText={activity[0]?.text ?? "Standing by"}
              onAbort={() => void handleAbort()}
              onYieldToggle={() => void handleYieldToggle()}
              onClose={() => setShowHud(false)}
            />
          )}
        </AnimatePresence>
      </div>
    </MotionConfig>
  );
}

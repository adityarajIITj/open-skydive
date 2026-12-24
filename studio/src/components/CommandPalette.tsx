import { useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  Bot,
  Cpu,
  OctagonX,
  Search,
  Settings,
  Shield,
  Sparkles,
  Workflow,
} from "lucide-react";
import type { NavTab } from "../types";

interface Props {
  open: boolean;
  onClose: () => void;
  onNavigate: (tab: NavTab) => void;
  onAbort: () => void;
  onToggleDryRun: () => void;
  onToggleHud: () => void;
  dryRun: boolean;
}

export function CommandPalette({
  open,
  onClose,
  onNavigate,
  onAbort,
  onToggleDryRun,
  onToggleHud,
  dryRun,
}: Props) {
  const [query, setQuery] = useState("");

  useEffect(() => {
    if (open) setQuery("");
  }, [open]);

  const actions = useMemo(
    () => [
      { id: "stage", label: "Go to Live Stage", hint: "View", icon: Activity, run: () => onNavigate("stage") },
      { id: "models", label: "Go to Providers & Routing", hint: "View", icon: Cpu, run: () => onNavigate("models") },
      { id: "skills", label: "Go to Skills & Automations", hint: "View", icon: Workflow, run: () => onNavigate("skills") },
      { id: "inspector", label: "Go to OS Events & UIA Diff", hint: "View", icon: Bot, run: () => onNavigate("inspector") },
      { id: "settings", label: "Go to Settings Hub", hint: "View", icon: Settings, run: () => onNavigate("settings") },
      { id: "hud", label: "Toggle Floating Mini HUD", hint: "Overlay", icon: Sparkles, run: onToggleHud },
      { id: "dry", label: dryRun ? "Switch to Live Input Mode" : "Switch to Dry-Run Mode", hint: "Safety", icon: Shield, run: onToggleDryRun },
      { id: "abort", label: "Emergency ABORT (Release All)", hint: "Ctrl+Shift+X", icon: OctagonX, run: onAbort },
    ],
    [dryRun, onAbort, onNavigate, onToggleDryRun, onToggleHud],
  );

  const filtered = actions.filter((a) =>
    a.label.toLowerCase().includes(query.trim().toLowerCase()),
  );

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-start justify-center pt-[14vh] bg-black/55 backdrop-blur-sm"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          onClick={onClose}
        >
          <motion.div
            className="glass-hi w-[520px] max-w-[92vw] rounded-2xl overflow-hidden"
            initial={{ opacity: 0, scale: 0.94, y: -12 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: -8 }}
            transition={{ type: "spring", stiffness: 420, damping: 32 }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-3 px-4 py-3 border-b border-white/10">
              <Search className="w-4 h-4 text-[#8292ab]" />
              <input
                autoFocus
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") onClose();
                  if (e.key === "Enter" && filtered[0]) {
                    filtered[0].run();
                    onClose();
                  }
                }}
                placeholder="Jump to view, toggle safety, or run action..."
                className="w-full bg-transparent outline-none text-sm text-white placeholder:text-[#667691]"
              />
              <span className="mono text-[10px] px-1.5 py-0.5 rounded bg-white/8 text-[#8292ab]">ESC</span>
            </div>
            <div className="p-2 max-h-[320px] overflow-y-auto">
              {filtered.map((item) => {
                const Icon = item.icon;
                const isDanger = item.id === "abort";
                return (
                  <button
                    key={item.id}
                    onClick={() => {
                      item.run();
                      onClose();
                    }}
                    className={`w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-left text-sm transition-colors cursor-pointer ${
                      isDanger
                        ? "hover:bg-[#ff5c66]/20 text-[#ff878f]"
                        : "hover:bg-white/8 text-[#dce5f5]"
                    }`}
                  >
                    <span className="flex items-center gap-3">
                      <Icon className="w-4 h-4 opacity-80" />
                      {item.label}
                    </span>
                    <span className="mono text-[10px] text-[#74849d]">{item.hint}</span>
                  </button>
                );
              })}
              {filtered.length === 0 && (
                <div className="py-6 text-center text-xs text-[#667691]">No matching actions</div>
              )}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

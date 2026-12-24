import { motion } from "framer-motion";
import { Hand, OctagonX, Play, X } from "lucide-react";
import type { AgentState } from "../types";

interface Props {
  state: AgentState;
  stepText: string;
  onAbort: () => void;
  onYieldToggle: () => void;
  onClose: () => void;
}

export function MiniHud({ state, stepText, onAbort, onYieldToggle, onClose }: Props) {
  const dotColor =
    state === "running"
      ? "#2dd480"
      : state === "yielded"
        ? "#f6b33d"
        : state === "aborted"
          ? "#ff5c66"
          : "#5e8bff";

  return (
    <motion.div
      drag
      dragMomentum={false}
      initial={{ opacity: 0, y: 20, scale: 0.9 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, y: 16, scale: 0.9 }}
      transition={{ type: "spring", stiffness: 380, damping: 28 }}
      className="fixed bottom-5 right-5 z-40 glass-hi rounded-full px-3.5 py-2 flex items-center gap-3 cursor-grab active:cursor-grabbing"
    >
      <motion.span
        className="w-2.5 h-2.5 rounded-full shrink-0"
        style={{ background: dotColor, boxShadow: `0 0 12px ${dotColor}` }}
        animate={state === "running" ? { scale: [1, 1.3, 1], opacity: [1, 0.7, 1] } : { scale: 1 }}
        transition={{ repeat: Infinity, duration: 1.6 }}
      />

      <div className="flex items-end gap-[2px] h-3.5">
        {[0.4, 0.9, 0.6, 1.0, 0.5].map((h, i) => (
          <motion.span
            key={i}
            className="w-[2.5px] rounded-full bg-[#5e8bff]"
            animate={
              state === "running"
                ? { height: [`${h * 6}px`, `${h * 14}px`, `${h * 5}px`] }
                : { height: "4px" }
            }
            transition={{ repeat: Infinity, duration: 0.8 + i * 0.12, ease: "easeInOut" }}
          />
        ))}
      </div>

      <span className="text-xs text-[#dce5f5] max-w-[170px] truncate">{stepText}</span>

      <button
        onClick={onYieldToggle}
        title={state === "yielded" ? "Resume" : "Yield control"}
        className="p-1.5 rounded-full bg-white/8 hover:bg-white/15 text-[#cbd7ea] transition-colors cursor-pointer"
      >
        {state === "yielded" ? <Play className="w-3.5 h-3.5" /> : <Hand className="w-3.5 h-3.5" />}
      </button>

      <button
        onClick={onAbort}
        title="Emergency Abort"
        className="p-1.5 rounded-full bg-[#ff5c66]/20 hover:bg-[#ff5c66]/35 text-[#ff737c] transition-colors cursor-pointer"
      >
        <OctagonX className="w-3.5 h-3.5" />
      </button>

      <button
        onClick={onClose}
        title="Hide Mini HUD"
        className="p-1 rounded-full hover:bg-white/10 text-[#6d7f9a] transition-colors cursor-pointer"
      >
        <X className="w-3 h-3" />
      </button>
    </motion.div>
  );
}

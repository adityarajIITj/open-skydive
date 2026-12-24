import type { ReactNode } from "react";
import { motion } from "framer-motion";

interface Props {
  children: ReactNode;
  onClick?: () => void;
  className?: string;
  tone?: "accent" | "danger" | "ok";
  speed?: number;
}

const CONICS = {
  accent: "conic-gradient(from 0deg, transparent 0%, #5e8bff 25%, #2dd480 50%, transparent 75%)",
  danger: "conic-gradient(from 0deg, transparent 0%, #ff5c66 30%, #ff9aa1 55%, transparent 80%)",
  ok: "conic-gradient(from 0deg, transparent 0%, #2dd480 30%, #6fd9ff 55%, transparent 80%)",
};

/** Magic UI / Aceternity style rotating conic-border beam button with spring press physics. */
export function BeamButton({
  children,
  onClick,
  className = "",
  tone = "accent",
  speed = 3.6,
}: Props) {
  return (
    <motion.button
      whileHover={{ scale: 1.025 }}
      whileTap={{ scale: 0.97 }}
      onClick={onClick}
      className={`relative p-[1.5px] rounded-xl overflow-hidden cursor-pointer group ${className}`}
    >
      <motion.span
        className="absolute inset-[-150%] pointer-events-none"
        style={{ background: CONICS[tone] }}
        animate={{ rotate: 360 }}
        transition={{ repeat: Infinity, duration: speed, ease: "linear" }}
      />
      <span className="relative z-10 flex items-center justify-center gap-2 rounded-[10.5px] bg-[#0c111b]/95 group-hover:bg-[#131b2b]/95 px-4 py-2 text-xs font-semibold text-white transition-colors">
        {children}
      </span>
    </motion.button>
  );
}

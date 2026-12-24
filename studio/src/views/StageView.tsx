import { useState } from "react";
import { motion } from "framer-motion";
import {
  Eye,
  Hand,
  Mic,
  MicOff,
  Play,
  Send,
  Sparkles,
  Square,
  Zap,
} from "lucide-react";
import { BeamButton } from "../components/BeamButton";
import { Orb3D } from "../components/Orb3D";
import { SpotlightCard } from "../components/SpotlightCard";
import type { ActivityEntry, AgentState } from "../types";

interface Props {
  state: AgentState;
  dryRun: boolean;
  activity: ActivityEntry[];
  onStart: () => void;
  onStop: () => void;
  onYieldToggle: () => void;
  onCommand: (cmd: string) => void;
  onInspectUia: () => void;
}

const LOG_COLORS: Record<ActivityEntry["kind"], string> = {
  cmd: "text-[#7fb0ff]",
  heard: "text-[#c9a3ff]",
  event: "text-[#6fd9ff]",
  uia: "text-[#90e5c8]",
  motion: "text-[#ffd37a]",
  ok: "text-[#2dd480]",
  warn: "text-[#f6b33d]",
  err: "text-[#ff6f78]",
};

export function StageView({
  state,
  dryRun,
  activity,
  onStart,
  onStop,
  onYieldToggle,
  onCommand,
  onInspectUia,
}: Props) {
  const [input, setInput] = useState("");
  const [micOn, setMicOn] = useState(true);
  const [showOverlay, setShowOverlay] = useState(true);

  const submit = () => {
    const trimmed = input.trim();
    if (!trimmed) return;
    onCommand(trimmed);
    setInput("");
  };

  return (
    <div className="grid grid-cols-12 gap-4 h-full min-h-0">
      {/* Left: Live Viewport + Voice */}
      <div className="col-span-12 lg:col-span-7 flex flex-col gap-4 min-h-0">
        <div className="glass rounded-2xl p-4 flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <span className="text-[11px] font-semibold tracking-wider text-[#8292ab] uppercase">
                Live Viewport
              </span>
              <span className="mono text-[10px] px-2 py-0.5 rounded-full bg-white/6 text-[#9eb0cb]">
                1280x720 · Diff-gated
              </span>
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={() => setShowOverlay((v) => !v)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-medium transition-colors cursor-pointer ${
                  showOverlay
                    ? "bg-[#5e8bff]/20 text-[#9dbaff] border border-[#5e8bff]/35"
                    : "bg-white/5 text-[#8292ab] border border-white/10"
                }`}
              >
                <Eye className="w-3.5 h-3.5" />
                Set-of-Marks
              </button>
              <button
                onClick={onInspectUia}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-medium bg-white/6 hover:bg-white/12 text-[#dce5f5] border border-white/10 transition-colors cursor-pointer"
              >
                <Zap className="w-3.5 h-3.5" />
                UIA Diff
              </button>
            </div>
          </div>

          {/* Animated preview surface */}
          <div className="relative aspect-video rounded-xl overflow-hidden bg-[#05070b] border border-white/10">
            <div
              className="absolute inset-0 opacity-30"
              style={{
                backgroundImage:
                  "linear-gradient(rgba(148,163,184,0.08) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,0.08) 1px, transparent 1px)",
                backgroundSize: "32px 32px",
              }}
            />

            {showOverlay && (
              <>
                <motion.div
                  initial={{ opacity: 0, scale: 0.96 }}
                  animate={{ opacity: 1, scale: 1 }}
                  className="absolute left-[14%] top-[18%] w-[22%] h-[14%] rounded-lg border border-[#5e8bff]/70 bg-[#5e8bff]/10"
                >
                  <span className="mono absolute -top-2.5 left-1.5 text-[9px] px-1.5 py-[1px] rounded bg-[#5e8bff] text-white font-semibold">
                    #12 Brushes
                  </span>
                </motion.div>
                <motion.div
                  initial={{ opacity: 0, scale: 0.96 }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={{ delay: 0.08 }}
                  className="absolute left-[40%] top-[18%] w-[19%] h-[14%] rounded-lg border border-[#2dd480]/70 bg-[#2dd480]/10"
                >
                  <span className="mono absolute -top-2.5 left-1.5 text-[9px] px-1.5 py-[1px] rounded bg-[#2dd480] text-[#05140c] font-semibold">
                    #13 Shapes
                  </span>
                </motion.div>
                <svg className="absolute inset-0 w-full h-full pointer-events-none" viewBox="0 0 640 360">
                  <motion.path
                    d="M 160 220 C 230 120, 390 120, 480 230"
                    fill="none"
                    stroke="#5e8bff"
                    strokeWidth="2.5"
                    strokeDasharray="6 6"
                    initial={{ pathLength: 0, opacity: 0 }}
                    animate={{ pathLength: 1, opacity: 0.85 }}
                    transition={{ duration: 1.4, repeat: Infinity, repeatType: "reverse", ease: "easeInOut" }}
                  />
                  <motion.circle
                    r="5"
                    fill="#2dd480"
                    animate={{ cx: [160, 320, 480], cy: [220, 145, 230] }}
                    transition={{ duration: 2.4, repeat: Infinity, ease: "easeInOut" }}
                  />
                </svg>
              </>
            )}

            <div className="absolute bottom-3 left-3 right-3 flex items-center justify-between">
              <span className="mono text-[10px] px-2.5 py-1 rounded-lg bg-black/65 backdrop-blur border border-white/10 text-[#b7c5dc]">
                {dryRun ? "PREVIEW · Motion VM simulated" : "LIVE · SendInput armed"}
              </span>
              <span className="mono text-[10px] px-2.5 py-1 rounded-lg bg-black/65 backdrop-blur border border-white/10 text-[#2dd480]">
                WDA_EXCLUDEFROMCAPTURE
              </span>
            </div>
          </div>

          {/* Command Palette Inline Bar */}
          <div className="focus-ring flex items-center gap-2.5 rounded-xl bg-[#090d14]/90 border border-white/10 px-3 py-2 transition-all">
            <Sparkles className="w-4 h-4 text-[#5e8bff] shrink-0" />
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
              placeholder="Ask open-skydive to control any app, run a skill, or sketch a Motion VM path..."
              className="w-full bg-transparent outline-none text-sm text-white placeholder:text-[#5d6c85]"
            />
            <button
              onClick={submit}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#5e8bff] hover:bg-[#739cff] text-white text-xs font-semibold transition-colors cursor-pointer shrink-0"
            >
              <Send className="w-3.5 h-3.5" />
              Run
            </button>
          </div>
        </div>

        {/* Audio & Controls Bar + Real Three.js 3D Shader Orb */}
        <SpotlightCard className="rounded-2xl p-4">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-4">
              <Orb3D state={state} size={116} />
              <div className="flex flex-col gap-2">
                <div className="flex items-center gap-2">
                  {state === "running" || state === "yielded" ? (
                    <button
                      onClick={onStop}
                      className="flex items-center gap-2 px-4 py-2 rounded-xl bg-white/10 hover:bg-white/16 text-white text-xs font-semibold transition-colors cursor-pointer"
                    >
                      <Square className="w-3.5 h-3.5" />
                      Stop
                    </button>
                  ) : (
                    <BeamButton tone="ok" speed={3.2} onClick={onStart}>
                      <Play className="w-3.5 h-3.5 text-[#2dd480]" />
                      Start Runtime
                    </BeamButton>
                  )}
                  <button
                    onClick={onYieldToggle}
                    className={`flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border transition-colors cursor-pointer ${
                      state === "yielded"
                        ? "bg-[#f6b33d]/20 border-[#f6b33d]/40 text-[#ffd27f]"
                        : "bg-white/5 hover:bg-white/10 border-white/10 text-[#cbd7ea]"
                    }`}
                  >
                    <Hand className="w-3.5 h-3.5" />
                    {state === "yielded" ? "Resume" : "Yield"}
                  </button>
                </div>
                <span className="mono text-[10px] text-[#73849e]">
                  Three.js GLSL plasma orb · Fresnel rim + particle ring
                </span>
              </div>
            </div>

            <div className="flex items-center gap-3">
              <div className="flex items-end gap-[3px] h-5 px-2">
                {[0.35, 0.75, 1, 0.6, 0.85, 0.45, 0.7].map((amp, i) => (
                  <motion.span
                    key={i}
                    className="w-[3px] rounded-full bg-[#2dd480]"
                    animate={
                      micOn && state === "running"
                        ? { height: [`${amp * 6}px`, `${amp * 20}px`, `${amp * 5}px`] }
                        : { height: "4px", opacity: micOn ? 0.55 : 0.2 }
                    }
                    transition={{ repeat: Infinity, duration: 0.7 + i * 0.1, ease: "easeInOut" }}
                  />
                ))}
              </div>
              <button
                onClick={() => setMicOn((v) => !v)}
                className={`flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold border transition-colors cursor-pointer ${
                  micOn
                    ? "bg-[#2dd480]/15 border-[#2dd480]/35 text-[#49e396]"
                    : "bg-white/5 border-white/10 text-[#8292ab]"
                }`}
              >
                {micOn ? <Mic className="w-3.5 h-3.5" /> : <MicOff className="w-3.5 h-3.5" />}
                {micOn ? "Mic Live" : "Muted"}
              </button>
            </div>
          </div>
        </SpotlightCard>
      </div>

      {/* Right: Live Activity Stream */}
      <SpotlightCard className="col-span-12 lg:col-span-5 rounded-2xl p-4 min-h-[340px]" spotlightColor="rgba(45, 212, 128, 0.12)">
        <div className="flex items-center justify-between mb-3">
          <span className="text-[11px] font-semibold tracking-wider text-[#8292ab] uppercase">
            Live Stream
          </span>
          <span className="mono text-[10px] text-[#6d7f9a]">{activity.length} events</span>
        </div>
        <div className="flex-1 overflow-y-auto space-y-2 pr-1">
          {activity.map((item) => (
            <motion.div
              key={item.id}
              initial={{ opacity: 0, x: 8 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ type: "spring", stiffness: 420, damping: 32 }}
              className="rounded-xl bg-[#090d14]/75 border border-white/6 px-3 py-2 flex items-start gap-2.5"
            >
              <span className="mono text-[10px] text-[#5c6b84] pt-[1px] shrink-0">{item.time}</span>
              <span className={`mono text-[11px] leading-relaxed break-words ${LOG_COLORS[item.kind]}`}>
                {item.text}
              </span>
            </motion.div>
          ))}
        </div>
      </SpotlightCard>
    </div>
  );
}

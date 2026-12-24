import { useState } from "react";
import { motion } from "framer-motion";
import { Play, ShieldCheck, Workflow, Zap } from "lucide-react";

const INITIAL_SKILLS = [
  {
    id: "export-pdf",
    name: "Export Active Document to PDF",
    trigger: "Manual / Hotkey",
    anchors: "4 UIA fingerprints",
    confidence: 98,
    caps: ["keyboard", "ui_read"],
    tokens: "0 tokens",
    enabled: true,
  },
  {
    id: "dismiss-update",
    name: "Auto-Snooze Update Dialog",
    trigger: "Event: dialog_opened",
    anchors: "2 UIA fingerprints",
    confidence: 94,
    caps: ["mouse", "ui_read"],
    tokens: "0 tokens",
    enabled: true,
  },
  {
    id: "canvas-wireframe",
    name: "Motion VM Wireframe Sketch",
    trigger: "Manual / SDK",
    anchors: "Relative canvas rect",
    confidence: 91,
    caps: ["mouse", "motion_vm"],
    tokens: "0 tokens",
    enabled: false,
  },
];

export function SkillsView({ onLog }: { onLog: (msg: string, kind?: "ok" | "warn") => void }) {
  const [skills, setSkills] = useState(INITIAL_SKILLS);

  const toggle = (id: string) => {
    setSkills((list) => list.map((s) => (s.id === id ? { ...s, enabled: !s.enabled } : s)));
  };

  return (
    <div className="space-y-4">
      <div className="glass rounded-2xl p-5 flex items-center justify-between">
        <div>
          <h3 className="text-sm font-semibold text-white flex items-center gap-2">
            <Workflow className="w-4 h-4 text-[#5e8bff]" />
            Watch-Once Compiled Skills & Event Automations
          </h3>
          <p className="text-xs text-[#7f8fa8] mt-1">
            Self-healing UIA multi-anchor skills run at 0 tokens and escalate to the cloud only on selector drift.
          </p>
        </div>
        <button
          onClick={() => onLog("Recorder armed — demonstrate a workflow once to compile a skill.", "warn")}
          className="px-3.5 py-2 rounded-xl bg-[#5e8bff] hover:bg-[#739cff] text-white text-xs font-semibold cursor-pointer transition-colors"
        >
          + Record Skill
        </button>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {skills.map((s, i) => (
          <motion.div
            key={s.id}
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: i * 0.06 }}
            className="glass rounded-2xl p-4 flex flex-col gap-3"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="text-sm font-semibold text-white leading-snug">{s.name}</div>
              <button
                onClick={() => toggle(s.id)}
                className={`w-9 h-5 rounded-full transition-colors p-0.5 cursor-pointer shrink-0 ${
                  s.enabled ? "bg-[#2dd480]" : "bg-white/15"
                }`}
              >
                <motion.div
                  layout
                  className="w-4 h-4 rounded-full bg-white shadow"
                  style={{ marginLeft: s.enabled ? "auto" : 0 }}
                />
              </button>
            </div>

            <div className="mono text-[10px] text-[#6fd9ff] flex items-center gap-1.5">
              <Zap className="w-3 h-3" />
              {s.trigger}
            </div>

            <div>
              <div className="flex justify-between text-[10px] text-[#8292ab] mb-1">
                <span>{s.anchors}</span>
                <span className="mono text-[#2dd480]">{s.confidence}%</span>
              </div>
              <div className="h-1.5 rounded-full bg-white/8 overflow-hidden">
                <div
                  className="h-full rounded-full bg-gradient-to-r from-[#5e8bff] to-[#2dd480]"
                  style={{ width: `${s.confidence}%` }}
                />
              </div>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {s.caps.map((c) => (
                <span
                  key={c}
                  className="mono text-[10px] px-2 py-0.5 rounded-md bg-white/6 text-[#b8c6dd] flex items-center gap-1"
                >
                  <ShieldCheck className="w-2.5 h-2.5 text-[#5e8bff]" />
                  {c}
                </span>
              ))}
              <span className="mono text-[10px] px-2 py-0.5 rounded-md bg-[#2dd480]/15 text-[#49e396]">
                {s.tokens}
              </span>
            </div>

            <button
              onClick={() => onLog(`Simulated skill "${s.name}" — all ${s.anchors} matched (dry-run).`, "ok")}
              className="mt-auto w-full flex items-center justify-center gap-1.5 py-1.5 rounded-xl bg-white/6 hover:bg-white/12 text-xs text-white font-medium transition-colors cursor-pointer"
            >
              <Play className="w-3 h-3" />
              Dry-Run Simulate
            </button>
          </motion.div>
        ))}
      </div>
    </div>
  );
}

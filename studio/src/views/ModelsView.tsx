import { useEffect, useState } from "react";
import { motion } from "framer-motion";
import { CheckCircle2, KeyRound, Trash2 } from "lucide-react";
import { ipc } from "../lib/ipc";

const PROVIDERS = ["groq", "openrouter", "gemini", "openai", "anthropic", "hf"];

const ROUTES = [
  { role: "Fast Planner", model: "openai/gpt-oss-120b (Groq)", latency: "~420 ms", note: "Default OS & multi-step routing" },
  { role: "Vision Grounder", model: "Qwen3-VL-2B / Cloud Vision", latency: "Lazy / 0 VRAM idle", note: "Wakes only for custom canvases" },
  { role: "Voice STT", model: "whisper-large-v3-turbo", latency: "~290 ms", note: "Acoustic confidence gated" },
  { role: "Deep Escalation", model: "Claude / GPT-4o / Gemini", latency: "On stall", note: "Auto-fallback on 2 failed snaps" },
];

export function ModelsView({ onLog }: { onLog: (msg: string, kind?: "ok" | "warn" | "err") => void }) {
  const [presence, setPresence] = useState<Record<string, boolean>>({});
  const [drafts, setDrafts] = useState<Record<string, string>>({});

  const refresh = async () => {
    try {
      setPresence(await ipc.getKeyPresence(PROVIDERS));
    } catch (e) {
      onLog(`Key check failed: ${String(e)}`, "err");
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  const save = async (p: string) => {
    const val = (drafts[p] ?? "").trim();
    if (!val) return;
    await ipc.saveApiKey(p, val);
    setDrafts((d) => ({ ...d, [p]: "" }));
    onLog(`Saved ${p} key to Windows Credential Manager (zero files on disk).`, "ok");
    await refresh();
  };

  const del = async (p: string) => {
    await ipc.deleteApiKey(p);
    onLog(`Removed ${p} key from Windows Credential Manager.`, "warn");
    await refresh();
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
        {ROUTES.map((r, i) => (
          <motion.div
            key={r.role}
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: i * 0.05 }}
            className="glass rounded-2xl p-4"
          >
            <div className="flex items-center justify-between mb-2">
              <span className="text-[10px] font-semibold tracking-wider uppercase text-[#8292ab]">
                {r.role}
              </span>
              <span className="mono text-[10px] text-[#2dd480]">{r.latency}</span>
            </div>
            <div className="text-sm font-semibold text-white mb-1">{r.model}</div>
            <div className="text-xs text-[#7f8fa8]">{r.note}</div>
          </motion.div>
        ))}
      </div>

      <div className="glass rounded-2xl p-5">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-[#5e8bff]" />
            <h3 className="text-sm font-semibold text-white">
              Credential Vault · Windows Credential Manager
            </h3>
          </div>
          <span className="mono text-[10px] px-2.5 py-0.5 rounded-full bg-[#2dd480]/15 text-[#49e396]">
            ZERO SECRETS ON DISK
          </span>
        </div>

        <div className="space-y-2.5">
          {PROVIDERS.map((p) => {
            const saved = Boolean(presence[p]);
            return (
              <div
                key={p}
                className="flex items-center gap-3 rounded-xl bg-[#090d14]/75 border border-white/6 px-3 py-2"
              >
                <span className="w-24 text-xs font-semibold uppercase tracking-wide text-[#dce5f5]">
                  {p}
                </span>
                <span
                  className={`mono text-[10px] w-20 flex items-center gap-1 ${
                    saved ? "text-[#2dd480]" : "text-[#6d7f9a]"
                  }`}
                >
                  <CheckCircle2 className="w-3 h-3" />
                  {saved ? "SAVED" : "EMPTY"}
                </span>
                <input
                  type="password"
                  value={drafts[p] ?? ""}
                  onChange={(e) => setDrafts((d) => ({ ...d, [p]: e.target.value }))}
                  onKeyDown={(e) => e.key === "Enter" && void save(p)}
                  placeholder={`Paste ${p} API key...`}
                  className="flex-1 bg-black/35 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-white outline-none focus:border-[#5e8bff]"
                />
                <button
                  onClick={() => void save(p)}
                  className="px-3 py-1.5 rounded-lg bg-[#5e8bff] hover:bg-[#739cff] text-white text-xs font-semibold cursor-pointer transition-colors"
                >
                  Save
                </button>
                <button
                  onClick={() => void del(p)}
                  className="p-1.5 rounded-lg bg-white/5 hover:bg-[#ff5c66]/20 text-[#8292ab] hover:text-[#ff7880] cursor-pointer transition-colors"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

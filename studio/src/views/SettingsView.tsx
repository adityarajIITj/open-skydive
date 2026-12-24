import type { SettingsState } from "../types";

interface Props {
  settings: SettingsState;
  onChange: (patch: Partial<SettingsState>) => void;
}

const ACCENTS = ["#5e8bff", "#2dd480", "#a78bfa", "#f6b33d", "#ff6f78", "#38bdf8"];

function Toggle({
  label,
  desc,
  value,
  onToggle,
}: {
  label: string;
  desc: string;
  value: boolean;
  onToggle: () => void;
}) {
  return (
    <div className="flex items-center justify-between gap-4 py-2.5 border-b border-white/6 last:border-0">
      <div>
        <div className="text-xs font-semibold text-[#edf2fb]">{label}</div>
        <div className="text-[11px] text-[#75859e]">{desc}</div>
      </div>
      <button
        onClick={onToggle}
        className={`w-10 h-5 rounded-full p-0.5 transition-colors cursor-pointer shrink-0 ${
          value ? "bg-[#5e8bff]" : "bg-white/15"
        }`}
      >
        <div
          className="w-4 h-4 rounded-full bg-white shadow transition-transform"
          style={{ transform: value ? "translateX(20px)" : "translateX(0px)" }}
        />
      </button>
    </div>
  );
}

export function SettingsView({ settings, onChange }: Props) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div className="glass rounded-2xl p-5 space-y-4">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-[#8292ab]">
          Appearance & Motion
        </h3>
        <div>
          <div className="text-xs text-[#cbd7ea] mb-2">Accent Color</div>
          <div className="flex items-center gap-2.5">
            {ACCENTS.map((c) => (
              <button
                key={c}
                onClick={() => onChange({ accent: c })}
                className={`w-7 h-7 rounded-full cursor-pointer transition-transform hover:scale-110 ${
                  settings.accent === c ? "ring-2 ring-white ring-offset-2 ring-offset-[#0f141e]" : ""
                }`}
                style={{ background: c }}
              />
            ))}
          </div>
        </div>

        <div>
          <div className="flex justify-between text-xs text-[#cbd7ea] mb-1">
            <span>Glass Blur Intensity</span>
            <span className="mono text-[#8292ab]">{settings.blurPx}px</span>
          </div>
          <input
            type="range"
            min={0}
            max={32}
            value={settings.blurPx}
            onChange={(e) => onChange({ blurPx: Number(e.target.value) })}
            className="w-full accent-[#5e8bff]"
          />
        </div>

        <Toggle
          label="Reduced Motion"
          desc="Minimize spring animations for low-power or accessibility modes"
          value={settings.reducedMotion}
          onToggle={() => onChange({ reducedMotion: !settings.reducedMotion })}
        />
        <Toggle
          label="Start Minimized to Tray"
          desc="Launch silently and summon with Ctrl+K"
          value={settings.startMinimized}
          onToggle={() => onChange({ startMinimized: !settings.startMinimized })}
        />
      </div>

      <div className="glass rounded-2xl p-5">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-[#8292ab] mb-2">
          Safety, Audio & Integrations
        </h3>
        <Toggle
          label="Dry-Run Simulator Default"
          desc="Validate selectors and Motion VM paths without calling SendInput"
          value={settings.dryRun}
          onToggle={() => onChange({ dryRun: !settings.dryRun })}
        />
        <Toggle
          label="Human-First Yield"
          desc="Pause instantly whenever you move the real mouse or press a key"
          value={settings.autoYield}
          onToggle={() => onChange({ autoYield: !settings.autoYield })}
        />
        <Toggle
          label="Auto-Calibrate VAD Noise Floor"
          desc="Measure room silence for 1s on Start to suppress breath/fan triggers"
          value={settings.autoCalibrateVad}
          onToggle={() => onChange({ autoCalibrateVad: !settings.autoCalibrateVad })}
        />
        <Toggle
          label="Instant Voice Barge-In"
          desc="Flush speaker queue in < 20 ms when you interrupt"
          value={settings.bargeIn}
          onToggle={() => onChange({ bargeIn: !settings.bargeIn })}
        />
        <Toggle
          label="Live Web Search & Doc Fetch"
          desc="Allow cloud planner to look up shortcuts and docs for unfamiliar apps"
          value={settings.webSearchEnabled}
          onToggle={() => onChange({ webSearchEnabled: !settings.webSearchEnabled })}
        />
        <Toggle
          label="Expose as MCP Server"
          desc="Let external coding agents call open-skydive safely with kill-switch protection"
          value={settings.mcpServerEnabled}
          onToggle={() => onChange({ mcpServerEnabled: !settings.mcpServerEnabled })}
        />
      </div>
    </div>
  );
}

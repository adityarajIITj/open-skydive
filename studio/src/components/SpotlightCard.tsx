import type { MouseEvent, ReactNode } from "react";

interface Props {
  children: ReactNode;
  className?: string;
  spotlightColor?: string;
}

/** Aceternity / React Bits style cursor-tracking radial spotlight card (zero re-renders). */
export function SpotlightCard({
  children,
  className = "",
  spotlightColor = "rgba(94, 139, 255, 0.16)",
}: Props) {
  const onMove = (e: MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--mx", `${e.clientX - rect.left}px`);
    e.currentTarget.style.setProperty("--my", `${e.clientY - rect.top}px`);
    e.currentTarget.style.setProperty("--sc", spotlightColor);
  };

  return (
    <div
      onMouseMove={onMove}
      className={`spotlight-card glass relative overflow-hidden ${className}`}
    >
      <div className="relative z-10 h-full flex flex-col">{children}</div>
    </div>
  );
}

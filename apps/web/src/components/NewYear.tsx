"use client";

import type { ReactNode } from "react";

import { useBrowserValue } from "@/lib/client-store";
import { isNewYearSeason, newYearGreeting } from "@/lib/season";

// Everything here renders nothing on the server and outside the season (see lib/season).

const EVENT = "ilm-newyear";
const SNOW_KEY = "ilm-snow";

function useNewYear(): boolean {
  return useBrowserValue(() => isNewYearSeason(), false, EVENT);
}

function readSnowOn(): boolean {
  try {
    return localStorage.getItem(SNOW_KEY) !== "off";
  } catch {
    return true;
  }
}

// deterministic spread: the same flakes on every render
const FLAKES = Array.from({ length: 48 }, (_, i) => {
  const r = (n: number) => ((i + 1) * n) % 1;
  const duration = 11 + r(0.7548) * 12;

  return {
    left: `${(r(0.618) * 100).toFixed(2)}%`,
    size: 3 + Math.round(r(0.5698) * 4),
    opacity: Number((0.3 + r(0.4142) * 0.4).toFixed(2)),
    drift: `${Math.round(r(0.3247) * 80 - 40)}px`,
    duration: `${duration.toFixed(1)}s`,
    delay: `${(-r(0.8191) * duration).toFixed(1)}s`,
  };
});

/** CSS flakes over the page and under modals and toasts; a hidden tab stops CSS animations by itself. */
export function Snowfall() {
  const season = useNewYear();
  const on = useBrowserValue(readSnowOn, true, EVENT);

  if (!season || !on) return null;

  return (
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-[35] overflow-hidden motion-reduce:hidden print:hidden">
      {FLAKES.map((f, i) => (
        <span
          key={i}
          className="snowflake bg-[#6db7df] dark:bg-white"
          style={{ left: f.left, width: f.size, height: f.size, opacity: f.opacity, animationDuration: f.duration, animationDelay: f.delay, ["--drift" as string]: f.drift }}
        />
      ))}
    </div>
  );
}

export function SnowToggle() {
  const season = useNewYear();
  const on = useBrowserValue(readSnowOn, true, EVENT);

  if (!season) return null;

  const label = on ? "Выключить снег" : "Включить снег";

  return (
    <button
      aria-label={label}
      className={`flex size-9 shrink-0 items-center justify-center rounded-full bg-default-100 motion-reduce:hidden ${on ? "text-brand-text" : "text-default-500"}`}
      title={label}
      type="button"
      onClick={() => {
        try {
          if (on) localStorage.setItem(SNOW_KEY, "off");
          else localStorage.removeItem(SNOW_KEY);
        } catch {
          return;
        }
        window.dispatchEvent(new Event(EVENT));
      }}
    >
      <svg aria-hidden="true" fill="none" height={16} stroke="currentColor" strokeLinecap="round" strokeWidth={1.8} viewBox="0 0 24 24" width={16}>
        <path d="M12 2v20M3.3 7l17.4 10M3.3 17 20.7 7M9 3.5 12 6l3-2.500M9 20.5l3-2.500 3 2.500M3.500 10.500 7 9.200 6.500 5.500M20.500 13.500 17 14.800l.5 3.700M3.500 13.500 7 14.800l-.5 3.700M20.500 10.500 17 9.200l.5-3.700" />
        {!on && <path d="M4 4l16 16" />}
      </svg>
    </button>
  );
}

/** A string of lights along the top edge of a positioned parent. */
export function Garland() {
  if (!useNewYear()) return null;

  return <div aria-hidden="true" className="garland pointer-events-none absolute inset-x-0 top-[env(safe-area-inset-top)] h-2.5 print:hidden" />;
}

export function NewYearGreeting({ className = "" }: { className?: string }) {
  if (!useNewYear()) return null;

  return <p className={className}>{newYearGreeting()}</p>;
}

/** Puts a Santa hat on the roof peak of the house mark passed as `children`. */
export function FestiveMark({ children, className = "" }: { children: ReactNode; className?: string }) {
  const season = useNewYear();

  return (
    <span className={`relative inline-flex shrink-0 ${className}`}>
      {children}
      {season && (
        <svg aria-hidden="true" className="pointer-events-none absolute bottom-[80%] left-0 w-[68%] -rotate-12 overflow-visible" viewBox="0 0 32 24">
          <path d="M6 19C7 9 13 2 20 3c5 .7 8 4 9 9l-4 .5c-1-2-2.500-3-4-2.500 1 3 2 6 3 9Z" fill="#d93a3a" />
          <rect fill="#fff" height="6" rx="3" stroke="#c9d6e0" strokeWidth=".6" width="24" x="3" y="17" />
          <circle cx="28" cy="13.500" fill="#fff" r="3.500" stroke="#c9d6e0" strokeWidth=".6" />
          <path className="sparkle" d="m2 3 1 2.500L5.500 6.500 3 7.500 2 10 1 7.500-1.500 6.500 1 5.500Z" fill="#ffd76a" />
        </svg>
      )}
    </span>
  );
}

import React, { useEffect, useState } from "react";
import { MousePointer2 } from "lucide-react";

const SPOTS = {
  a: { x: 204, y: 48 },
  b: { x: 64, y: 22 },
  c: { x: 190, y: 80 },
};

const CURSOR_START = { x: 38, y: 96 };

const PHASES = {
  init: {
    buttonPos: SPOTS.a,
    cursorPos: CURSOR_START,
    buttonText: "Submit",
    status: "on it...",
    tone: "muted",
    instant: true,
    cursorDurationMs: 0,
  },
  chase1: {
    buttonPos: SPOTS.a,
    cursorPos: { x: SPOTS.a.x + 12, y: SPOTS.a.y + 14 },
    buttonText: "Submit",
    status: "on it...",
    tone: "muted",
    instant: false,
    cursorDurationMs: 1300,
  },
  jump1: {
    buttonPos: SPOTS.b,
    cursorPos: { x: SPOTS.b.x + 18, y: SPOTS.b.y + 16 },
    buttonText: "Submit",
    status: "RE: missed. looking again",
    tone: "error",
    instant: false,
    cursorDurationMs: 1450,
  },
  jump2: {
    buttonPos: SPOTS.c,
    cursorPos: { x: SPOTS.c.x + 24, y: SPOTS.c.y + 16 },
    buttonText: "Submit",
    status: "RE:RE: it moved. new plan",
    tone: "error",
    instant: false,
    cursorDurationMs: 1700,
  },
  done: {
    buttonPos: SPOTS.c,
    cursorPos: { x: SPOTS.c.x + 26, y: SPOTS.c.y + 16 },
    buttonText: "Done",
    status: "RE:RE:RE got it",
    tone: "success",
    instant: false,
    cursorDurationMs: 320,
  },
};

export function RetryDemo({ visible }) {
  const [reducedMotion, setReducedMotion] = useState(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });
  const [phaseKey, setPhaseKey] = useState(() => (reducedMotion ? "done" : "init"));

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return undefined;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (e) => {
      setReducedMotion(e.matches);
      if (e.matches) {
        setPhaseKey("done");
      }
    };
    setReducedMotion(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    if (reducedMotion) {
      setPhaseKey("done");
      return undefined;
    }

    const timers = [];
    const scheduleCycle = () => {
      setPhaseKey("init");
      timers.push(window.setTimeout(() => setPhaseKey("chase1"), 80));
      timers.push(window.setTimeout(() => setPhaseKey("jump1"), 1450));
      timers.push(window.setTimeout(() => setPhaseKey("jump2"), 3000));
      timers.push(window.setTimeout(() => setPhaseKey("done"), 4850));
      timers.push(window.setTimeout(scheduleCycle, 7850));
    };

    scheduleCycle();

    return () => {
      for (const id of timers) {
        window.clearTimeout(id);
      }
    };
  }, [reducedMotion]);

  const active = reducedMotion ? PHASES.done : PHASES[phaseKey];
  const statusColor =
    active.tone === "error"
      ? "text-[#A34535]"
      : active.tone === "success"
      ? "text-[#355B43]"
      : "text-[#687163]";

  return (
    <div
      aria-hidden="true"
      className={`pointer-events-none mx-auto flex h-[clamp(164px,28vh,200px)] w-full max-w-[320px] shrink-0 select-none flex-col items-center justify-between py-2 transition-opacity duration-300 ${
        visible ? "opacity-100" : "opacity-0"
      }`}
    >
      <div className="relative w-full flex-1 overflow-hidden">
        <span
          className={`absolute inline-flex min-w-[74px] items-center justify-center border border-[#293127] px-3.5 py-1.5 text-xs font-semibold shadow-[3px_3px_0_rgba(41,49,39,0.16)] ${
            active.buttonText === "Done"
              ? "bg-[#EAF0E5] text-[#355B43]"
              : "bg-[#355B43] text-[#FDFDFB]"
          }`}
          style={{
            borderRadius: "11px 9px 12px 10px",
            left: `${active.buttonPos.x}px`,
            top: `${active.buttonPos.y}px`,
            transition: active.instant
              ? "none"
              : "left 240ms ease-in-out, top 240ms ease-in-out, background-color 200ms ease-in-out, color 200ms ease-in-out",
          }}
        >
          {active.buttonText}
        </span>

        <span
          className="absolute text-[#293127]"
          style={{
            left: `${active.cursorPos.x}px`,
            top: `${active.cursorPos.y}px`,
            transition: active.instant
              ? "none"
              : `left ${active.cursorDurationMs}ms ease-in-out, top ${active.cursorDurationMs}ms ease-in-out`,
          }}
        >
          <MousePointer2 className="h-5 w-5 fill-[#FDFDFB] stroke-[#293127] stroke-[2]" />
        </span>
      </div>

      <div className={`h-5 font-mono text-xs font-medium transition-colors duration-200 ${statusColor}`}>
        {active.status}
      </div>
    </div>
  );
}

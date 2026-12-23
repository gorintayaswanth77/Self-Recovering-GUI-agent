import React from "react";

const STATUS_CONFIG = {
  running: {
    label: "Running",
    bg: "bg-[#EAF0E5]",
    text: "text-[#355B43]",
    border: "border-[#355B43]/30",
    dot: "bg-[#355B43]",
  },
  waiting_for_approval: {
    label: "Waiting for approval",
    bg: "bg-[#FAF3DF]",
    text: "text-[#293127]",
    border: "border-[#293127]/25",
    dot: "bg-[#A34535]",
  },
  waiting_for_user: {
    label: "Waiting for user",
    bg: "bg-[#FAF3DF]",
    text: "text-[#293127]",
    border: "border-[#293127]/25",
    dot: "bg-[#355B43]",
  },
  completed: {
    label: "Completed",
    bg: "bg-[#EAF0E5]",
    text: "text-[#355B43]",
    border: "border-[#355B43]/30",
    dot: "bg-[#355B43]",
  },
  failed: {
    label: "Failed",
    bg: "bg-[#FAECE7]",
    text: "text-[#A34535]",
    border: "border-[#A34535]/35",
    dot: "bg-[#A34535]",
  },
  stopped: {
    label: "Stopped",
    bg: "bg-[#F1F3EC]",
    text: "text-[#687163]",
    border: "border-[#E3E6DC]",
    dot: "bg-[#687163]",
  },
};

export function StatusBadge({ status }) {
  const cfg = STATUS_CONFIG[status] || STATUS_CONFIG.stopped;
  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 text-xs font-medium border sketch-chip ${cfg.bg} ${cfg.text} ${cfg.border}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${cfg.dot}`} aria-hidden="true" />
      {cfg.label}
    </span>
  );
}

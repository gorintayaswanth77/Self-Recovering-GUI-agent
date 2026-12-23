import React, { useRef } from "react";
import { ArrowUp, Square } from "lucide-react";

export function Composer({
  value,
  onChange,
  onSubmit,
  onStop,
  isRunning,
  submitting,
  backendConnected,
}) {
  const textareaRef = useRef(null);

  const handleKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!isRunning && !submitting && value.trim() && backendConnected) {
        onSubmit();
      }
    }
  };

  return (
    <div className="border-t border-[#E3E6DC] bg-[#F8F9F5]/95 px-4 py-3 sm:px-6">
      <div className="mx-auto max-w-3xl">
        <div className="sketch-card flex items-end gap-2 bg-[#FDFDFB] p-2.5">
          <textarea
            ref={textareaRef}
            rows={2}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isRunning}
            aria-label="Task prompt"
            placeholder="Tell RE:RE:RE what you'd like done..."
            className="max-h-36 min-h-[48px] flex-1 resize-y bg-transparent px-2 py-1 text-sm text-[#293127] placeholder-[#687163] focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
          />

          {isRunning ? (
            <button
              type="button"
              onClick={onStop}
              aria-label="Stop running task"
              className="btn-danger-notebook inline-flex shrink-0 items-center gap-1.5 px-4 py-2 text-sm font-semibold"
            >
              <Square className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
              Stop
            </button>
          ) : (
            <button
              type="button"
              disabled={!value.trim() || submitting || !backendConnected}
              onClick={onSubmit}
              aria-label="Run task"
              className="btn-primary-notebook inline-flex shrink-0 items-center gap-1.5 px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span>Run</span>
              <ArrowUp className="h-4 w-4" aria-hidden="true" />
            </button>
          )}
        </div>
        <div className="mt-1.5 flex items-center justify-between px-1 text-[11px] text-[#687163]">
          <span>Press Enter to run · Shift+Enter for new line</span>
          {isRunning && <span>One task runs at a time</span>}
        </div>
      </div>
    </div>
  );
}

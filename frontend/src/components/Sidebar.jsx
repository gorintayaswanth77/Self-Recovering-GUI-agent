import React, { useEffect, useRef, useState } from "react";
import { Check, Pencil, Plus, Settings, Trash2, X } from "lucide-react";
import { BrandUnderline, SketchDivider } from "./SketchAccents";
import { StatusBadge } from "./StatusBadge";

function formatShortTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    return dt.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  } catch {
    return "";
  }
}

export function Sidebar({
  runs,
  activeRunId,
  deletingRunIds = [],
  mobileOpen,
  onCloseMobile,
  onNewTask,
  onSelectRun,
  onRenameRun,
  onDeleteRun,
  onOpenSettings,
}) {
  const [editingId, setEditingId] = useState(null);
  const [draftTitle, setDraftTitle] = useState("");
  const inputRef = useRef(null);

  useEffect(() => {
    if (editingId && inputRef.current) {
      inputRef.current.focus();
      inputRef.current.select();
    }
  }, [editingId]);

  const startEditing = (e, run) => {
    e.stopPropagation();
    setEditingId(run.id);
    setDraftTitle(run.title || run.task || "");
  };

  const commitRename = async (e) => {
    if (e) e.stopPropagation();
    const targetId = editingId;
    const trimmed = draftTitle.trim();
    setEditingId(null);
    if (targetId && trimmed) {
      await onRenameRun(targetId, trimmed);
    }
  };

  const cancelRename = (e) => {
    if (e) e.stopPropagation();
    setEditingId(null);
    setDraftTitle("");
  };

  const sidebarBody = (
    <aside
      aria-label="Run history and navigation"
      className="flex h-full w-72 flex-col border-r border-[#E3E6DC] bg-[#F1F3EC] text-[#293127]"
    >
      <div className="flex items-start justify-between px-4 pt-5 pb-3">
        <div>
          <div className="text-lg font-bold tracking-tight text-[#293127]">RE:RE:RE</div>
          <BrandUnderline />
          <p className="mt-1 text-xs text-[#687163]">Self-recovering browser agent</p>
        </div>
        {mobileOpen && (
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label="Close sidebar"
            className="rounded-lg p-1.5 text-[#687163] hover:bg-[#E9EDE3] hover:text-[#293127] md:hidden"
          >
            <X className="h-5 w-5" />
          </button>
        )}
      </div>

      <div className="px-4 pb-3">
        <button
          type="button"
          onClick={() => {
            onNewTask();
            onCloseMobile();
          }}
          className="btn-primary-notebook flex w-full items-center justify-center gap-2 px-3.5 py-2.5 text-sm font-semibold"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          New Task
        </button>
      </div>

      <div className="px-4">
        <SketchDivider />
        <div className="mt-2 mb-1.5 flex items-center justify-between text-xs font-medium text-[#687163]">
          <span>Past runs</span>
          <span>{runs.length}</span>
        </div>
      </div>

      <nav aria-label="Past runs" className="flex-1 space-y-1.5 overflow-y-auto px-3 py-1">
        {runs.length === 0 ? (
          <div className="px-2 py-6 text-center text-xs text-[#687163]">
            No runs recorded yet. Start your first task from the chat.
          </div>
        ) : (
          runs.map((run) => {
            const isSelected = run.id === activeRunId;
            const isEditing = editingId === run.id;
            const isDeleting = deletingRunIds.includes(run.id);
            const isRunningThis = ["running", "waiting_for_approval", "waiting_for_user"].includes(run.status);

            return (
              <div
                key={run.id}
                className={`group relative rounded-xl border px-3 py-2.5 transition-colors ${
                  isSelected
                    ? "border-[#355B43]/40 bg-[#E9EDE3] shadow-[2px_2px_0_rgba(41,49,39,0.10)]"
                    : "border-transparent hover:border-[#E3E6DC] hover:bg-[#F8F9F5]"
                }`}
              >
                {isEditing ? (
                  <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                    <input
                      ref={inputRef}
                      type="text"
                      value={draftTitle}
                      onChange={(e) => setDraftTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") commitRename(e);
                        if (e.key === "Escape") cancelRename(e);
                      }}
                      aria-label="Rename run title"
                      className="min-w-0 flex-1 rounded-md border border-[#355B43] bg-[#FDFDFB] px-2 py-1 text-xs text-[#293127]"
                    />
                    <button
                      type="button"
                      onClick={commitRename}
                      aria-label="Save run title"
                      className="rounded p-1 text-[#355B43] hover:bg-[#EAF0E5]"
                    >
                      <Check className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={cancelRename}
                      aria-label="Cancel rename"
                      className="rounded p-1 text-[#687163] hover:bg-[#E9EDE3]"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ) : (
                  <div className="flex items-start justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        onSelectRun(run.id);
                        onCloseMobile();
                      }}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="truncate text-sm font-medium text-[#293127]">
                        {run.title || run.task || run.id}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1.5">
                        <StatusBadge status={run.status} />
                        <span className="text-[11px] text-[#687163]">
                          {formatShortTime(run.created_at)}
                        </span>
                      </div>
                    </button>
                    <div className="flex shrink-0 items-center gap-0.5 opacity-80 sm:opacity-55 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
                      <button
                        type="button"
                        disabled={isDeleting}
                        onClick={(e) => startEditing(e, run)}
                        aria-label={`Rename ${run.title || "run"}`}
                        title="Rename run"
                        className="cursor-pointer rounded-md p-1 text-[#687163] hover:bg-[#F8F9F5] hover:text-[#293127] disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={isRunningThis || isDeleting}
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteRun(run.id);
                        }}
                        aria-label={`Delete ${run.title || "run"}`}
                        title={
                          isRunningThis
                            ? "Stop task before deleting"
                            : isDeleting
                            ? "Deleting..."
                            : "Delete run"
                        }
                        className="cursor-pointer rounded-md p-1 text-[#687163] hover:bg-[#FAECE7] hover:text-[#A34535] disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
      </nav>

      <div className="border-t border-[#E3E6DC] p-3">
        <button
          type="button"
          onClick={() => {
            onOpenSettings();
            onCloseMobile();
          }}
          className="btn-secondary-notebook flex w-full items-center gap-2.5 px-3 py-2 text-sm font-medium"
        >
          <Settings className="h-4 w-4 text-[#687163]" aria-hidden="true" />
          <span>Settings</span>
        </button>
      </div>
    </aside>
  );

  return (
    <>
      <div className="hidden h-full shrink-0 md:block">{sidebarBody}</div>
      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden" role="dialog" aria-modal="true" aria-label="Navigation menu">
          <div
            className="fixed inset-0 bg-[#293127]/25"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <div className="relative z-50 h-full">{sidebarBody}</div>
        </div>
      )}
    </>
  );
}

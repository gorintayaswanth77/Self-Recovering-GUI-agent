import React, { useCallback, useEffect, useRef, useState } from "react";
import { Menu, RefreshCw, Wifi, WifiOff } from "lucide-react";
import {
  deleteRun,
  fetchHealth,
  fetchRun,
  fetchRuns,
  fetchSettings,
  renameRun,
  saveSettings,
  startRun,
  stopRun,
  submitAnswer,
  submitApproval,
} from "./api/client";
import { Composer } from "./components/Composer";
import { RetryDemo } from "./components/RetryDemo";
import { SettingsModal } from "./components/SettingsModal";
import { Sidebar } from "./components/Sidebar";
import { StatusBadge } from "./components/StatusBadge";
import { Timeline } from "./components/Timeline";

const ACTIVE_STATUSES = new Set(["running", "waiting_for_approval", "waiting_for_user"]);

export default function App() {
  const [runs, setRuns] = useState([]);
  const [selectedRunId, setSelectedRunId] = useState(null);
  const [activeRunDetail, setActiveRunDetail] = useState(null);
  const [draftTask, setDraftTask] = useState("");
  const [settings, setSettings] = useState({
    model_url: "http://127.0.0.1:1234/v1",
    max_steps: 50,
    recovery_enabled: true,
  });
  const [health, setHealth] = useState({
    backend_ok: false,
    model_ok: false,
    model_url: "http://127.0.0.1:1234/v1",
    model_error: "Checking local server...",
    checked: false,
  });
  const [bannerError, setBannerError] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [deletingRunIds, setDeletingRunIds] = useState([]);

  const threadEndRef = useRef(null);
  const selectedRunIdRef = useRef(selectedRunId);
  const deletedIdsRef = useRef(new Set());

  useEffect(() => {
    selectedRunIdRef.current = selectedRunId;
  }, [selectedRunId]);

  const syncRunsList = useCallback((nextRuns) => {
    const serverIds = new Set(nextRuns.map((r) => r.id));
    for (const oldId of Array.from(deletedIdsRef.current)) {
      if (!serverIds.has(oldId)) {
        deletedIdsRef.current.delete(oldId);
      }
    }
    setRuns(nextRuns.filter((r) => !deletedIdsRef.current.has(r.id)));
  }, []);

  const loadHealthAndConfig = useCallback(async () => {
    try {
      const [h, s, r] = await Promise.all([fetchHealth(), fetchSettings(), fetchRuns()]);
      setHealth({ ...h, checked: true });
      setSettings(s);
      syncRunsList(r.runs || []);
      setBannerError("");
      if (h.active_run_id && !selectedRunIdRef.current) {
        setSelectedRunId(h.active_run_id);
      }
    } catch {
      setHealth((prev) => ({
        ...prev,
        backend_ok: false,
        model_ok: false,
        model_error: "Could not reach the local RE:RE:RE server on http://127.0.0.1:8000.",
        checked: true,
      }));
    }
  }, [syncRunsList]);

  useEffect(() => {
    loadHealthAndConfig();
  }, [loadHealthAndConfig]);

  const loadRunDetail = useCallback(async (runId) => {
    if (!runId) {
      setActiveRunDetail(null);
      return;
    }
    try {
      const detail = await fetchRun(runId);
      if (selectedRunIdRef.current !== runId || deletedIdsRef.current.has(runId)) {
        return;
      }
      setActiveRunDetail(detail);
      setBannerError("");
    } catch (err) {
      if (selectedRunIdRef.current !== runId || deletedIdsRef.current.has(runId)) {
        return;
      }
      setBannerError(err.message || "Failed to load run details.");
    }
  }, []);

  useEffect(() => {
    if (selectedRunId) {
      loadRunDetail(selectedRunId);
    } else {
      setActiveRunDetail(null);
    }
  }, [selectedRunId, loadRunDetail]);

  const activeRunSummary = runs.find((r) => ACTIVE_STATUSES.has(r.status));
  const runningId = activeRunDetail && ACTIVE_STATUSES.has(activeRunDetail.status)
    ? activeRunDetail.id
    : activeRunSummary?.id || null;
  const hasActiveTask = Boolean(runningId);

  // Poll while a run is active or waiting on approval/user
  useEffect(() => {
    const pollTarget = selectedRunId && ACTIVE_STATUSES.has(activeRunDetail?.status)
      ? selectedRunId
      : runningId;
    if (!pollTarget) return undefined;

    const timer = window.setInterval(async () => {
      try {
        const [detail, listResp] = await Promise.all([fetchRun(pollTarget), fetchRuns()]);
        syncRunsList(listResp.runs || []);
        if (selectedRunIdRef.current === pollTarget && !deletedIdsRef.current.has(pollTarget)) {
          setActiveRunDetail(detail);
        }
      } catch {
        setHealth((prev) => ({
          ...prev,
          backend_ok: false,
          model_error: "Lost connection to the local RE:RE:RE backend.",
        }));
      }
    }, 900);

    return () => window.clearInterval(timer);
  }, [selectedRunId, activeRunDetail?.status, runningId, syncRunsList]);

  useEffect(() => {
    if (activeRunDetail && ACTIVE_STATUSES.has(activeRunDetail.status)) {
      threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [activeRunDetail?.timeline?.length, activeRunDetail?.status]);

  const launchTask = async (taskText) => {
    const clean = (taskText || "").trim();
    if (!clean || hasActiveTask || submitting) return;
    setSubmitting(true);
    setBannerError("");
    try {
      const created = await startRun({
        task: clean,
        model_url: settings.model_url,
        max_steps: settings.max_steps,
        recovery_enabled: settings.recovery_enabled,
      });
      setDraftTask("");
      setSelectedRunId(created.id);
      setActiveRunDetail(created);
      const listResp = await fetchRuns();
      syncRunsList(listResp.runs || []);
    } catch (err) {
      setBannerError(err.message || "Could not start the task.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleStop = async () => {
    const stopTarget = runningId || selectedRunId;
    if (!stopTarget) return;
    setActionBusy(true);
    try {
      const updated = await stopRun(stopTarget);
      if (selectedRunIdRef.current === stopTarget) {
        setActiveRunDetail(updated);
      }
      const listResp = await fetchRuns();
      syncRunsList(listResp.runs || []);
    } catch (err) {
      setBannerError(err.message || "Could not stop the active task.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleApproval = async (approved) => {
    if (!activeRunDetail) return;
    setActionBusy(true);
    try {
      const updated = await submitApproval(activeRunDetail.id, approved);
      setActiveRunDetail(updated);
    } catch (err) {
      setBannerError(err.message || "Could not send approval response.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleAnswer = async (answer) => {
    if (!activeRunDetail) return;
    setActionBusy(true);
    try {
      const updated = await submitAnswer(activeRunDetail.id, answer);
      setActiveRunDetail(updated);
    } catch (err) {
      setBannerError(err.message || "Could not send your response.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleRenameRun = async (runId, title) => {
    try {
      await renameRun(runId, title);
      const listResp = await fetchRuns();
      syncRunsList(listResp.runs || []);
      if (selectedRunIdRef.current === runId) {
        await loadRunDetail(runId);
      }
    } catch (err) {
      setBannerError(err.message || "Failed to rename run.");
    }
  };

  const handleDeleteRun = async (runId) => {
    if (!runId || deletingRunIds.includes(runId)) return;
    setBannerError("");
    deletedIdsRef.current.add(runId);
    setDeletingRunIds((prev) => (prev.includes(runId) ? prev : [...prev, runId]));
    if (selectedRunIdRef.current === runId) {
      setSelectedRunId(null);
      setActiveRunDetail(null);
    }
    try {
      await deleteRun(runId);
      setRuns((prev) => prev.filter((r) => r.id !== runId));
      const listResp = await fetchRuns();
      syncRunsList(listResp.runs || []);
    } catch (err) {
      if (err && err.status === 404) {
        setRuns((prev) => prev.filter((r) => r.id !== runId));
        return;
      }
      deletedIdsRef.current.delete(runId);
      setBannerError(err.message || "Failed to delete run.");
      try {
        const listResp = await fetchRuns();
        syncRunsList(listResp.runs || []);
      } catch {
        // Keep primary delete error banner
      }
    } finally {
      setDeletingRunIds((prev) => prev.filter((id) => id !== runId));
    }
  };

  const handleSaveSettings = async (nextSettings) => {
    const saved = await saveSettings(nextSettings);
    setSettings(saved);
    const h = await fetchHealth(saved.model_url);
    setHealth({ ...h, checked: true });
  };

  const connectionIssue =
    health.checked && (!health.backend_ok || !health.model_ok)
      ? !health.backend_ok
        ? "Backend server is unreachable. Start the local server on http://127.0.0.1:8000."
        : health.model_error || "Model server is unreachable."
      : "";

  return (
    <div className="notebook-paper flex h-full w-full overflow-hidden text-[#293127]">
      <Sidebar
        runs={runs}
        activeRunId={selectedRunId}
        deletingRunIds={deletingRunIds}
        mobileOpen={mobileMenuOpen}
        onCloseMobile={() => setMobileMenuOpen(false)}
        onNewTask={() => {
          setSelectedRunId(null);
          setActiveRunDetail(null);
          setBannerError("");
        }}
        onSelectRun={(id) => {
          setSelectedRunId(id);
          setBannerError("");
        }}
        onRenameRun={handleRenameRun}
        onDeleteRun={handleDeleteRun}
        onOpenSettings={() => setSettingsOpen(true)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top conversation header */}
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E3E6DC] bg-[#FDFDFB]/90 px-4 py-3 sm:px-6">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open sidebar navigation"
              className="rounded-lg border border-[#E3E6DC] bg-[#F8F9F5] p-1.5 text-[#293127] md:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>

            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="truncate text-base font-semibold text-[#293127]">
                  {activeRunDetail ? activeRunDetail.title : "New Task"}
                </h1>
                {activeRunDetail && <StatusBadge status={activeRunDetail.status} />}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <span
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 ${
                health.backend_ok && health.model_ok
                  ? "border-[#355B43]/30 bg-[#EAF0E5] text-[#355B43]"
                  : "border-[#A34535]/30 bg-[#FAECE7] text-[#A34535]"
              }`}
            >
              {health.backend_ok && health.model_ok ? (
                <>
                  <Wifi className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Connected · Local model ready</span>
                </>
              ) : (
                <>
                  <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{!health.backend_ok ? "Backend offline" : "Model offline"}</span>
                </>
              )}
            </span>
          </div>
        </header>

        {/* Connection / request error strip */}
        {(connectionIssue || bannerError) && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-[#A34535]/25 bg-[#FAECE7] px-4 py-2.5 text-sm text-[#A34535] sm:px-6"
          >
            <span>{bannerError || connectionIssue}</span>
            {connectionIssue && (
              <button
                type="button"
                onClick={loadHealthAndConfig}
                className="btn-secondary-notebook inline-flex items-center gap-1.5 px-3 py-1 text-xs font-semibold text-[#293127]"
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                Retry connection
              </button>
            )}
          </div>
        )}

        {/* Main scrollable chat area */}
        <main className="flex-1 overflow-y-auto px-4 sm:px-6">
          {activeRunDetail ? (
            <>
              <Timeline
                run={activeRunDetail}
                hasActiveTask={hasActiveTask}
                actionBusy={actionBusy}
                onApprove={handleApproval}
                onAnswer={handleAnswer}
                onRunAgain={(task) => launchTask(task)}
              />
              <div ref={threadEndRef} />
            </>
          ) : (
            <div className="mx-auto flex min-h-full max-w-2xl flex-col items-center justify-center py-3 text-center">
              <h2 className="text-2xl font-semibold tracking-tight text-[#293127] sm:text-3xl">
                What would you like RE:RE:RE to do?
              </h2>
              <p className="mt-2 max-w-lg text-sm leading-relaxed text-[#687163]">
                Describe a browser task in plain language. You can watch step updates inline, pause
                to answer questions, and approve sensitive actions before anything is submitted.
              </p>

              <div className="mt-2 w-full">
                <RetryDemo visible={draftTask.length === 0} />
              </div>
            </div>
          )}
        </main>

        <Composer
          value={draftTask}
          onChange={setDraftTask}
          onSubmit={() => launchTask(draftTask)}
          onStop={handleStop}
          isRunning={hasActiveTask}
          submitting={submitting}
          backendConnected={health.backend_ok}
        />
      </div>

      <SettingsModal
        open={settingsOpen}
        settings={settings}
        onClose={() => setSettingsOpen(false)}
        onSave={handleSaveSettings}
      />
    </div>
  );
}

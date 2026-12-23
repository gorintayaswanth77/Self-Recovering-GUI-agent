import React, { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  HelpCircle,
  RotateCw,
  ShieldAlert,
  Sparkles,
  Square,
} from "lucide-react";
import { screenshotSrc } from "../api/client";
import { SketchDivider } from "./SketchAccents";

function StepItem({ entry }) {
  const [expanded, setExpanded] = useState(false);
  const imgUrl = screenshotSrc(entry.screenshot_url);
  const panelId = `step-panel-${entry.step}`;

  return (
    <div className="rounded-xl border border-[#E3E6DC] bg-[#FDFDFB]">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={panelId}
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full cursor-pointer items-center justify-between gap-3 px-3.5 py-2.5 text-left text-sm"
      >
        <div className="flex min-w-0 items-center gap-2.5">
          {expanded ? (
            <ChevronDown className="h-4 w-4 shrink-0 text-[#687163]" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-4 w-4 shrink-0 text-[#687163]" aria-hidden="true" />
          )}
          <span className="shrink-0 rounded-md bg-[#F1F3EC] px-1.5 py-0.5 text-xs font-medium text-[#687163]">
            Step {entry.step}
          </span>
          <span className="truncate font-medium text-[#293127]">{entry.action_label}</span>
        </div>
        {entry.seconds != null && (
          <span className="shrink-0 text-xs text-[#687163]">{entry.seconds}s</span>
        )}
      </button>

      {expanded && (
        <div
          id={panelId}
          className="mx-3.5 mb-2.5 space-y-2.5 border-t border-dashed border-[#E3E6DC] pt-2.5 text-xs text-[#293127]"
        >
          <div>
            <span className="font-semibold text-[#687163]">Action: </span>
            <span>{entry.action_label}</span>
            {entry.details?.target && (
              <span className="text-[#687163]"> ({entry.details.target})</span>
            )}
          </div>
          {Array.isArray(entry.details?.sub_actions) && entry.details.sub_actions.length > 1 && (
            <div>
              <span className="font-semibold text-[#687163]">Sequence: </span>
              <span>{entry.details.sub_actions.join(" → ")}</span>
            </div>
          )}
          <div>
            <span className="font-semibold text-[#687163]">Outcome: </span>
            <span>{entry.outcome}</span>
          </div>
          {entry.error && (
            <div className="text-[#A34535]">
              <span className="font-semibold">Error: </span>
              <span>{entry.error}</span>
            </div>
          )}
          {entry.details?.before_url && entry.details?.after_url && entry.details.before_url !== entry.details.after_url ? (
            <div className="break-all">
              <span className="font-semibold text-[#687163]">Navigation: </span>
              <span className="text-[#687163]">{entry.details.before_url} → {entry.details.after_url}</span>
            </div>
          ) : (
            entry.url && (
              <div className="truncate">
                <span className="font-semibold text-[#687163]">Page: </span>
                <span className="text-[#687163]">{entry.url}</span>
              </div>
            )
          )}
          {entry.details?.http_status != null && (
            <div>
              <span className="font-semibold text-[#687163]">HTTP status: </span>
              <span>{entry.details.http_status}</span>
            </div>
          )}
          {entry.details?.page_error && (
            <div className="text-[#A34535]">
              <span className="font-semibold">Page health: </span>
              <span>{entry.details.page_error}</span>
            </div>
          )}
          {entry.details?.scroll && (
            <div>
              <span className="font-semibold text-[#687163]">Scroll: </span>
              <span>
                {entry.details.scroll.target === "inner_container" ? "Inner container" : "Page"}
                {entry.details.scroll.before != null && entry.details.scroll.after != null
                  ? ` ${entry.details.scroll.before}px → ${entry.details.scroll.after}px`
                  : ""}
                {entry.details.scroll.max != null ? ` / ${entry.details.scroll.max}px` : ""}
                {entry.details.scroll.at_edge ? " (boundary reached)" : ""}
              </span>
            </div>
          )}
          {entry.details?.diff_score != null && (
            <div>
              <span className="font-semibold text-[#687163]">Visual change: </span>
              <span>{entry.details.diff_score}</span>
            </div>
          )}
          {Array.isArray(entry.details?.flags) && entry.details.flags.length > 0 && (
            <div>
              <span className="font-semibold text-[#687163]">Detected flags: </span>
              <span>{entry.details.flags.join(", ")}</span>
            </div>
          )}
          {entry.details?.recovery && (
            <div>
              <span className="font-semibold text-[#687163]">Recovery: </span>
              <span>
                {[
                  entry.details.recovery.strategy,
                  entry.details.recovery.verification_status
                    ? `verification ${entry.details.recovery.verification_status}`
                    : null,
                  entry.details.recovery.verification_reason || entry.details.recovery.failure_reason,
                ]
                  .filter(Boolean)
                  .join(" — ")}
              </span>
            </div>
          )}
          {imgUrl && (
            <div className="pt-1">
              <img
                src={imgUrl}
                alt={`Browser view after step ${entry.step}`}
                loading="lazy"
                className="max-h-72 w-auto rounded-lg border border-[#E3E6DC] object-contain"
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function RecoveryNote({ entry }) {
  return (
    <div
      role="status"
      className="sketch-note flex items-start gap-2.5 bg-[#FAF3DF] px-3.5 py-2.5 text-sm text-[#293127]"
    >
      <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-[#687163]" aria-hidden="true" />
      <div className="space-y-0.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-[#E9EDE3] px-1.5 py-0.5 text-[11px] font-semibold tracking-wide text-[#293127]">
            Recovery: {entry.level}
          </span>
          <span className="text-xs text-[#687163]">Step {entry.step}</span>
        </div>
        <p className="text-xs leading-relaxed text-[#293127]">{entry.message}</p>
      </div>
    </div>
  );
}

function ApprovalPromptCard({ approval, onDecision, busy }) {
  return (
    <div className="sketch-card bg-[#FAF3DF] p-4 text-[#293127]">
      <div className="flex items-start gap-3">
        <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-[#A34535]" aria-hidden="true" />
        <div className="flex-1">
          <div className="text-sm font-semibold">Approval needed before continuing</div>
          <p className="mt-1 text-sm leading-relaxed text-[#293127]">{approval.summary}</p>
          <div className="mt-3 flex flex-wrap gap-2.5">
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecision(true)}
              className="btn-primary-notebook px-4 py-1.5 text-sm font-semibold disabled:opacity-60"
            >
              Approve
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecision(false)}
              className="btn-secondary-notebook px-4 py-1.5 text-sm font-medium disabled:opacity-60"
            >
              Cancel
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function UserQuestionCard({ question, onSubmitAnswer, busy }) {
  const [answer, setAnswer] = useState("");

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!answer.trim() || busy) return;
    await onSubmitAnswer(answer.trim());
    setAnswer("");
  };

  return (
    <div className="sketch-card bg-[#FAF3DF] p-4 text-[#293127]">
      <div className="flex items-start gap-3">
        <HelpCircle className="mt-0.5 h-5 w-5 shrink-0 text-[#355B43]" aria-hidden="true" />
        <div className="flex-1">
          <div className="text-sm font-semibold">Agent needs your input</div>
          <p className="mt-1 text-sm leading-relaxed text-[#293127]">{question.question}</p>
          <form onSubmit={handleSubmit} className="mt-3 flex flex-col gap-2 sm:flex-row">
            <input
              type={question.sensitive ? "password" : "text"}
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
              placeholder={
                question.sensitive
                  ? "Enter response (masked and not saved)..."
                  : "Type your answer so the agent can resume..."
              }
              autoComplete="off"
              className="flex-1 rounded-xl border border-[#E3E6DC] bg-[#FDFDFB] px-3 py-2 text-sm text-[#293127]"
            />
            <button
              type="submit"
              disabled={!answer.trim() || busy}
              className="btn-primary-notebook px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
            >
              Send &amp; Resume
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}

function StepsDrawer({ runId, steps, isActive }) {
  const [open, setOpen] = useState(false);

  if (!steps.length) return null;

  const countLabel = `${steps.length} step${steps.length === 1 ? "" : "s"}`;
  const summaryLabel = isActive ? `Working · ${countLabel}` : `Show ${countLabel}`;

  return (
    <div className="rounded-xl border border-[#E3E6DC] bg-[#F8F9F5]">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={`steps-drawer-${runId}`}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full cursor-pointer items-center justify-between gap-3 px-3.5 py-2.5 text-left text-sm text-[#687163] hover:text-[#293127]"
      >
        <div className="flex items-center gap-2">
          {open ? (
            <ChevronDown className="h-4 w-4 shrink-0" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-4 w-4 shrink-0" aria-hidden="true" />
          )}
          <span className="font-medium text-[#293127]">{summaryLabel}</span>
        </div>
        <span className="text-xs text-[#687163]">{open ? "Hide" : "Expand"}</span>
      </button>

      {open && (
        <div id={`steps-drawer-${runId}`} className="space-y-2 border-t border-[#E3E6DC] p-2.5">
          {steps.map((item) => (
            <StepItem key={`${runId}:${item.id}`} entry={item} />
          ))}
        </div>
      )}
    </div>
  );
}

export function Timeline({
  run,
  hasActiveTask,
  actionBusy,
  onApprove,
  onAnswer,
  onRunAgain,
}) {
  const isTerminal = ["completed", "failed", "stopped"].includes(run.status);
  const isActive = ["running", "waiting_for_approval", "waiting_for_user"].includes(run.status);
  const timeline = run.timeline || [];
  const stepItems = timeline.filter((item) => item.type === "step");
  const inlineEvents = timeline.filter((item) => item.type !== "step");

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 py-6">
      {/* User task prompt */}
      <div className="flex justify-end">
        <div className="sketch-card-alt max-w-[85%] bg-[#EAF0E5] px-4 py-3 text-sm leading-relaxed text-[#293127]">
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-[#355B43]">
            Task
          </div>
          <p className="whitespace-pre-wrap">{run.task}</p>
        </div>
      </div>

      {/* Assistant conversation surface */}
      <div className="sketch-card bg-[#FDFDFB] p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-[#293127]">
            <span>RE:RE:RE</span>
            <span className="text-xs font-normal text-[#687163]">
              {run.recovery_enabled ? "Recovery enabled" : "Recovery off"}
            </span>
          </div>
          <span className="inline-flex items-center gap-1 text-xs text-[#687163]">
            <Clock className="h-3.5 w-3.5" aria-hidden="true" />
            {run.duration_seconds != null ? `${run.duration_seconds}s` : "0.0s"}
          </span>
        </div>

        <SketchDivider />

        {/* Live inline progress status */}
        {isActive && run.phase && (
          <div className="mt-2 flex items-center gap-2 text-sm text-[#355B43]">
            <span className="inline-block h-2 w-2 rounded-full bg-[#355B43]" aria-hidden="true" />
            <span className="font-medium">{run.phase}</span>
          </div>
        )}

        {/* Collapsible execution steps + inline recovery notes and user Q&A */}
        <div className="mt-3 space-y-2.5">
          {timeline.length === 0 && isActive && (
            <p className="text-sm text-[#687163]">Starting browser and observing the page...</p>
          )}

          <StepsDrawer key={run.id} runId={run.id} steps={stepItems} isActive={isActive} />

          {inlineEvents.map((item) => {
            if (item.type === "recovery") {
              return <RecoveryNote key={item.id} entry={item} />;
            }
            if (item.type === "qa") {
              return (
                <div
                  key={item.id}
                  className="rounded-xl border border-[#E3E6DC] bg-[#F8F9F5] px-3.5 py-2.5 text-sm"
                >
                  <div className="text-xs font-semibold text-[#687163]">Asked user</div>
                  <p className="mt-0.5 text-[#293127]">{item.question}</p>
                  <div className="mt-1.5 text-xs text-[#355B43]">
                    Your reply: <span className="font-medium">{item.answer}</span>
                  </div>
                </div>
              );
            }
            return null;
          })}
        </div>

        {/* Active interactive prompts */}
        {run.status === "waiting_for_approval" && run.pending_approval && (
          <div className="mt-4">
            <ApprovalPromptCard
              approval={run.pending_approval}
              onDecision={onApprove}
              busy={actionBusy}
            />
          </div>
        )}

        {run.status === "waiting_for_user" && run.pending_question && (
          <div className="mt-4">
            <UserQuestionCard
              question={run.pending_question}
              onSubmitAnswer={onAnswer}
              busy={actionBusy}
            />
          </div>
        )}

        {/* Terminal summary card */}
        {isTerminal && (
          <div
            className={`mt-4 rounded-xl border p-4 ${
              run.status === "completed"
                ? "border-[#355B43]/30 bg-[#EAF0E5]"
                : run.status === "failed"
                ? "border-[#A34535]/35 bg-[#FAECE7]"
                : "border-[#E3E6DC] bg-[#F1F3EC]"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold text-sm">
                {run.status === "completed" && (
                  <>
                    <CheckCircle2 className="h-4 w-4 text-[#355B43]" aria-hidden="true" />
                    <span className="text-[#355B43]">Task completed</span>
                  </>
                )}
                {run.status === "failed" && (
                  <>
                    <AlertTriangle className="h-4 w-4 text-[#A34535]" aria-hidden="true" />
                    <span className="text-[#A34535]">Task failed</span>
                  </>
                )}
                {run.status === "stopped" && (
                  <>
                    <Square className="h-4 w-4 text-[#687163]" aria-hidden="true" />
                    <span className="text-[#293127]">Task stopped</span>
                  </>
                )}
              </div>
              <span className="text-xs text-[#687163]">
                {run.total_steps || 0} step{run.total_steps === 1 ? "" : "s"} · {run.duration_seconds}s
              </span>
            </div>

            {run.final_answer && (
              <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-[#293127]">
                {run.final_answer}
              </p>
            )}

            {run.reason && (
              <p
                className={`mt-2 whitespace-pre-wrap text-sm leading-relaxed ${
                  run.status === "failed" ? "text-[#A34535]" : "text-[#687163]"
                }`}
              >
                {run.reason}
              </p>
            )}

            <div className="mt-3">
              <button
                type="button"
                disabled={hasActiveTask || actionBusy}
                onClick={() => onRunAgain(run.task)}
                className="btn-secondary-notebook inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-50"
              >
                <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />
                Run again
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

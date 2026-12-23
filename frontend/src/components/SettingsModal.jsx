import React, { useEffect, useState } from "react";
import { X } from "lucide-react";

export function SettingsModal({ open, settings, onClose, onSave }) {
  const [modelUrl, setModelUrl] = useState(settings.model_url || "http://127.0.0.1:1234/v1");
  const [maxSteps, setMaxSteps] = useState(String(settings.max_steps || 50));
  const [recoveryEnabled, setRecoveryEnabled] = useState(Boolean(settings.recovery_enabled));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (open) {
      setModelUrl(settings.model_url || "http://127.0.0.1:1234/v1");
      setMaxSteps(String(settings.max_steps || 50));
      setRecoveryEnabled(Boolean(settings.recovery_enabled));
      setError("");
    }
  }, [open, settings]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    const parsedSteps = Number.parseInt(maxSteps, 10);
    if (!modelUrl.trim().startsWith("http://") && !modelUrl.trim().startsWith("https://")) {
      setError("Model URL must start with http:// or https://");
      return;
    }
    if (!Number.isFinite(parsedSteps) || parsedSteps < 1 || parsedSteps > 200) {
      setError("Max steps must be between 1 and 200.");
      return;
    }
    setSaving(true);
    try {
      await onSave({
        model_url: modelUrl.trim(),
        max_steps: parsedSteps,
        recovery_enabled: recoveryEnabled,
      });
      onClose();
    } catch (err) {
      setError(err.message || "Could not save settings.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[#293127]/30 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="settings-heading"
    >
      <div className="sketch-card w-full max-w-md bg-[#FDFDFB] p-6 text-[#293127]">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id="settings-heading" className="text-lg font-semibold">
              Agent Settings
            </h2>
            <p className="mt-0.5 text-xs text-[#687163]">
              Configure the local model endpoint, step budget, and automatic recovery.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close settings"
            className="rounded-lg p-1.5 text-[#687163] hover:bg-[#E9EDE3] hover:text-[#293127]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <div>
            <label htmlFor="setting-model-url" className="block text-sm font-medium">
              Model URL
            </label>
            <input
              id="setting-model-url"
              type="url"
              value={modelUrl}
              onChange={(e) => setModelUrl(e.target.value)}
              placeholder="http://127.0.0.1:1234/v1"
              className="mt-1.5 w-full rounded-xl border border-[#E3E6DC] bg-[#F8F9F5] px-3 py-2 text-sm text-[#293127]"
            />
            <p className="mt-1 text-xs text-[#687163]">
              Local OpenAI-compatible LM Studio server URL.
            </p>
          </div>

          <div>
            <label htmlFor="setting-max-steps" className="block text-sm font-medium">
              Max steps
            </label>
            <input
              id="setting-max-steps"
              type="number"
              min={1}
              max={200}
              value={maxSteps}
              onChange={(e) => setMaxSteps(e.target.value)}
              className="mt-1.5 w-32 rounded-xl border border-[#E3E6DC] bg-[#F8F9F5] px-3 py-2 text-sm text-[#293127]"
            />
          </div>

          <div className="flex items-center justify-between rounded-xl border border-[#E3E6DC] bg-[#F8F9F5] px-3.5 py-3">
            <div>
              <div className="text-sm font-medium">Automatic recovery</div>
              <div className="text-xs text-[#687163]">
                Detect stalled actions and try RETRY, REPLAN, or RESTART automatically.
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={recoveryEnabled}
              aria-label="Toggle automatic recovery"
              onClick={() => setRecoveryEnabled((v) => !v)}
              className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border border-[#293127]/30 transition-colors ${
                recoveryEnabled ? "bg-[#355B43]" : "bg-[#E3E6DC]"
              }`}
            >
              <span
                className={`inline-block h-4 w-4 rounded-full bg-[#FDFDFB] transition-transform ${
                  recoveryEnabled ? "translate-x-5" : "translate-x-1"
                }`}
              />
            </button>
          </div>

          {error && (
            <div className="rounded-lg border border-[#A34535]/30 bg-[#FAECE7] px-3 py-2 text-xs text-[#A34535]">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2.5 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="btn-secondary-notebook px-4 py-2 text-sm font-medium"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="btn-primary-notebook px-4 py-2 text-sm font-semibold disabled:opacity-60"
            >
              {saving ? "Saving..." : "Save changes"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

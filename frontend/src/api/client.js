export const API_BASE = (import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000").replace(/\/$/, "");

async function requestJson(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const errBody = await res.json();
      if (errBody && typeof errBody.detail === "string") {
        message = errBody.detail;
      }
    } catch {
      // Keep status message fallback
    }
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }

  return res.json();
}

export function fetchHealth(modelUrl) {
  const query = modelUrl ? `?model_url=${encodeURIComponent(modelUrl)}` : "";
  return requestJson(`/api/health${query}`);
}

export function fetchSettings() {
  return requestJson("/api/settings");
}

export function saveSettings(payload) {
  return requestJson("/api/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function fetchRuns() {
  return requestJson("/api/runs");
}

export function fetchRun(runId) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}`);
}

export function startRun(payload) {
  return requestJson("/api/runs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function stopRun(runId) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/stop`, {
    method: "POST",
  });
}

export function submitApproval(runId, approved) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/approval`, {
    method: "POST",
    body: JSON.stringify({ approved }),
  });
}

export function submitAnswer(runId, answer) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}/answer`, {
    method: "POST",
    body: JSON.stringify({ answer }),
  });
}

export function renameRun(runId, title) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}`, {
    method: "PATCH",
    body: JSON.stringify({ title }),
  });
}

export function deleteRun(runId) {
  return requestJson(`/api/runs/${encodeURIComponent(runId)}`, {
    method: "DELETE",
  });
}

export function screenshotSrc(relativePath) {
  if (!relativePath) return null;
  if (relativePath.startsWith("http://") || relativePath.startsWith("https://")) {
    return relativePath;
  }
  return `${API_BASE}${relativePath}`;
}

"use client";

import { useEffect, useState } from "react";
import { adminFetch } from "../lib/agent-auth";
import { API_BASE } from "../lib/api";

const endpoint = `${API_BASE}/api/v1/admin/llm-settings`;
const providerNames = { bedrock: "AWS Bedrock", vertex: "Vertex AI" };

export function DynamicModelSettings() {
  const [current, setCurrent] = useState(null);
  const [draft, setDraft] = useState("");
  const [loadError, setLoadError] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState(null);

  useEffect(() => {
    const controller = new AbortController();

    async function load() {
      try {
        const response = await adminFetch(endpoint, { signal: controller.signal, cache: "no-store" });
        if (!response.ok) throw new Error("Could not load model settings");
        const data = await response.json();
        if (typeof data.model !== "string" || !data.model.trim()) throw new Error("Missing model");
        if (controller.signal.aborted) return;
        setCurrent(data);
        setDraft(data.model);
      } catch {
        if (!controller.signal.aborted) setLoadError(true);
      }
    }

    void load();
    return () => controller.abort();
  }, [loadAttempt]);

  const model = draft.trim();
  const canSave = Boolean(current && model && model !== current.model && !saving);

  async function save(event) {
    event.preventDefault();
    if (!canSave) return;
    setSaving(true);
    setNotice(null);
    try {
      const response = await adminFetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model }),
      });
      if (!response.ok) throw new Error("Save failed");
      const { settings } = await response.json();
      if (typeof settings?.model !== "string" || !settings.model.trim()) throw new Error("Save could not be confirmed");
      setCurrent({ ...current, ...settings });
      setDraft(settings.model);
      setNotice({ message: "Model saved. It takes effect on the next turn." });
    } catch {
      setNotice({ error: true, message: "Could not confirm the save. Try again." });
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="model-settings-title" className="ui-panel min-w-0 space-y-4 p-4 sm:p-5">
      <header>
        <h2 id="model-settings-title" className="text-sm font-semibold">AI Model</h2>
        {current && <p className="mt-1 text-sm text-[var(--text-secondary)]">{providerNames[current.provider] || current.provider}</p>}
      </header>
      {loadError ? (
        <div className="flex flex-wrap items-center gap-3">
          <p role="alert" className="text-sm text-[var(--status-danger-ink)]">Could not load the current model settings.</p>
          <button type="button" className="ui-button ui-button-secondary min-h-10 px-3 text-sm" onClick={() => {
            setLoadError(false);
            setLoadAttempt((attempt) => attempt + 1);
          }}>Retry</button>
        </div>
      ) : !current ? (
        <p role="status" className="text-sm text-[var(--text-quiet)]">Loading model settings…</p>
      ) : (
        <form onSubmit={save} className="space-y-4">
          <p className="text-sm text-[var(--text-secondary)] [overflow-wrap:anywhere]">
            Active model <code className="text-[var(--text-primary)]">{current.model}</code>
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-0 basis-full space-y-1.5 sm:flex-1">
              <label htmlFor="model-setting" className="block text-sm font-medium">Model ID</label>
              <input id="model-setting" type="text" list="model-suggestions" required
                disabled={saving} value={draft} aria-describedby="model-setting-hint" onChange={(event) => {
                  setDraft(event.target.value);
                  setNotice(null);
                }}
                className="ui-input w-full font-mono"
              />
              <datalist id="model-suggestions">
                {(current.available_models || []).map((suggestion) => <option key={suggestion} value={suggestion} />)}
              </datalist>
            </div>
            <button type="submit" disabled={!canSave}
              className="ui-button ui-button-primary min-h-10 px-4 text-sm">
              {saving ? "Saving…" : "Save changes"}
            </button>
          </div>
          <p id="model-setting-hint" className="text-xs text-[var(--text-quiet)]">The selected model takes effect on the next turn.</p>
          {notice && (
            <p role={notice.error ? "alert" : "status"} className={`text-sm ${notice.error ? "text-[var(--status-danger-ink)]" : "text-[var(--status-success-ink)]"}`}>
              {notice.message}
            </p>
          )}
        </form>
      )}
    </section>
  );
}

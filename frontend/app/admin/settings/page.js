"use client";

import { useEffect, useState } from "react";
import { DynamicModelSettings } from "../../components/DynamicModelSettings";
import { adminFetch } from "../../lib/agent-auth";
import { API_BASE } from "../../lib/api";

function ConfigRow({ label, value, description }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-1 py-3">
      <dt className="text-sm font-medium">
        {label}
        {description && <span className="mt-0.5 block text-xs font-normal text-[var(--text-quiet)]">{description}</span>}
      </dt>
      <dd className="min-w-0 text-sm text-[var(--text-secondary)] [overflow-wrap:anywhere]">{value ?? "—"}</dd>
    </div>
  );
}

function SettingsSection({ title, children }) {
  return (
    <section className="ui-panel min-w-0 space-y-2 p-4 sm:p-5">
      <h2 className="text-sm font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function SectionFailure({ message, onRetry }) {
  return (
    <div className="flex flex-wrap items-center gap-3 py-2">
      <p role="alert" className="text-sm text-[var(--status-danger-ink)]">{message}</p>
      <button type="button" onClick={onRetry} className="ui-button ui-button-secondary min-h-10 px-3 text-sm">Retry</button>
    </div>
  );
}

const emptyResult = { data: null, failed: false };

function useSettingsData(path) {
  const [result, setResult] = useState(emptyResult);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await adminFetch(`${API_BASE}/api/v1/admin/${path}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (!response.ok) throw new Error("Request failed");
        const data = await response.json();
        if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Invalid response");
        if (!controller.signal.aborted) setResult({ data, failed: false });
      } catch {
        if (!controller.signal.aborted) setResult({ data: null, failed: true });
      }
    }

    void load();
    return () => controller.abort();
  }, [attempt, path]);

  function retry() {
    setResult(emptyResult);
    setAttempt((previous) => previous + 1);
  }

  return { ...result, retry };
}

function enabled(value) {
  if (value === true || value === "true") return "Enabled";
  if (value === false || value === "false") return "Disabled";
  return null;
}

function numberDisplay(value, unit = "") {
  return typeof value === "number" ? `${value.toLocaleString()}${unit}` : null;
}

export default function SettingsPage() {
  const system = useSettingsData("system-info");
  const runtime = useSettingsData("metrics");
  const info = system.data;
  const metrics = runtime.data;

  return (
    <div className="mx-auto max-w-6xl px-4 py-5 sm:px-6 lg:px-8">
      <header>
        <h1 className="text-[22px] font-semibold leading-tight tracking-tight">System Settings</h1>
      </header>

      <div className="mt-5 max-w-4xl space-y-5">
        <DynamicModelSettings />

        <SettingsSection title="Application">
          {system.failed ? (
            <SectionFailure message="Could not load the system configuration." onRetry={system.retry} />
          ) : info ? (
            <dl className="divide-y divide-[var(--border-subtle)]">
              <ConfigRow label="App version" value={info.app_version} />
              <ConfigRow label="Python version" value={info.python_version} />
              <ConfigRow label="Platform" value={info.platform} />
              <ConfigRow label="API server" value={info.api_host && info.api_port != null ? `${info.api_host}:${info.api_port}` : null} />
            </dl>
          ) : <p role="status" className="text-sm text-[var(--text-quiet)]">Loading system configuration…</p>}
        </SettingsSection>

        {info && (
          <>
            <SettingsSection title="Logging and tracing">
              <dl className="divide-y divide-[var(--border-subtle)]">
                <ConfigRow label="Log level" value={info.log_level} />
                <ConfigRow label="Debug mode" value={enabled(info.debug_mode)} />
                <ConfigRow label="LangSmith tracing" value={enabled(info.langsmith_tracing)} />
                <ConfigRow label="LangSmith project" value={info.langsmith_project || null} />
              </dl>
            </SettingsSection>

            <SettingsSection title="Integrations">
              <dl className="divide-y divide-[var(--border-subtle)]">
                <ConfigRow label="Supabase" value={info.supabase_url} description="Customers, tickets, and orders" />
                {info.pinecone_index_name && <ConfigRow label="Pinecone index" value={info.pinecone_index_name} />}
                <ConfigRow label="Email service" value={typeof info.email_configured === "boolean" ? (info.email_configured ? "Configured" : "Not configured") : null} />
              </dl>
            </SettingsSection>
          </>
        )}

        <SettingsSection title="Runtime metrics since startup">
          {runtime.failed ? (
            <SectionFailure message="Could not load runtime metrics." onRetry={runtime.retry} />
          ) : metrics ? (
            <dl className="divide-y divide-[var(--border-subtle)]">
              <ConfigRow label="Model calls" value={numberDisplay(metrics.llm?.total_calls)} />
              <ConfigRow label="Average model latency" value={metrics.llm?.total_calls > 0 ? numberDisplay(metrics.llm.avg_latency_ms, " ms") : null} />
              <ConfigRow label="Tool calls" value={numberDisplay(metrics.tools?.total_calls)} />
              <ConfigRow label="Input tokens" value={numberDisplay(metrics.llm?.total_tokens_in)} />
              <ConfigRow label="Output tokens" value={numberDisplay(metrics.llm?.total_tokens_out)} />
              <ConfigRow label="Inputs blocked" value={numberDisplay(metrics.guardrails?.total_input_blocked)} />
            </dl>
          ) : <p role="status" className="text-sm text-[var(--text-quiet)]">Loading runtime metrics…</p>}
        </SettingsSection>
      </div>
    </div>
  );
}

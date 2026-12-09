"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { adminFetch } from "../lib/agent-auth";
import { API_BASE } from "../lib/api";

const sections = {
  health: { path: "health", title: "Services" },
  connections: { path: "connections", title: "Live connections" },
  metrics: { path: "metrics", title: "Performance since startup" },
};

const initialSection = { data: null, checkedAt: null, pending: true, failed: false };

const statusStyles = {
  healthy: ["Healthy", "bg-emerald-400/10 text-emerald-300"],
  configured: ["Configured", "bg-amber-400/10 text-amber-300"],
  unhealthy: ["Unhealthy", "bg-red-400/10 text-red-300"],
  degraded: ["Degraded", "bg-amber-400/10 text-amber-300"],
  unknown: ["Unavailable", "bg-[var(--bg-input)] text-[var(--text-secondary)]"],
};

function Status({ status }) {
  const [label, style] = statusStyles[status] ?? statusStyles.unknown;
  return <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${style}`}>{label}</span>;
}

function MonitorSection({ name, state, onRefresh, children }) {
  const title = sections[name].title;

  return (
    <section aria-labelledby={`monitor-${name}`} className="glass-card min-w-0 space-y-4 p-4 sm:p-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id={`monitor-${name}`} className="text-base font-semibold">{title}</h2>
          {state.checkedAt && (
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              Last checked <time dateTime={state.checkedAt.toISOString()}>{state.checkedAt.toLocaleTimeString()}</time>
            </p>
          )}
        </div>
        <button type="button" onClick={onRefresh} disabled={state.pending}
          aria-label={`Refresh ${title.toLowerCase()}`} className="btn-secondary min-h-10 px-3 text-sm">
          {state.pending ? "Checking…" : "Refresh"}
        </button>
      </header>
      {state.failed && (
        <p role="alert" className="rounded-lg border border-amber-400/25 bg-amber-400/5 px-3 py-2 text-sm text-amber-200">
          {state.data ? "The latest check failed. Showing the last successful result." : "Could not load this section. Refresh to try again."}
        </p>
      )}
      {state.data ? children : state.pending && <p role="status" className="text-sm text-[var(--text-muted)]">Loading {title.toLowerCase()}…</p>}
    </section>
  );
}

function Service({ title, service, children }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--border)] bg-[var(--bg-input)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        <Status status={service?.status} />
      </div>
      <div className="mt-2 space-y-1 text-sm text-[var(--text-secondary)] [overflow-wrap:anywhere]">
        {children}
        {service?.error && <p className="text-red-300">{service.error}</p>}
      </div>
    </div>
  );
}

function Metric({ label, value, unit = "" }) {
  return (
    <div className="min-w-0 rounded-lg border border-[var(--border)] bg-[var(--bg-input)] p-3">
      <dt className="text-xs text-[var(--text-secondary)]">{label}</dt>
      <dd className="mt-1 text-xl font-semibold tabular-nums">
        {typeof value === "number" ? `${value.toLocaleString()}${unit}` : "—"}
      </dd>
    </div>
  );
}

export default function SystemHealthPage() {
  const [health, setHealth] = useState(initialSection);
  const [connections, setConnections] = useState(initialSection);
  const [metrics, setMetrics] = useState(initialSection);
  const requests = useRef({});

  const refresh = useCallback(async (name, setSection) => {
    if (requests.current[name]) return;
    const controller = new AbortController();
    requests.current[name] = controller;
    setSection((previous) => ({ ...previous, pending: true }));
    try {
      const response = await adminFetch(`${API_BASE}/api/v1/admin/${sections[name].path}`, {
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok) throw new Error("Check failed");
      const data = await response.json();
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Invalid response");
      if (!controller.signal.aborted) {
        setSection({ data, checkedAt: new Date(), pending: false, failed: false });
      }
    } catch {
      if (!controller.signal.aborted) {
        setSection((previous) => ({ ...previous, pending: false, failed: true }));
      }
    } finally {
      if (requests.current[name] === controller) delete requests.current[name];
    }
  }, []);

  useEffect(() => {
    const refreshAll = () => {
      if (document.hidden) return;
      void refresh("health", setHealth);
      void refresh("connections", setConnections);
      void refresh("metrics", setMetrics);
    };
    refreshAll();
    const interval = window.setInterval(refreshAll, 15000);
    document.addEventListener("visibilitychange", refreshAll);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", refreshAll);
      for (const controller of Object.values(requests.current)) controller.abort();
      requests.current = {};
    };
  }, [refresh]);

  const services = health.data?.services;
  const llm = services?.llm;
  const provider = llm?.provider === "vertex" ? "Vertex AI" : llm?.provider === "bedrock" ? "AWS Bedrock" : null;
  const runtime = metrics.data;

  return (
    <div className="mx-auto max-w-6xl space-y-5 px-4 py-5 sm:px-6 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">System Health</h1>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">Service checks and live support telemetry.</p>
        </div>
        {health.data && !health.failed && <Status status={health.data.overall} />}
      </header>

      <MonitorSection name="health" state={health} onRefresh={() => refresh("health", setHealth)}>
        <div className="grid gap-3 md:grid-cols-2">
          <Service title="Model provider" service={llm}>
            {provider && <p>{provider}{(llm.region || llm.location) && ` · ${llm.region || llm.location}`}</p>}
            {llm?.model && <p className="font-mono text-xs">{llm.model}</p>}
            {llm?.status === "configured" && <p>Waiting for the first successful provider response.</p>}
            {llm?.checked_at && (
              <p className="text-xs text-[var(--text-muted)]">Last successful response {new Date(llm.checked_at).toLocaleString()}</p>
            )}
          </Service>
          <Service title="Supabase PostgreSQL" service={services?.supabase}>
            {services?.supabase?.url && <p className="font-mono text-xs">{services.supabase.url}</p>}
            {services?.supabase?.status === "healthy" && <p>Database query succeeded.</p>}
          </Service>
          <Service title="Pinecone vector index" service={services?.vectordb}>
            {services?.vectordb?.index && <p className="font-mono text-xs">{services.vectordb.index}</p>}
            {services?.vectordb?.total_vectors != null && <p>{services.vectordb.total_vectors.toLocaleString()} vectors</p>}
          </Service>
          <Service title="FastAPI" service={services?.fastapi}>
            {services?.fastapi?.status === "healthy" && <p>API health check responded.</p>}
          </Service>
        </div>
      </MonitorSection>

      <MonitorSection name="connections" state={connections} onRefresh={() => refresh("connections", setConnections)}>
        <dl className="grid grid-cols-2 gap-3">
          <Metric label="Customer sessions" value={connections.data?.active_customer_sessions} />
          <Metric label="Agent connections" value={connections.data?.active_agent_sessions} />
        </dl>
      </MonitorSection>

      <MonitorSection name="metrics" state={metrics} onRefresh={() => refresh("metrics", setMetrics)}>
        <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Metric label="Model calls" value={runtime?.llm?.total_calls} />
          <Metric label="Average model latency" value={runtime?.llm?.total_calls > 0 ? runtime.llm.avg_latency_ms : null} unit=" ms" />
          <Metric label="Tool calls" value={runtime?.tools?.total_calls} />
          <Metric label="Guardrail block rate" value={runtime?.guardrails?.total_input_checks > 0 ? runtime.guardrails.block_rate : null} unit="%" />
        </dl>
      </MonitorSection>
    </div>
  );
}

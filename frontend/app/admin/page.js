"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { adminFetch } from "../lib/agent-auth";
import { API_BASE } from "../lib/api";

const sections = {
  health: { path: "health", title: "Services" },
  workers: { path: "workers", title: "Claim workers" },
  connections: { path: "connections", title: "Live connections" },
  metrics: { path: "metrics", title: "Performance since startup" },
};

const initialSection = { data: null, checkedAt: null, pending: true, failed: false };

const statusStyles = {
  healthy: ["Healthy", "ui-status-success"],
  configured: ["Configured", "ui-status-info"],
  unhealthy: ["Unhealthy", "ui-status-danger"],
  degraded: ["Degraded", "ui-status-warning"],
  unknown: ["Unavailable", ""],
  recent: ["Recent", "ui-status-success"],
  stale: ["Delayed", "ui-status-warning"],
  missing: ["No signal", "ui-status-danger"],
};

function Status({ status }) {
  const [label, style] = statusStyles[status] ?? statusStyles.unknown;
  return <span className={`ui-status ${style}`}>{label}</span>;
}

function MonitorSection({ name, state, onRefresh, children }) {
  const title = sections[name].title;

  return (
    <section aria-labelledby={`monitor-${name}`} className="ui-panel min-w-0 space-y-4 p-4 sm:p-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id={`monitor-${name}`} className="text-sm font-semibold">{title}</h2>
          {state.checkedAt && (
            <p className="mt-1 text-xs text-[var(--text-quiet)]">
              Last checked <time dateTime={state.checkedAt.toISOString()}>{state.checkedAt.toLocaleTimeString()}</time>
            </p>
          )}
        </div>
        <button type="button" onClick={onRefresh} disabled={state.pending}
          aria-label={`Refresh ${title.toLowerCase()}`} className="ui-button ui-button-secondary min-h-10 px-3 text-sm">
          {state.pending ? "Checking…" : "Refresh"}
        </button>
      </header>
      {state.failed && (
        <p role="alert" className="rounded-lg border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-3 py-2 text-sm text-[var(--status-warning-ink)]">
          {state.data ? "The latest check failed. Showing the last successful result." : "Could not load this section. Refresh to try again."}
        </p>
      )}
      {state.data ? children : state.pending && <p role="status" className="text-sm text-[var(--text-quiet)]">Loading {title.toLowerCase()}…</p>}
    </section>
  );
}

function Service({ title, service, children }) {
  return (
    <div className="min-w-0 rounded-lg bg-[var(--bg-subtle)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        <Status status={service?.status} />
      </div>
      <div className="mt-2 space-y-1 text-sm text-[var(--text-secondary)] [overflow-wrap:anywhere]">
        {children}
        {service?.error && <p className="text-[var(--status-danger-ink)]">{service.error}</p>}
      </div>
    </div>
  );
}

function Metric({ label, value, unit = "" }) {
  return (
    <div className="min-w-0 rounded-lg bg-[var(--bg-subtle)] p-3">
      <dt className="text-xs text-[var(--text-secondary)]">{label}</dt>
      <dd className="mt-1 text-xl font-semibold tabular-nums">
        {typeof value === "number" ? `${value.toLocaleString()}${unit}` : "—"}
      </dd>
    </div>
  );
}

const laneNames = {
  fingerprint: "Duplicate check", authenticity: "Authenticity", routing: "Photo routing",
  credit: "Store credit", refund: "Refund tickets",
};

function age(seconds) {
  if (seconds == null) return "Never";
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}

function ClaimWorkers({ snapshot: { polls, photos, queues } }) {
  const delayed = polls.filter((poll) => poll.state !== "recent");
  const checkWorker = delayed.some((poll) => poll.lane !== "refund");
  const checkApi = delayed.some((poll) => poll.lane === "refund");
  return (
    <>
      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-lg bg-[var(--bg-subtle)] p-3 text-sm">
          <h3 className="font-semibold">Photo reviews</h3>
          <p className="mt-2">{photos.pending} pending · {photos.routing_retries} routing retries</p>
          <p>{photos.active_leases} checks running · {photos.expired_leases} expired leases</p>
          {photos.retryable_checks > 0 && <p>{photos.retryable_checks} photo checks waiting to retry</p>}
          {photos.pending > 0 && <p>Oldest upload {age(photos.oldest_seconds)}</p>}
        </div>
        {["credit", "refund"].map((key) => {
          const queue = queues[key];
          return (
            <div key={key} className="rounded-lg bg-[var(--bg-subtle)] p-3 text-sm">
              <h3 className="font-semibold">{laneNames[key]}</h3>
              <p className="mt-2">{queue.pending} pending · {queue.deferred} waiting to retry</p>
              {queue.max_attempts > 0 && <p>Most failed attempts on one job · {queue.max_attempts}</p>}
              {queue.overdue_seconds > 0 && <p>Oldest job due {age(queue.overdue_seconds)}</p>}
            </div>
          );
        })}
      </div>
      {(delayed.length > 0 || photos.expired_leases > 0) && (
        <div role="status" className="space-y-1 rounded-lg bg-[var(--status-warning-bg)] p-3 text-sm text-[var(--status-warning-ink)]">
          {checkWorker && <p>Check the photo worker logs for long batches or a stopped process.</p>}
          {checkApi && <p>Check the API logs for refund ticket processing.</p>}
          {photos.expired_leases > 0 && <p>Interrupted photo checks can be picked up again. Refresh to confirm recovery.</p>}
        </div>
      )}
      <p className="text-xs text-[var(--text-secondary)]">
        Last recorded poll for each task. A gap of 3 minutes can mean a long batch or a stopped worker.
      </p>
      <dl className="grid gap-x-6 sm:grid-cols-2">
        {polls.map(({ lane, state, age_seconds: seconds }) => (
          <div key={lane} className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] py-2 text-sm">
            <dt>{laneNames[lane] ?? lane.replace("vision-", "Vision ")}</dt>
            <dd className="flex items-center gap-2 text-xs tabular-nums">{age(seconds)} <Status status={state} /></dd>
          </div>
        ))}
      </dl>
    </>
  );
}

export default function SystemHealthPage() {
  const [health, setHealth] = useState(initialSection);
  const [workers, setWorkers] = useState(initialSection);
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
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]),
        cache: "no-store",
      });
      if (!response.ok) throw new Error("Check failed");
      const data = await response.json();
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Invalid response");
      if (name === "workers" && (!Array.isArray(data.polls) || !data.polls.length ||
          data.polls.some((poll) => typeof poll?.lane !== "string") ||
          !data.photos || !data.queues?.credit || !data.queues?.refund)) throw new Error("Incomplete worker data");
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
      void refresh("workers", setWorkers);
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
        <h1 className="text-[22px] font-semibold leading-tight tracking-tight">System Health</h1>
        {health.data && !health.failed && <Status status={health.data.overall} />}
      </header>

      <MonitorSection name="health" state={health} onRefresh={() => refresh("health", setHealth)}>
        <div className="grid gap-3 md:grid-cols-2">
          <Service title="Model provider" service={llm}>
            {provider && <p>{provider}{(llm.region || llm.location) && ` · ${llm.region || llm.location}`}</p>}
            {llm?.model && <p className="font-mono text-xs">{llm.model}</p>}
            {llm?.status === "configured" && <p>Waiting for the first successful provider response.</p>}
            {llm?.checked_at && (
              <p className="text-xs text-[var(--text-quiet)]">Last successful response {new Date(llm.checked_at).toLocaleString()}</p>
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

      <MonitorSection name="workers" state={workers} onRefresh={() => refresh("workers", setWorkers)}>
        {workers.data && <ClaimWorkers snapshot={workers.data} />}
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

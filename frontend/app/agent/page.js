"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { SkeletonCard } from "../components/LoadingSkeleton";
import { API_BASE } from "../lib/api";
import { agentFetch } from "../lib/agent-auth";

const initialPanel = { data: null, updatedAt: null, failed: false };

function PanelNotice({ panel, label }) {
  if (!panel.failed) return null;
  return (
    <p role="status" className="rounded-lg border border-amber-400/25 bg-amber-400/5 px-4 py-3 text-sm text-amber-200">
      {panel.data === null ? `Could not load ${label}.` : `Could not refresh ${label}. Showing the last successful result.`}
    </p>
  );
}

function UpdatedAt({ date }) {
  if (!date) return null;
  return <time dateTime={date.toISOString()} className="text-xs text-[var(--text-muted)]">Updated {date.toLocaleTimeString()}</time>;
}

function StatCard({ title, value, note }) {
  return (
    <div className="glass-card min-w-0 p-4 sm:p-5">
      <dt className="text-sm text-[var(--text-secondary)]">{title}</dt>
      <dd className="mt-2 text-2xl font-semibold tabular-nums sm:text-3xl">
        {value ?? "—"}
        {note && <span className="mt-1 block text-xs font-normal text-[var(--text-muted)]">{note}</span>}
      </dd>
    </div>
  );
}

function Breakdown({ title, counts, total }) {
  const entries = Object.entries(counts ?? {});
  return (
    <section className="glass-card min-w-0 p-4 sm:p-5">
      <h3 className="font-semibold">{title}</h3>
      {entries.length ? (
        <dl className="mt-4 space-y-3">
          {entries.map(([key, count]) => (
            <div key={key}>
              <div className="flex justify-between gap-2 text-sm">
                <dt className="capitalize text-[var(--text-secondary)]">{key.replaceAll("_", " ")}</dt>
                <dd className="tabular-nums">{count}</dd>
              </div>
              <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-[var(--bg-input)]" aria-hidden="true">
                <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${total ? Math.min(100, (count / total) * 100) : 0}%` }} />
              </div>
            </div>
          ))}
        </dl>
      ) : <p className="mt-3 text-sm text-[var(--text-muted)]">No ticket data in this breakdown.</p>}
    </section>
  );
}

export default function DashboardPage() {
  const [statistics, setStatistics] = useState(initialPanel);
  const [sessions, setSessions] = useState(initialPanel);
  const [refreshing, setRefreshing] = useState(false);
  const activeRequest = useRef(null);

  const refresh = useCallback(async (manual = false) => {
    if (activeRequest.current) return;
    const controller = new AbortController();
    activeRequest.current = controller;
    if (manual) setRefreshing(true);

    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12000)]);
    async function loadPanel(path, pick, setPanel) {
      try {
        const response = await agentFetch(`${API_BASE}/api/v1/dashboard/${path}`, { signal, cache: "no-store" });
        if (!response.ok) throw new Error("Dashboard request failed.");
        const data = pick(await response.json());
        if (data === null) throw new Error("Dashboard returned an invalid response.");
        if (!controller.signal.aborted) setPanel({ data, updatedAt: new Date(), failed: false });
      } catch {
        if (!controller.signal.aborted) setPanel((panel) => ({ ...panel, failed: true }));
      }
    }

    await Promise.all([
      loadPanel("stats", (body) => Number.isFinite(body?.total_tickets) ? body : null, setStatistics),
      loadPanel("sessions", (body) => Array.isArray(body?.active_sessions) ? body.active_sessions : null, setSessions),
    ]);
    if (activeRequest.current === controller) {
      activeRequest.current = null;
      if (manual) setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    const refreshVisible = () => { if (!document.hidden) void refresh(); };
    refreshVisible();
    const timer = window.setInterval(refreshVisible, 15000);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
      activeRequest.current?.abort();
      activeRequest.current = null;
    };
  }, [refresh]);

  const stats = statistics.data;
  const orderedSessions = sessions.data?.slice().sort((first, second) =>
    Number(Boolean(second.escalated)) - Number(Boolean(first.escalated))
  );

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Support overview</h1>
          <p className="mt-1 text-sm text-[var(--text-muted)]">Monitor active conversations and ticket workload.</p>
        </div>
        <button type="button" onClick={() => refresh(true)} disabled={refreshing}
          className="btn-secondary px-4 py-2 text-sm disabled:opacity-50">
          {refreshing ? "Refreshing…" : "Refresh"}
        </button>
      </header>

      <section aria-labelledby="overview-sessions" className="glass-card min-w-0 space-y-4 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 id="overview-sessions" className="text-lg font-semibold">Active conversations</h2>
            <UpdatedAt date={sessions.updatedAt} />
          </div>
          <Link href="/agent/sessions" className="btn-secondary px-3 py-2 text-sm">Open live sessions</Link>
        </div>
        <PanelNotice panel={sessions} label="active conversations" />
        {orderedSessions === undefined && !sessions.failed && <p role="status" className="text-sm text-[var(--text-muted)]">Loading active conversations…</p>}
        {orderedSessions?.length === 0 && !sessions.failed && <p className="text-sm text-[var(--text-muted)]">No active sessions.</p>}
        {orderedSessions?.length > 0 && (
          <ul className="divide-y divide-[var(--border)] border-t border-[var(--border)]">
            {orderedSessions.map((session) => (
              <li key={session.session_id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0 flex-1 basis-48">
                  <p className="break-words text-sm font-medium">{session.last_message || "No messages yet"}</p>
                  <p className="mt-1 text-xs text-[var(--text-muted)]">Session {session.session_id.slice(0, 8)} · {session.message_count} messages</p>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  {session.domain && <span className="badge capitalize">{session.domain.replaceAll("_", " ")}</span>}
                  {session.pending_approval && <span className="badge badge-pending">Approval needed</span>}
                  {session.escalated && <span className="badge badge-escalated">Escalated</span>}
                  {session.guardian_action && <span title={session.guardian_reason || undefined} className="capitalize text-[var(--text-muted)]">{session.guardian_action.replaceAll("_", " ")}</span>}
                  <span className="text-[var(--text-secondary)]">{session.mode === "human" ? "Support team" : "AI assistant"}</span>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="overview-tickets" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 id="overview-tickets" className="text-lg font-semibold">Ticket workload</h2>
            <UpdatedAt date={statistics.updatedAt} />
          </div>
          <Link href="/agent/tickets" className="btn-secondary px-3 py-2 text-sm">Open tickets</Link>
        </div>
        <PanelNotice panel={statistics} label="ticket statistics" />
        {!stats && !statistics.failed && (
          <>
            <p role="status" className="sr-only">Loading ticket statistics</p>
            <div aria-hidden="true" className="grid grid-cols-2 gap-4 xl:grid-cols-4">
              {[0, 1, 2, 3].map((card) => <SkeletonCard key={card} />)}
            </div>
          </>
        )}
        {stats && (
          <>
            <dl className="grid grid-cols-2 gap-4 xl:grid-cols-4">
              <StatCard title="Total tickets" value={stats.total_tickets} />
              <StatCard title="Open tickets" value={stats.open_tickets}
                note={stats.total_tickets > 0 && Number.isFinite(stats.open_tickets) ? `${Math.round((stats.open_tickets / stats.total_tickets) * 100)}% of total` : null} />
              <StatCard title="Escalated" value={stats.escalated_tickets} />
              <StatCard title="Avg. satisfaction" value={stats.avg_satisfaction ? `${stats.avg_satisfaction}/5` : "—"} />
            </dl>
            <div className="grid gap-4 xl:grid-cols-3">
              <Breakdown title="By priority" counts={stats.by_priority} total={stats.total_tickets} />
              <Breakdown title="By type" counts={stats.by_type} total={stats.total_tickets} />
              <Breakdown title="By status" counts={stats.by_status} total={stats.total_tickets} />
            </div>
          </>
        )}
      </section>
    </div>
  );
}

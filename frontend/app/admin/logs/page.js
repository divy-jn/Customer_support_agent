"use client";

import { useEffect, useState } from "react";
import { API_BASE } from "../../lib/api";
import { adminFetch } from "../../lib/agent-auth";

const levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
const limit = 100;
function LogLevel({ level }) {
  const style = level === "ERROR" || level === "CRITICAL"
    ? "ui-status-danger"
    : level === "WARNING" ? "ui-status-warning" : "";
  return <span className={`ui-status ${style}`}>{level}</span>;
}

export default function ActivityLogsPage() {
  const [level, setLevel] = useState("");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState({ level: "", search: "" });
  const [result, setResult] = useState({ status: "loading", logs: [] });

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: String(limit) });
    if (query.level) params.set("level", query.level);
    if (query.search) params.set("search", query.search);

    async function loadLogs() {
      try {
        const response = await adminFetch(`${API_BASE}/api/v1/admin/logs?${params}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`Could not load activity logs (${response.status}).`);
        const data = await response.json();
        if (!Array.isArray(data.logs)) throw new Error("Activity logs returned an invalid response.");
        if (!controller.signal.aborted) setResult({ status: "ready", logs: data.logs });
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult({ status: "error", logs: [], error: error.message });
        }
      }
    }

    void loadLogs();
    return () => controller.abort();
  }, [query]);

  function reload(nextQuery) {
    setResult({ status: "loading", logs: [] });
    setQuery({ ...nextQuery });
  }

  function applyFilters(event) {
    event.preventDefault();
    reload({ level, search: search.trim() });
  }

  return (
    <div className="mx-auto max-w-6xl space-y-5 px-4 py-5 sm:px-6 lg:px-8">
      <header>
        <h1 className="text-[22px] font-semibold leading-tight tracking-tight">Activity Logs</h1>
        <p className="mt-1 text-sm text-[var(--text-secondary)]">Review the latest {limit} matching log entries.</p>
      </header>
      <form onSubmit={applyFilters} className="ui-panel flex flex-wrap items-end gap-3 p-4">
        <div className="w-full space-y-1.5 text-sm sm:w-auto">
          <label htmlFor="logs-level" className="block font-medium">Level</label>
          <select id="logs-level" value={level} onChange={(event) => setLevel(event.target.value)}
            className="ui-input w-full">
            <option value="">All levels</option>
            {levels.map((value) => <option key={value} value={value}>{value}</option>)}
          </select>
        </div>
        <div className="min-w-0 basis-full space-y-1.5 text-sm sm:flex-1">
          <label htmlFor="logs-search" className="block font-medium">Search logs</label>
          <input id="logs-search" type="search" value={search} onChange={(event) => setSearch(event.target.value)}
            placeholder="Message, logger, or trace ID" className="ui-input w-full" />
        </div>
        <button type="submit" className="ui-button ui-button-primary min-h-10 px-4 text-sm">
          Apply filters
        </button>
        {(level || search || query.level || query.search) && (
          <button type="button" className="ui-button ui-button-ghost min-h-10 px-3 text-sm" onClick={() => {
            setLevel("");
            setSearch("");
            reload({ level: "", search: "" });
          }}>Clear filters</button>
        )}
      </form>

      <section aria-label="Log results" className="ui-panel min-w-0 overflow-hidden">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-4 py-3">
          <h2 className="text-sm font-semibold">Results</h2>
          {result.status === "ready" && (
            <p role="status" className="text-xs tabular-nums text-[var(--text-quiet)]">
              {result.logs.length} {result.logs.length === 1 ? "entry" : "entries"} shown · Newest first
            </p>
          )}
        </header>
        {result.status === "loading" && <p role="status" className="p-4 text-sm text-[var(--text-quiet)]">Loading activity logs…</p>}
        {result.status === "error" && (
          <div className="space-y-2 p-4 text-sm">
            <p role="alert" className="text-[var(--status-danger-ink)]">{result.error}</p>
            <button type="button" onClick={() => reload(query)} className="ui-button ui-button-secondary min-h-10 px-3">Retry</button>
          </div>
        )}
        {result.status === "ready" && (result.logs.length === 0 ? (
          <p className="p-4 text-sm text-[var(--text-quiet)]">No matching log entries.</p>
        ) : (
          <table aria-label="Activity logs" className="w-full table-fixed text-left text-sm">
            <thead className="border-b border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-xs text-[var(--text-secondary)]">
              <tr>
                <th scope="col" className="w-[40%] px-3 py-2 font-medium sm:w-44 sm:px-4">Event (UTC)</th>
                <th scope="col" className="px-3 py-2 font-medium sm:px-4">Message</th>
                <th scope="col" className="hidden w-48 px-4 py-2 font-medium lg:table-cell">Trace ID</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {result.logs.map((entry, index) => (
                <tr key={`${entry.timestamp}-${index}`} className="align-top">
                  <td className="space-y-1.5 px-3 py-3 text-xs sm:px-4">
                    <LogLevel level={entry.level} />
                    <time className="block font-mono text-[var(--text-secondary)] [overflow-wrap:anywhere]" dateTime={entry.timestamp}>{entry.timestamp}</time>
                    <span className="block text-[var(--text-secondary)] [overflow-wrap:anywhere]">{entry.logger}</span>
                    {entry.trace_id && (
                      <span className="block font-mono text-[var(--text-quiet)] [overflow-wrap:anywhere] lg:hidden">Trace {entry.trace_id}</span>
                    )}
                  </td>
                  <td className="whitespace-pre-wrap px-3 py-3 [overflow-wrap:anywhere] sm:px-4">{entry.message}</td>
                  <td className="hidden px-4 py-3 font-mono text-xs text-[var(--text-secondary)] [overflow-wrap:anywhere] lg:table-cell">{entry.trace_id || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </section>
    </div>
  );
}

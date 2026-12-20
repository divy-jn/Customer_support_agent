"use client";

import { useEffect, useRef, useState } from "react";
import { SkeletonTable } from "../../components/LoadingSkeleton";
import ClaimEvidencePanel from "../../components/ClaimEvidencePanel";
import { useToast } from "../../components/Toast";
import { API_BASE } from "../../lib/api";
import { agentFetch } from "../../lib/agent-auth";

const PAGE_SIZE = 50;
const STATUS_OPTIONS = ["open", "in_progress", "pending_customer", "escalated", "closed", "closed_inactivity"];
const PRIORITY_OPTIONS = ["low", "medium", "high", "critical"];
const priorityTones = { critical: "ui-status-danger", high: "ui-status-warning" };

function label(value) {
  return value?.replaceAll("_", " ") || "—";
}

function lookupError(status, ticketId) {
  if (status === 404) return `Ticket #${ticketId} was not found.`;
  if (status === 403) return "You don’t have permission to open this ticket.";
  return "Could not open the ticket. Please try again.";
}

function Priority({ value }) {
  return <span className={`ui-status capitalize ${priorityTones[value] ?? ""}`}>{label(value)}</span>;
}

function StatusField({ ticket, onChange, updating, className }) {
  return (
    <select aria-label={`Status for ticket #${ticket.id}`} value={ticket.status} disabled={updating}
      onChange={(event) => onChange(ticket.id, event.target.value)}
      className={`ui-input ${className} capitalize`}>
      {STATUS_OPTIONS.map((status) => <option key={status} value={status}>{label(status)}</option>)}
    </select>
  );
}

function DemoRefund({ ticket, onSettled }) {
  const [state, setState] = useState("idle");
  const inFlight = useRef(false);
  const detail = ticket.refund_reconciliation;
  if (!detail) return null;
  if (ticket.simulated_refund_at) return <p role="status">Demo refund settled. No real money moved.</p>;
  if (!ticket.demo_refund || !["open", "in_progress", "escalated"].includes(ticket.status)) return null;

  async function settle() {
    if (inFlight.current) return;
    inFlight.current = true;
    setState("sending");
    try {
      const response = await agentFetch(`${API_BASE}/api/v1/tickets/${ticket.id}/simulate-refund`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ acceptance_id: detail.acceptance_id }),
        signal: AbortSignal.timeout(15000),
      });
      if (!response.ok) throw new Error();
      const receipt = await response.json();
      if (receipt.status !== "refund_settled" || !receipt.at) throw new Error();
      onSettled(receipt.at);
    } catch {
      setState("error");
    } finally {
      inFlight.current = false;
    }
  }

  return (
    <div className="space-y-2 border-t border-[var(--border-subtle)] pt-3 text-sm">
      <h3 className="font-semibold">Demo refund · INR {detail.amount_inr}</h3>
      <p>Verify the accepted items and amounts. This records a simulated settlement without transferring money.</p>
      <ul>{detail.items.map((item) => (
        <li key={item.line_id}>{item.quantity} × {item.name} · INR {detail.line_amounts[item.line_id] ?? "0.00"}</li>
      ))}</ul>
      {state === "error" && <p role="alert">Couldn’t confirm settlement. Refresh the ticket or retry.</p>}
      <div className="flex flex-wrap gap-2">
        {state === "idle" ? (
          <button type="button" className="ui-button ui-button-secondary min-h-10 px-3" onClick={() => setState("review")}>Review demo refund</button>
        ) : (
          <>
            <button type="button" className="ui-button ui-button-primary min-h-10 px-3" disabled={state === "sending"} onClick={settle}>
              {state === "sending" ? "Recording…" : "Confirm simulated refund"}
            </button>
            <button type="button" className="ui-button ui-button-secondary px-3" disabled={state === "sending"} onClick={() => setState("idle")}>Back</button>
          </>
        )}
      </div>
    </div>
  );
}

export default function TicketsPage() {
  const [directory, setDirectory] = useState({ status: "loading" });
  const [pageIndex, setPageIndex] = useState(0);
  const [revision, setRevision] = useState(0);
  const [searchId, setSearchId] = useState("");
  const [searchState, setSearchState] = useState({ status: "idle" });
  const [selectedTicket, setSelectedTicket] = useState(null);
  const [filterStatus, setFilterStatus] = useState("");
  const [filterPriority, setFilterPriority] = useState("");
  const [updating, setUpdating] = useState(new Set());
  const { toast, ToastContainer } = useToast();
  const requestIds = useRef(new Map());
  const inFlight = useRef(new Set());
  const searchRequest = useRef(null);
  const detailHeading = useRef(null);
  const detailTrigger = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    async function loadTickets() {
      setDirectory({ status: "loading" });
      try {
        const params = new URLSearchParams({ limit: String(PAGE_SIZE + 1) });
        if (pageIndex) params.set("offset", String(pageIndex * PAGE_SIZE));
        if (filterStatus) params.set("status", filterStatus);
        const response = await agentFetch(`${API_BASE}/api/v1/tickets?${params}`, { signal: controller.signal });
        if (!response.ok) throw new Error("Ticket request failed.");
        const data = await response.json();
        const tickets = Array.isArray(data) ? data : data?.data;
        if (!Array.isArray(tickets)) throw new Error("Unexpected ticket response.");
        if (!controller.signal.aborted) {
          setDirectory({ status: "ready", tickets: tickets.slice(0, PAGE_SIZE), hasMore: tickets.length > PAGE_SIZE });
        }
      } catch {
        if (!controller.signal.aborted) setDirectory({ status: "error" });
      }
    }
    void loadTickets();
    return () => controller.abort();
  }, [filterStatus, pageIndex, revision]);

  useEffect(() => () => searchRequest.current?.abort(), []);
  const selectedId = selectedTicket?.id;
  useEffect(() => {
    if (selectedId != null) detailHeading.current?.focus();
  }, [selectedId]);

  function chooseTicket(ticket, trigger) {
    searchRequest.current?.abort();
    setSearchState({ status: "idle" });
    detailTrigger.current = trigger;
    setSelectedTicket(ticket);
  }

  async function searchTicket(event) {
    event.preventDefault();
    const id = searchId.trim();
    if (!/^\d+$/.test(id) || !Number.isSafeInteger(Number(id)) || Number(id) <= 0) {
      setSearchState({ status: "error", message: "Enter a positive ticket number." });
      return;
    }
    searchRequest.current?.abort();
    detailTrigger.current = event.currentTarget.elements.namedItem("ticketNumber");
    setSelectedTicket(null);
    setSearchState({ status: "loading" });
    const controller = new AbortController();
    searchRequest.current = controller;
    try {
      const response = await agentFetch(`${API_BASE}/api/v1/tickets/${encodeURIComponent(id)}`, { signal: controller.signal });
      if (!response.ok) throw new Error(lookupError(response.status, id));
      const ticket = await response.json();
      if (!controller.signal.aborted) {
        setSelectedTicket(ticket);
        setSearchState({ status: "idle" });
      }
    } catch (error) {
      if (!controller.signal.aborted) setSearchState({ status: "error", message: error.message });
    }
  }

  async function updateTicketStatus(ticketId, status) {
    if (inFlight.current.has(ticketId)) return;
    inFlight.current.add(ticketId);
    setUpdating(new Set(inFlight.current));
    const action = `${ticketId}-${status}`;
    if (!requestIds.current.has(action)) requestIds.current.set(action, crypto.randomUUID());
    try {
      const response = await agentFetch(`${API_BASE}/api/v1/tickets/${ticketId}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          "X-Client-Request-Id": requestIds.current.get(action),
        },
        body: JSON.stringify({ status }),
      });
      if (!response.ok) throw new Error("Could not update ticket status. Please try again.");
      requestIds.current.delete(action);
      const updatedRow = (ticket) => ticket?.id === ticketId ? { ...ticket, status } : ticket;
      setSelectedTicket(updatedRow);
      setDirectory((current) => current.status === "ready"
        ? { ...current, tickets: current.tickets.map(updatedRow) }
        : current);
      if (filterStatus || directory.status === "loading") setRevision((current) => current + 1);
      toast(`Ticket #${ticketId} moved to ${label(status)}.`, "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      inFlight.current.delete(ticketId);
      setUpdating(new Set(inFlight.current));
    }
  }

  function changeStatusFilter(value) {
    setPageIndex(0);
    setFilterStatus(value);
  }

  const filteredTickets = directory.tickets?.filter((ticket) => !filterPriority || ticket.priority === filterPriority) ?? [];

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <ToastContainer />
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Support tickets</h1>
          <p className="mt-1 text-sm text-[var(--text-quiet)]">Review cases, update status and inspect claim evidence.</p>
        </div>
        <form role="search" aria-label="Find a ticket" onSubmit={searchTicket} className="w-full space-y-1.5 sm:w-auto">
          <label htmlFor="ticket-number" className="text-sm font-medium">Ticket number</label>
          <div className="flex gap-2">
            <input id="ticket-number" name="ticketNumber" inputMode="numeric"
              value={searchId} onChange={(event) => { searchRequest.current?.abort(); setSearchId(event.target.value); setSearchState({ status: "idle" }); }} placeholder="Ticket #"
              aria-describedby={searchState.status === "error" ? "ticket-search-error" : undefined}
              className="ui-input w-full min-w-0 sm:w-32" />
            <button type="submit" disabled={searchState.status === "loading"} className="ui-button ui-button-primary min-h-9 shrink-0 px-3 text-sm">
              {searchState.status === "loading" ? "Searching…" : "Search"}
            </button>
          </div>
          {searchState.status === "error" && <p id="ticket-search-error" role="alert" className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-sm text-[var(--status-danger-ink)]">{searchState.message}</p>}
        </form>
      </header>

      {selectedTicket && (
        <section aria-labelledby="ticket-heading" className="ui-panel space-y-4 p-4 sm:p-5">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 id="ticket-heading" ref={detailHeading} tabIndex={-1} className="text-lg font-semibold">Ticket #{selectedTicket.id}</h2>
              <p className="mt-1 break-words text-sm">{selectedTicket.subject}</p>
            </div>
            <button type="button" onClick={() => { setSelectedTicket(null); detailTrigger.current?.focus(); }}
              className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Close</button>
          </div>
          <dl className="grid grid-cols-2 gap-4 text-sm md:grid-cols-4">
            <div><dt className="text-xs text-[var(--text-quiet)]">Customer</dt><dd className="mt-1 break-words font-medium">{selectedTicket.customers?.name || `#${selectedTicket.customer_id}`}</dd></div>
            <div><dt className="text-xs text-[var(--text-quiet)]">Status</dt><dd className="mt-1"><StatusField ticket={selectedTicket} onChange={updateTicketStatus} updating={updating.has(selectedTicket.id)} className="max-w-full" /></dd></div>
            <div><dt className="text-xs text-[var(--text-quiet)]">Priority</dt><dd className="mt-1 capitalize"><Priority value={selectedTicket.priority} /></dd></div>
            <div><dt className="text-xs text-[var(--text-quiet)]">Type</dt><dd className="mt-1 capitalize">{label(selectedTicket.type)}</dd></div>
          </dl>
          {selectedTicket.description && <p className="break-words text-sm text-[var(--text-secondary)]">{selectedTicket.description}</p>}
          {selectedTicket.resolution && <div><h3 className="text-sm font-semibold">Resolution</h3><p className="mt-1 break-words text-sm">{selectedTicket.resolution}</p></div>}
          <DemoRefund key={`refund-${selectedTicket.id}`} ticket={selectedTicket} onSettled={(at) => {
            setSelectedTicket((current) => current?.id === selectedTicket.id ? { ...current, simulated_refund_at: at } : current);
            setRevision((current) => current + 1);
          }} />
          <ClaimEvidencePanel key={selectedTicket.id} ticketId={selectedTicket.id} />
        </section>
      )}

      <section aria-label="Ticket directory" className="ui-panel min-w-0 overflow-hidden">
        <div className="flex flex-wrap items-end gap-3 border-b border-[var(--border-subtle)] p-4">
          <label className="grid gap-1 text-sm font-medium">
            Status
            <select className="ui-input capitalize" value={filterStatus} onChange={(event) => changeStatusFilter(event.target.value)}>
              <option value="">All statuses</option>
              {STATUS_OPTIONS.map((status) => <option key={status} value={status}>{label(status)}</option>)}
            </select>
          </label>
          <label className="grid gap-1 text-sm font-medium">
            Priority on this page
            <select className="ui-input capitalize" value={filterPriority} onChange={(event) => setFilterPriority(event.target.value)}>
              <option value="">All priorities</option>
              {PRIORITY_OPTIONS.map((priority) => <option key={priority} value={priority}>{priority}</option>)}
            </select>
          </label>
          {(filterStatus || filterPriority) && (
            <button type="button" onClick={() => { changeStatusFilter(""); setFilterPriority(""); }} className="ui-button ui-button-ghost min-h-9 px-3 text-sm">Clear filters</button>
          )}
        </div>

        {directory.status === "loading" && <div className="p-4" role="status"><span className="sr-only">Loading tickets</span><SkeletonTable rows={6} cols={4} /></div>}
        {directory.status === "error" && (
          <div className="space-y-3 p-4">
            <p role="alert" className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-sm text-[var(--status-danger-ink)]">Could not load the ticket list.</p>
            <button type="button" onClick={() => setRevision((current) => current + 1)} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Retry tickets</button>
          </div>
        )}
        {directory.status === "ready" && (
          <>
            {filteredTickets.length ? (
              <div className="max-h-[65dvh] overflow-auto" tabIndex={0} role="region" aria-label="Support tickets table">
                <table className="w-full border-collapse text-left text-sm">
                  <thead className="sticky top-0 z-10 bg-[var(--bg-subtle)] text-xs font-semibold text-[var(--text-secondary)]">
                    <tr className="border-b border-[var(--border-subtle)]">
                      <th scope="col" className="px-4 py-3">Subject</th>
                      <th scope="col" className="px-2 py-3">Status</th>
                      <th scope="col" className="px-3 py-3">Priority</th>
                      <th scope="col" className="hidden px-3 py-3 sm:table-cell">Type</th>
                      <th scope="col" className="hidden px-4 py-3 sm:table-cell">Rating</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTickets.map((ticket) => (
                      <tr key={ticket.id} className="border-b border-[var(--border-subtle)] last:border-b-0 hover:bg-[var(--bg-subtle)]">
                        <td className="px-4 py-3">
                          <button type="button" onClick={(event) => chooseTicket(ticket, event.currentTarget)}
                            className="ui-link break-words text-left font-medium">{ticket.subject}</button>
                          <span className="mt-1 block text-xs tabular-nums text-[var(--text-quiet)]">#{ticket.id}</span>
                        </td>
                        <td className="px-2 py-3">
                          <StatusField ticket={ticket} onChange={updateTicketStatus} updating={updating.has(ticket.id)}
                            className="max-w-[6.5rem] sm:max-w-none" />
                        </td>
                        <td className="px-3 py-3"><Priority value={ticket.priority} /></td>
                        <td className="hidden px-3 py-3 capitalize text-[var(--text-secondary)] sm:table-cell">{label(ticket.type)}</td>
                        <td className="hidden px-4 py-3 tabular-nums text-[var(--text-secondary)] sm:table-cell">{ticket.satisfaction_rating == null ? "—" : `${ticket.satisfaction_rating}/5`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="p-5 text-sm text-[var(--text-quiet)]">{filterPriority ? "No tickets match this priority on the current page." : "No tickets to show on this page."}</p>
            )}
            <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] p-4">
              <p role="status" className="text-xs text-[var(--text-quiet)]">
                Page {pageIndex + 1} · {filteredTickets.length} of {directory.tickets.length} on this page
              </p>
              {(pageIndex > 0 || directory.hasMore) && (
                <nav aria-label="Ticket pages" className="flex gap-2">
                  <button type="button" disabled={!pageIndex} onClick={() => setPageIndex((current) => current - 1)} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Previous</button>
                  <button type="button" disabled={!directory.hasMore} onClick={() => setPageIndex((current) => current + 1)} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Next</button>
                </nav>
              )}
            </footer>
          </>
        )}
      </section>
    </div>
  );
}

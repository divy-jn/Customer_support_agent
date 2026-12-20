"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { SkeletonTable } from "../../components/LoadingSkeleton";
import { API_BASE } from "../../lib/api";
import { agentFetch } from "../../lib/agent-auth";

const dateFormat = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium" });
const statusTones = {
  cancelled: "ui-status-danger",
  closed: "ui-status-success",
  delivered: "ui-status-success",
  escalated: "ui-status-danger",
  in_progress: "ui-status-info",
  open: "ui-status-info",
  pending_customer: "ui-status-warning",
};

function Initials({ name, size }) {
  const initials = name?.trim().split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
  return (
    <span aria-hidden="true" className={`grid shrink-0 place-items-center rounded-full bg-[var(--accent-soft)] font-semibold text-[var(--accent)] ${size}`}>
      {initials}
    </span>
  );
}

function displayDate(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.valueOf()) ? dateFormat.format(date) : "—";
}

function OrderSummary({ order }) {
  const lineItems = order.order_items?.map((item) => item.products?.name).filter(Boolean);
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 border-b border-[var(--border-subtle)] py-3 last:border-b-0">
      <div>
        <p className="font-medium">Order #{order.id}</p>
        <p className="mt-1 break-words text-xs text-[var(--text-quiet)]">
          {lineItems?.length ? lineItems.join(", ") : order.products?.name}
        </p>
      </div>
      <div className="text-right">
        <span className={`ui-status capitalize ${statusTones[order.status] ?? ""}`}>{order.status?.replaceAll("_", " ")}</span>
        <p className="mt-1 text-xs text-[var(--text-quiet)]">{displayDate(order.order_date)}</p>
      </div>
    </li>
  );
}

function CustomerHistory({ history }) {
  const tickets = history.recent_tickets ?? [];
  const orders = history.recent_orders ?? [];
  const ratings = tickets.map((ticket) => ticket.satisfaction_rating).filter((rating) => Number.isFinite(rating));
  const averageRating = ratings.length ? (ratings.reduce((sum, rating) => sum + rating, 0) / ratings.length).toFixed(1) : null;
  return (
    <>
      <dl className="grid grid-cols-3 divide-x divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-subtle)] [&>div]:min-w-0 [&>div]:p-3">
        <div><dt className="text-xs text-[var(--text-quiet)]">Recent tickets</dt><dd className="mt-1 text-xl font-semibold tabular-nums">{tickets.length}</dd></div>
        <div><dt className="text-xs text-[var(--text-quiet)]">Recent orders</dt><dd className="mt-1 text-xl font-semibold tabular-nums">{orders.length}</dd></div>
        <div><dt className="text-xs text-[var(--text-quiet)]">Recent rating</dt><dd className="mt-1 text-xl font-semibold tabular-nums">{averageRating ? `${averageRating}/5` : "—"}</dd></div>
      </dl>
      <section aria-labelledby="customer-tickets">
        <h3 id="customer-tickets" className="font-semibold">Recent tickets</h3>
        {tickets.length ? (
          <ul className="mt-1 text-sm">
            {tickets.map((ticket) => (
              <li key={ticket.id} className="grid grid-cols-[minmax(0,1fr)_auto] gap-2 border-b border-[var(--border-subtle)] py-3 last:border-b-0">
                <div>
                  <p className="break-words font-medium">#{ticket.id} · {ticket.subject}</p>
                  <p className="mt-1 text-xs capitalize text-[var(--text-quiet)]">{ticket.type?.replaceAll("_", " ")}</p>
                </div>
                <div className="text-right">
                  <span className={`ui-status capitalize ${statusTones[ticket.status] ?? ""}`}>{ticket.status?.replaceAll("_", " ")}</span>
                  <p className="mt-1 text-xs text-[var(--text-quiet)]">{displayDate(ticket.created_at)}</p>
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="mt-2 text-sm text-[var(--text-quiet)]">No recent support tickets.</p>}
      </section>
      <section aria-labelledby="customer-orders">
        <h3 id="customer-orders" className="font-semibold">Recent orders</h3>
        {orders.length ? (
          <ul className="mt-1 text-sm">{orders.map((order) => <OrderSummary key={order.id} order={order} />)}</ul>
        ) : <p className="mt-2 text-sm text-[var(--text-quiet)]">No recent orders.</p>}
      </section>
    </>
  );
}

export default function CustomersPage() {
  const [search, setSearch] = useState("");
  const [directory, setDirectory] = useState({ status: "loading", query: "" });
  const [selectedCustomer, setSelectedCustomer] = useState(null);
  const [history, setHistory] = useState({ status: "idle" });
  const directoryRequest = useRef(null);
  const historyRequest = useRef(null);
  const debounce = useRef(null);
  const directoryHeading = useRef(null);
  const detailHeading = useRef(null);
  const focusDirectory = useRef(false);
  const activeRow = useRef(null);

  const loadDirectory = useCallback(async (value) => {
    const query = value.trim();
    directoryRequest.current?.abort();
    const request = new AbortController();
    directoryRequest.current = request;
    try {
      const url = query
        ? `${API_BASE}/api/v1/customers/search?q=${encodeURIComponent(query)}`
        : `${API_BASE}/api/v1/customers`;
      const response = await agentFetch(url, { signal: request.signal });
      if (!response.ok) throw new Error(`Could not load customers (${response.status}).`);
      const data = await response.json();
      if (!Array.isArray(data)) throw new Error("The directory returned an invalid response.");
      if (!request.signal.aborted) setDirectory({ status: "ready", query, customers: data });
    } catch (error) {
      if (!request.signal.aborted) setDirectory({ status: "error", query, error: error.message });
    }
  }, []);

  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void loadDirectory(""); });
    return () => {
      active = false;
      directoryRequest.current?.abort();
      historyRequest.current?.abort();
      window.clearTimeout(debounce.current);
    };
  }, [loadDirectory]);

  useEffect(() => {
    if (!selectedCustomer && focusDirectory.current) {
      focusDirectory.current = false;
      const target = activeRow.current?.isConnected ? activeRow.current : directoryHeading.current;
      target?.focus();
    }
    if (selectedCustomer && window.matchMedia("(max-width: 1023px)").matches) {
      detailHeading.current?.focus();
    }
  }, [selectedCustomer]);

  function changeSearch(event) {
    const value = event.target.value;
    setSearch(value);
    window.clearTimeout(debounce.current);
    directoryRequest.current?.abort();
    debounce.current = window.setTimeout(() => searchNow(value), 400);
  }

  function searchNow(value) {
    window.clearTimeout(debounce.current);
    setDirectory({ status: "loading", query: value.trim() });
    void loadDirectory(value);
  }

  async function loadHistory(customer) {
    historyRequest.current?.abort();
    const request = new AbortController();
    historyRequest.current = request;
    setHistory({ status: "loading" });
    try {
      const response = await agentFetch(`${API_BASE}/api/v1/customers/${customer.id}/history`, { signal: request.signal });
      if (!response.ok) throw new Error(`Could not load customer history (${response.status}).`);
      const data = await response.json();
      if (!Array.isArray(data?.recent_tickets) || !Array.isArray(data?.recent_orders)) {
        throw new Error("Customer history returned an invalid response.");
      }
      if (!request.signal.aborted) setHistory({ status: "ready", data });
    } catch (error) {
      if (!request.signal.aborted) setHistory({ status: "error", error: error.message });
    }
  }

  function selectCustomer(customer, row) {
    activeRow.current = row;
    setSelectedCustomer(customer);
    void loadHistory(customer);
  }

  function returnToDirectory() {
    historyRequest.current?.abort();
    focusDirectory.current = true;
    setSelectedCustomer(null);
  }

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6 lg:p-8">
      <header className={selectedCustomer ? "sr-only lg:not-sr-only" : undefined}>
        <h1 ref={directoryHeading} tabIndex={-1} className="text-2xl font-semibold tracking-tight sm:text-3xl">Customers</h1>
        <p className="mt-1 text-sm text-[var(--text-quiet)]">Find a customer and review their recent support activity.</p>
      </header>

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(16rem,2fr)_minmax(0,3fr)]">
        <section aria-label="Customer directory" className={`ui-panel min-w-0 overflow-hidden ${selectedCustomer ? "hidden lg:block" : ""}`}>
          <div className="space-y-3 border-b border-[var(--border-subtle)] p-4">
            <form role="search" aria-label="Customer directory" onSubmit={(event) => { event.preventDefault(); searchNow(search); }} className="space-y-1.5">
              <label htmlFor="customer-search" className="text-sm font-medium">Name or email</label>
              <div className="flex flex-wrap gap-2">
                <input id="customer-search" type="search" value={search} onChange={changeSearch}
                  placeholder="Search name or email..."
                  className="ui-input min-w-0 flex-1" />
                <button type="submit" className="ui-button ui-button-primary min-h-9 px-3 text-sm">Search</button>
                {search && <button type="button" onClick={() => { setSearch(""); searchNow(""); }} className="ui-button ui-button-ghost min-h-9 px-3 text-sm">Clear</button>}
              </div>
            </form>
            {directory.status === "ready" && (
              <p role="status" className="break-words text-xs text-[var(--text-quiet)]">
                {directory.customers.length} {directory.customers.length === 1 ? "customer" : "customers"} shown
                {directory.query ? ` for “${directory.query}”` : ""}
              </p>
            )}
          </div>

          {directory.status === "loading" && (
            <div className="p-4" role="status"><span className="sr-only">Loading customers</span><SkeletonTable rows={5} cols={2} /></div>
          )}
          {directory.status === "error" && (
            <div className="space-y-3 p-4">
              <p role="alert" className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-sm text-[var(--status-danger-ink)]">{directory.error}</p>
              <button type="button" onClick={() => searchNow(directory.query)} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Retry directory</button>
            </div>
          )}
          {directory.status === "ready" && (
            directory.customers.length ? (
              <ul className="divide-y divide-[var(--border-subtle)] lg:max-h-[65dvh] lg:overflow-y-auto">
                {directory.customers.map((customer) => (
                  <li key={customer.id}>
                    <button type="button" onClick={(event) => selectCustomer(customer, event.currentTarget)}
                      aria-controls="customer-details" aria-expanded={selectedCustomer?.id === customer.id}
                      className={`flex w-full items-center gap-3 border-l-2 px-4 py-3 text-left underline-offset-4 hover:bg-[var(--bg-subtle)] ${selectedCustomer?.id === customer.id ? "border-[var(--accent)] bg-[var(--bg-subtle)]" : "border-transparent"}`}>
                      <Initials name={customer.name} size="size-8 text-xs" />
                      <span className="min-w-0 flex-1">
                        <span className="block break-words text-sm font-medium">{customer.name}</span>
                        <span className="mt-0.5 block break-all text-xs text-[var(--text-quiet)]">{customer.email}</span>
                      </span>
                      {customer.open_tickets > 0 && <span className="ui-status ui-status-warning shrink-0">{customer.open_tickets} open</span>}
                    </button>
                  </li>
                ))}
              </ul>
            ) : <p className="p-4 text-sm text-[var(--text-quiet)]">{directory.query ? "No customers match this search." : "No customers to show."}</p>
          )}
        </section>

        <section id="customer-details" aria-label="Customer details" className={`ui-panel min-w-0 ${selectedCustomer ? "" : "hidden lg:block"}`}>
          {selectedCustomer ? (
            <>
              <div className="border-b border-[var(--border-subtle)] p-4 sm:p-5">
                <div className="mb-4 lg:hidden">
                  <button type="button" onClick={returnToDirectory} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Back to customers</button>
                </div>
                <div className="flex items-start gap-3">
                  <Initials name={selectedCustomer.name} size="size-11 text-sm" />
                  <div className="min-w-0">
                    <h2 ref={detailHeading} tabIndex={-1} className="break-words text-xl font-semibold tracking-tight">{selectedCustomer.name}</h2>
                    <p className="mt-1 break-all text-sm text-[var(--text-secondary)]">{selectedCustomer.email}</p>
                    <p className="mt-2 text-xs text-[var(--text-quiet)]">
                      Customer #{selectedCustomer.id}{selectedCustomer.created_at ? ` · Since ${displayDate(selectedCustomer.created_at)}` : ""}
                    </p>
                    <Link className="ui-link mt-2 inline-block text-sm" href={"/agent/history?customer_id=" + selectedCustomer.id}>
                      View chat history
                    </Link>
                  </div>
                </div>
              </div>
              <div className="space-y-5 p-4 sm:p-5">
                {history.status === "loading" && <p role="status" className="text-sm text-[var(--text-quiet)]">Loading customer history…</p>}
                {history.status === "error" && (
                  <>
                    <p role="alert" className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-sm text-[var(--status-danger-ink)]">{history.error}</p>
                    <button type="button" onClick={() => loadHistory(selectedCustomer)} className="ui-button ui-button-secondary min-h-9 px-3 text-sm">Retry history</button>
                  </>
                )}
                {history.status === "ready" && <CustomerHistory history={history.data} />}
              </div>
            </>
          ) : (
            <div className="p-5">
              <h2 className="font-semibold">Select a customer</h2>
              <p className="mt-1 text-sm text-[var(--text-quiet)]">Open a customer to see recent orders and tickets.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

"use client";

import { Receipt } from "./ClaimResolution";
import { API_BASE } from "../lib/api";
import { getPortalToken } from "../lib/supabase-auth";
import { useEffect, useRef, useState } from "react";

const rowClass = "space-y-1 py-3";

async function getHistory(path, token, signal) {
  const response = await fetch(`${API_BASE}/api/v1/me/${path}`, {
    headers: { Authorization: `Bearer ${token}` }, signal, cache: "no-store",
  });
  if (!response.ok) throw new Error("Could not load this history.");
  return response.json();
}

function useHistoryRead(path, token) {
  const [result, setResult] = useState(null);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const commit = (data) => {
      if (!controller.signal.aborted && getPortalToken("customer") === token) {
        setResult({ path, attempt, ...data });
      }
    };
    getHistory(path, token, controller.signal).then(data => commit({ data })).catch(() => commit({ failed: true }));
    return () => controller.abort();
  }, [path, token, attempt]);
  if (result?.path !== path || result.attempt !== attempt) return { notice: <p role="status">Loading…</p> };
  if (result.failed) return { notice: <button className="ui-link" onClick={() => retry(attempt + 1)}>Could not load. Retry</button> };
  return result;
}

function SavedResolutions({ token }) {
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(null);
  const { data, notice } = useHistoryRead(`resolutions?offset=${offset}`, token);
  if (selected) return (
    <div className="space-y-2 py-3 text-sm">
      <button className="ui-link" onClick={() => setSelected(null)}>Back to refunds and credits</button>
      <p>Order #{selected.order_id} · Demo transactions only</p>
      <Receipt token={token} choice={selected} url={`${API_BASE}/api/v1/claims/${selected.claim_id}`} />
    </div>
  );
  return (
    <div className="space-y-2 py-3 text-sm">
      {notice}
      {data?.items.length === 0 && <p>No refunds or credits yet.</p>}
      {data?.items.map((item) => (
        <button key={item.claim_id} className="block w-full rounded-lg bg-[var(--bg-subtle)] p-3 text-left hover:underline"
          onClick={() => setSelected(item)}>
          Order #{item.order_id} · {item.option.type === "optional_store_credit" ? "Credit" : "Refund"} · INR {item.amount_inr}
          <time className="block text-xs text-[var(--text-secondary)]">{new Date(item.accepted_at).toLocaleString()}</time>
        </button>
      ))}
      <div className="flex gap-4">
        {offset > 0 && <button className="ui-link" onClick={() => setOffset(0)}>Latest</button>}
        {data?.next && <button className="ui-link" onClick={() => setOffset(data.next)}>Older transactions</button>}
      </div>
    </div>
  );
}

function SavedChats({ token, open }) {
  const [pages, setPages] = useState([null]);
  const before = pages.at(-1);
  const { data, notice } = useHistoryRead(before ? `conversations?before=${before}` : "conversations", token);
  return (
    <section className="space-y-2 text-sm" aria-label="Saved conversations">
      <h3 className="font-semibold">Saved conversations</h3>
      {notice}
      {data?.items.length === 0 && <p>No saved conversations yet.</p>}
      {data?.items.map(chat => (
        <button key={chat.id} className="block w-full rounded-lg bg-[var(--bg-subtle)] p-3 text-left hover:underline"
          onClick={() => open({ path: `conversations/${chat.id}`, title: "Conversation" })}>
          <span className="block break-words">{chat.preview || "Support conversation"}</span>
          <time className="text-xs text-[var(--text-secondary)]">{new Date(chat.started_at).toLocaleString()}</time>
        </button>
      ))}
      <div className="flex gap-4">
        {before && <button className="ui-link" onClick={() => setPages(pages.slice(0, -1))}>Newer chats</button>}
        {data?.next && <button className="ui-link" onClick={() => setPages([...pages, data.next])}>Older chats</button>}
      </div>
    </section>
  );
}

function HistoryDetail({ entry, token, back, sessionId, onContinue }) {
  const { data, notice } = useHistoryRead(entry.path, token);
  return (
    <section className="space-y-4 break-words text-sm">
      <button className="ui-link" autoFocus onClick={back}>Back to history</button>
      <h3 className="text-base font-semibold">{entry.title}</h3>
      {notice}
      {data?.messages && (
        <>
          {data.session_id && (
            <button type="button" className="ui-button ui-button-primary w-full px-3 py-2"
              onClick={() => onContinue(data.session_id)}>
              {data.session_id === sessionId ? "Return to current chat" : "Continue chat"}
            </button>
          )}
          {!data.messages.length && <p>No saved messages.</p>}
          {data.messages.map((message, i) => (
            <div key={i} className="space-y-1 rounded-lg bg-[var(--bg-subtle)] p-3">
              <strong>{message.role === "customer" ? "You" : "Support"}</strong>
              <p className="whitespace-pre-wrap">{message.content}</p>
            </div>
          ))}
        </>
      )}
      {data?.status && (
        <>
          <h4 className="font-medium">{data.subject}</h4>
          <p className="capitalize">{data.status.replaceAll("_", " ")}</p>
          <p className="whitespace-pre-wrap">{data.description}</p>
          <h4 className="font-semibold">Resolution</h4>
          <p className="whitespace-pre-wrap">{data.resolution || "No resolution recorded yet."}</p>
          <p>Updated {new Date(data.updated_at).toLocaleString()}</p>
        </>
      )}
    </section>
  );
}

export default function CustomerHistory({ customer, history, error, onClose, onRetry, token, onOrder, onReturn, disabled, newChat, sessionId, onContinue }) {
  const [showPayments, setShowPayments] = useState(false);
  const [entry, setEntry] = useState(null);
  const panelRef = useRef(null);

  useEffect(() => {
    const panel = panelRef.current;
    const desktop = window.matchMedia("(min-width: 64rem)");
    const openPanel = () => {
      if (panel.open) panel.close();
      if (desktop.matches) panel.show();
      else panel.showModal();
    };

    const closeWithEscape = (event) => {
      if (desktop.matches && event.key === "Escape" && !event.defaultPrevented) {
        panel.close();
        onClose();
      }
    };

    openPanel();
    document.addEventListener("keydown", closeWithEscape);
    desktop.addEventListener("change", openPanel);
    return () => {
      document.removeEventListener("keydown", closeWithEscape);
      desktop.removeEventListener("change", openPanel);
      panel.close();
    };
  }, [onClose]);

  return (
    <dialog
      ref={panelRef}
      id="customer-history"
      aria-labelledby="customer-history-heading"
      onCancel={(event) => {
        event.preventDefault();
        event.currentTarget.close();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && event.currentTarget.matches(":modal")) {
          const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
          if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) {
            event.currentTarget.close();
            onClose();
          }
        }
      }}
      className="fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-none w-full max-w-none flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] p-0 text-[var(--text-primary)] outline-none open:flex backdrop:bg-black/35 sm:max-w-sm lg:static lg:w-88 lg:shrink-0"
    >
      <div className="flex min-h-14 shrink-0 items-center justify-between gap-3 border-b border-[var(--border-subtle)] px-5 py-2">
        <h2 id="customer-history-heading" className="text-sm font-semibold">Support history</h2>
        <button
          type="button"
          onClick={() => {
            panelRef.current.close();
            onClose();
          }}
          aria-label="Close history"
          className="ui-button ui-button-secondary px-3 py-2 text-sm"
        >
          Close
        </button>
      </div>
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-5">
        {entry && <HistoryDetail entry={entry} token={token} sessionId={sessionId} onContinue={onContinue} back={() => setEntry(null)} />}
        <div hidden={!!entry} className="space-y-5">
          {customer && (
            <div className="space-y-0.5 border-b border-[var(--border-subtle)] pb-4">
              <p className="break-words text-sm font-semibold">{customer.name}</p>
              <p className="break-words text-sm text-[var(--text-secondary)]">{customer.email}</p>
            </div>
          )}

          <button type="button" className="ui-button ui-button-primary px-3 py-2 text-sm" onClick={newChat}>New Chat</button>
          <section>
            <button type="button" className="ui-link text-sm font-semibold" aria-expanded={showPayments}
              onClick={() => setShowPayments(!showPayments)}>Refunds and credits</button>
            {showPayments && !entry && <SavedResolutions key={token} token={token} />}
          </section>
          <SavedChats token={token} open={setEntry} />
          {error ? (
            <div className="space-y-3 rounded-xl border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] p-3">
              <p role="alert" className="text-sm text-[var(--status-danger-ink)]">{error}</p>
              <button
                type="button"
                onClick={onRetry}
                className="ui-button ui-button-secondary px-3 py-2 text-sm"
              >
                Retry history
              </button>
            </div>
          ) : !history ? (
            <p role="status" className="text-sm text-[var(--text-secondary)]">Loading your history…</p>
          ) : (
            <>
              <section aria-labelledby="customer-tickets-heading">
                <h3 id="customer-tickets-heading" className="mb-2 text-sm font-semibold">Recent tickets</h3>
                {history.recent_tickets?.length > 0 ? (
                  <ul className="divide-y divide-[var(--border-subtle)]">
                    {history.recent_tickets.map((ticket) => (
                      <li key={ticket.id} className={rowClass}>
                        <button className="ui-link text-left break-words text-sm font-medium" onClick={() => setEntry({ path: `tickets/${ticket.id}`, title: `Ticket #${ticket.id}` })}>#{ticket.id} · {ticket.subject}</button>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className={`badge badge-${ticket.status}`}>{ticket.status?.replaceAll("_", " ") || "Status unavailable"}</span>
                          <time dateTime={ticket.created_at} className="text-xs text-[var(--text-quiet)]">
                            {new Date(ticket.created_at).toLocaleDateString()}
                          </time>
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm text-[var(--text-secondary)]">No recent tickets.</p>
                )}
              </section>

              <section aria-labelledby="customer-orders-heading">
                <h3 id="customer-orders-heading" className="mb-2 text-sm font-semibold">Recent orders</h3>
                {history.recent_orders?.length > 0 ? (
                  <ul className="divide-y divide-[var(--border-subtle)]">
                    {history.recent_orders.map((order) => (
                      <li key={order.id} className={rowClass}>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <button className="ui-link text-sm font-medium" disabled={disabled}
                            onClick={() => onOrder(order)}>Order #{order.id}</button>
                          <span className="text-xs font-medium capitalize text-[var(--text-secondary)]">{order.status}</span>
                        </div>
                        {order.order_items?.length > 0 && (
                          <ul className="space-y-1 text-sm text-[var(--text-secondary)]">
                            {order.order_items.map((line) => (
                              <li key={line.line_number}>{line.products?.name ?? "Order item"} × {line.quantity}</li>
                            ))}
                          </ul>
                        )}
                        <time dateTime={order.order_date} className="block text-xs text-[var(--text-secondary)]">
                          {new Date(order.order_date).toLocaleDateString()}
                        </time>
                        {order.status === "delivered" && (
                          <div className="flex flex-wrap gap-3 pt-2 text-sm">
                            <button disabled={disabled} className="ui-link" onClick={() => onOrder(order)}>Report an issue</button>
                            <button disabled={disabled} className="ui-link" onClick={() => onReturn(order)}>Request a return</button>
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm text-[var(--text-secondary)]">No recent orders.</p>
                )}
              </section>
            </>
          )}
        </div>
      </div>
    </dialog>
  );
}

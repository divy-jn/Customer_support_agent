"use client";

import { useEffect, useRef } from "react";

const rowClass = "space-y-1 py-3";

export default function CustomerHistory({ customer, history, error, onClose, onRetry }) {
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
        {customer && (
          <div className="space-y-0.5 border-b border-[var(--border-subtle)] pb-4">
            <p className="break-words text-sm font-semibold">{customer.name}</p>
            <p className="break-words text-sm text-[var(--text-secondary)]">{customer.email}</p>
          </div>
        )}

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
                      <p className="break-words text-sm font-medium">#{ticket.id} · {ticket.subject}</p>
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
                        <p className="text-sm font-medium">Order #{order.id}</p>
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
    </dialog>
  );
}

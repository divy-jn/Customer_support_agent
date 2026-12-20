"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { agentFetch } from "../../lib/agent-auth";
import { API_BASE } from "../../lib/api";

function ArchiveRead({ path, children }) {
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await agentFetch(API_BASE + "/api/v1/dashboard/conversations" + path, {
          signal: controller.signal, cache: "no-store",
        });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (!controller.signal.aborted) setResult({ path, attempt, data });
      } catch {
        if (!controller.signal.aborted) setResult({ path, attempt, failed: true });
      }
    }
    void load();
    return () => controller.abort();
  }, [path, attempt]);

  if (result?.path !== path || result.attempt !== attempt) return <p role="status">Loading history…</p>;
  if (result.failed) return (
    <p role="alert">Could not load chat history. <button className="ui-link" onClick={() => setAttempt(attempt + 1)}>Retry</button></p>
  );
  return children(result.data);
}

function ChatList({ customerId }) {
  const [pages, setPages] = useState([null]);
  const [expanded, setExpanded] = useState(null);
  const query = new URLSearchParams();
  if (customerId !== null) query.set("customer_id", customerId);
  if (pages.at(-1)) query.set("before", pages.at(-1));

  function changePage(next) {
    setExpanded(null);
    setPages(next);
  }

  return (
    <div className="mx-auto max-w-3xl space-y-5 px-4 py-6 text-sm sm:px-6 sm:py-9">
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Chat history</h1>
        <p className="text-[var(--text-secondary)]">
          Saved conversations, including customers who have left. To reply, open <Link href="/agent/sessions" className="ui-link">live sessions</Link>.
        </p>
        {customerId !== null && (
          <p className="flex flex-wrap gap-3 break-all">
            Customer #{customerId} <Link href="/agent/history" className="ui-link">Show all customers</Link>
          </p>
        )}
      </header>
      <ArchiveRead path={query.size ? "?" + query : ""}>
        {({ items, next }) => (
          <>
            {items.length === 0 && <p>No saved chats yet.</p>}
            <ul className="divide-y divide-[var(--border-subtle)] rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              {items.map(chat => {
                const isOpen = expanded === chat.id;
                return (
                  <li key={chat.id}>
                    <button type="button" aria-expanded={isOpen} onClick={() => setExpanded(isOpen ? null : chat.id)}
                      className="flex w-full items-center gap-3 rounded-xl p-4 text-left hover:bg-[var(--bg-subtle)]">
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                          <strong className="break-words">{chat.customer_name || "Customer"} {chat.customer_id && "#" + chat.customer_id}</strong>
                          <time className="text-xs text-[var(--text-quiet)]" dateTime={chat.started_at}>{new Date(chat.started_at).toLocaleString()}</time>
                        </span>
                        <span className="mt-1 block truncate text-[var(--text-secondary)]">{chat.preview || "Support conversation"}</span>
                      </span>
                      <span aria-hidden="true" className="text-lg">{isOpen ? "−" : "+"}</span>
                    </button>
                    {isOpen && (
                      <div className="max-h-[60dvh] space-y-4 overflow-y-auto bg-[var(--bg-subtle)] p-4" role="region" aria-label="Saved messages" tabIndex={0}>
                        <ArchiveRead path={"/" + chat.id}>
                          {({ messages }) => messages.length ? messages.map((message, i) => (
                            <div key={i} className="break-words">
                              <strong className="text-xs text-[var(--text-secondary)]">{message.role === "customer" ? chat.customer_name || "Customer" : "Support"}</strong>
                              <p className="mt-1 whitespace-pre-wrap">{message.content}</p>
                            </div>
                          )) : <p>No saved messages.</p>}
                        </ArchiveRead>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            <div className="flex justify-between gap-4">
              {pages.length > 1 && <button className="ui-link" onClick={() => changePage(pages.slice(0, -1))}>Newer chats</button>}
              {next && <button className="ui-link ml-auto" onClick={() => changePage([...pages, next])}>Older chats</button>}
            </div>
          </>
        )}
      </ArchiveRead>
    </div>
  );
}

function History() {
  const customerId = useSearchParams().get("customer_id");
  return <ChatList key={customerId} customerId={customerId} />;
}

export default function HistoryPage() {
  return <Suspense fallback={null}><History /></Suspense>;
}

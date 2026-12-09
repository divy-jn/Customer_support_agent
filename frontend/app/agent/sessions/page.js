"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import EmptyState from "../../components/EmptyState";
import { API_BASE } from "../../lib/api";
import { agentFetch } from "../../lib/agent-auth";
import LiveConversation from "./LiveConversation";

const EMPTY_DRAFT = { text: "", messageId: null };

export default function LiveSessionsPage() {
  const [sessions, setSessions] = useState(null);
  const [queueError, setQueueError] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const [drafts, setDrafts] = useState({});
  const queueRequest = useRef(null);
  const sessionButton = useRef(null);
  const detailHeading = useRef(null);

  const refresh = useCallback(async () => {
    if (queueRequest.current) return;
    const controller = new AbortController();
    queueRequest.current = controller;
    try {
      const response = await agentFetch(`${API_BASE}/api/v1/dashboard/sessions`, {
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok) throw new Error("Could not load active sessions.");
      const data = await response.json();
      if (!Array.isArray(data.active_sessions)) throw new Error("Invalid session list.");
      if (controller.signal.aborted) return;
      setSessions(data.active_sessions);
      setQueueError(false);
    } catch {
      if (!controller.signal.aborted) setQueueError(true);
    } finally {
      if (queueRequest.current === controller) queueRequest.current = null;
    }
  }, []);

  useEffect(() => {
    const initialRefresh = setTimeout(refresh, 0);
    const interval = setInterval(() => {
      if (!document.hidden) void refresh();
    }, 5000);
    function refreshWhenVisible() {
      if (!document.hidden) void refresh();
    }
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => {
      document.removeEventListener("visibilitychange", refreshWhenVisible);
      clearTimeout(initialRefresh);
      clearInterval(interval);
      queueRequest.current?.abort();
      queueRequest.current = null;
    };
  }, [refresh]);

  function openConversation(event, sessionId) {
    sessionButton.current = event.currentTarget;
    setSelectedId(sessionId);
    requestAnimationFrame(() => detailHeading.current?.focus());
  }

  function backToQueue() {
    setSelectedId(null);
    requestAnimationFrame(() => sessionButton.current?.focus());
  }

  const updateDraft = useCallback((sessionId, update) => {
    setDrafts((previous) => {
      const current = previous[sessionId] ?? EMPTY_DRAFT;
      const next = update(current);
      return next === current ? previous : { ...previous, [sessionId]: next };
    });
  }, []);

  const flagEscalation = useCallback((sessionId) => {
    setSessions((previous) => previous?.map((session) => (
      session.session_id === sessionId ? { ...session, escalated: true } : session
    )) ?? previous);
  }, []);

  return (
    <div className="flex min-h-[calc(100dvh-var(--workspace-mobile-header,0px))] flex-1 flex-col lg:h-dvh lg:min-h-0 lg:flex-row">
      <section
        aria-labelledby="live-queue-heading"
        className={`${selectedId ? "hidden lg:flex" : "flex"} min-w-0 flex-col border-[var(--border)] bg-[var(--bg-secondary)] lg:w-80 lg:shrink-0 lg:border-r`}
      >
        <header className="border-b border-[var(--border)] px-4 py-4 lg:px-5">
          <h1 id="live-queue-heading" className="text-lg font-semibold tracking-tight">Live sessions</h1>
          {sessions && (
            <p className="mt-1 text-sm text-[var(--text-muted)]">
              {sessions.length} active {sessions.length === 1 ? "conversation" : "conversations"}
            </p>
          )}
        </header>

        {queueError && (
          <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] px-4 py-3 text-sm">
            <p role="alert" className="text-amber-300">
              {sessions ? "Could not refresh the queue. These results may be out of date." : "Could not load active sessions."}
            </p>
            <button type="button" onClick={refresh} className="min-h-9 rounded-md px-2 font-medium underline">Retry</button>
          </div>
        )}
        {!sessions && !queueError && (
          <p role="status" className="p-4 text-sm text-[var(--text-muted)]">Loading conversations…</p>
        )}
        {sessions?.length === 0 && !queueError && (
          <EmptyState title="No active sessions" description="Sessions appear when customers connect." />
        )}
        {sessions?.length > 0 && (
          <ul className="min-h-0 flex-1 overflow-y-auto">
            {sessions.map((session) => {
              const active = selectedId === session.session_id;
              return (
                <li key={session.session_id} className="border-b border-[var(--border)]">
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={(event) => openConversation(event, session.session_id)}
                    className={`w-full border-l-2 px-4 py-3 text-left transition-colors hover:bg-[var(--bg-card)] ${active ? "border-l-[var(--accent)] bg-[var(--bg-card)]" : "border-l-transparent"}`}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">
                        {session.last_message || "New conversation"}
                      </span>
                      {session.escalated && <span className="shrink-0 text-xs font-medium text-amber-300">Escalated</span>}
                    </span>
                    <span className="mt-1 block text-xs text-[var(--text-muted)]">
                      {session.session_id.slice(0, 8)} · {session.message_count} {session.message_count === 1 ? "message" : "messages"}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {selectedId ? (
        <LiveConversation
          key={selectedId}
          sessionId={selectedId}
          draft={drafts[selectedId] ?? EMPTY_DRAFT}
          updateDraft={updateDraft}
          onEscalation={flagEscalation}
          onBack={backToQueue}
          headingRef={detailHeading}
        />
      ) : (
        <div className="hidden flex-1 items-center justify-center lg:flex">
          <EmptyState title="Select a conversation" description="Open a session to read the transcript or take over from AI." />
        </div>
      )}
    </div>
  );
}

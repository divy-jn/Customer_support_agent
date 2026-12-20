"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE } from "../../lib/api";
import { agentFetch } from "../../lib/agent-auth";
import LiveConversation from "./LiveConversation";

const EMPTY_DRAFT = { text: "", messageId: null };

export default function LiveSessionsPage() {
  const [sessions, setSessions] = useState(null);
  const [queueError, setQueueError] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const [drafts, setDrafts] = useState({});
  const [search, setSearch] = useState("");
  const [escalatedOnly, setEscalatedOnly] = useState(false);
  const queueRequest = useRef(null);
  const sessionButton = useRef(null);
  const detailHeading = useRef(null);
  const searchInput = useRef(null);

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
    requestAnimationFrame(() => {
      const trigger = sessionButton.current?.isConnected ? sessionButton.current : searchInput.current;
      trigger?.focus();
    });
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

  const query = search.trim().toLowerCase();
  const matches = sessions?.filter((session) => {
    if (escalatedOnly && !session.escalated) return false;
    return !query || session.session_id.toLowerCase().includes(query)
      || session.last_message?.toLowerCase().includes(query);
  }) ?? [];
  const filtered = Boolean(query) || escalatedOnly;

  return (
    <div className="flex min-h-[calc(100dvh-var(--workspace-mobile-header,0px))] flex-1 flex-col lg:h-dvh lg:min-h-0 lg:flex-row">
      <section
        aria-labelledby="live-queue-heading"
        className={`${selectedId ? "hidden lg:flex" : "flex"} min-w-0 flex-col border-[var(--border)] bg-[var(--bg-secondary)] lg:w-[19rem] lg:shrink-0 lg:border-r`}
      >
        <header className="space-y-4 border-b border-[var(--border)] p-4 sm:p-5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
            <h1 id="live-queue-heading" className="text-lg font-semibold tracking-tight">Live sessions</h1>
            {sessions && (
              <p className="text-sm tabular-nums text-[var(--text-quiet)]">
                {filtered ? `${matches.length} of ${sessions.length}` : `${sessions.length} active`}
              </p>
            )}
          </div>
          <Link href="/agent/history" className="ui-link block text-sm">View saved chats</Link>
          <input
            ref={searchInput}
            aria-label="Search sessions"
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search sessions"
            className="ui-input w-full"
          />
          <div role="group" aria-label="Filter sessions" className="flex flex-wrap gap-2">
            <button type="button" aria-pressed={!escalatedOnly} onClick={() => setEscalatedOnly(false)}
              className={`ui-button min-h-8 px-2.5 text-xs ${escalatedOnly ? "ui-button-ghost" : "ui-button-secondary"}`}>
              All
            </button>
            <button type="button" aria-pressed={escalatedOnly} onClick={() => setEscalatedOnly(true)}
              className={`ui-button min-h-8 px-2.5 text-xs ${escalatedOnly ? "ui-button-secondary" : "ui-button-ghost"}`}>
              Escalated
            </button>
          </div>
        </header>

        {queueError && (
          <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] px-4 py-3 text-sm">
            <p role="alert" className="text-[var(--status-warning-ink)]">
              {sessions ? "Could not refresh the queue. These results may be out of date." : "Could not load active sessions."}
            </p>
            <button type="button" onClick={refresh} className="ui-button ui-button-secondary min-h-9 px-3">Retry</button>
          </div>
        )}
        {!sessions && !queueError && (
          <p role="status" className="p-4 text-sm text-[var(--text-quiet)]">Loading conversations…</p>
        )}
        {sessions?.length === 0 && !queueError && (
          <p className="px-5 py-8 text-sm text-[var(--text-quiet)]">No active sessions</p>
        )}
        {sessions?.length > 0 && matches.length === 0 && (
          <p role="status" className="px-5 py-8 text-sm text-[var(--text-quiet)]">No sessions match your filters.</p>
        )}
        {matches.length > 0 && (
          <ul className="min-h-0 flex-1 overflow-y-auto">
            {matches.map((session) => {
              const active = selectedId === session.session_id;
              return (
                <li key={session.session_id} className="border-b border-[var(--border)]">
                  <button
                    type="button"
                    aria-pressed={active}
                    onClick={(event) => openConversation(event, session.session_id)}
                    className={`w-full border-l-2 px-4 py-3.5 text-left transition-colors hover:bg-[var(--bg-card)] focus-visible:outline-offset-[-3px] ${active ? "border-l-[var(--accent)] bg-[var(--bg-card)]" : "border-l-transparent"}`}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">
                        {session.last_message || "New conversation"}
                      </span>
                      {session.escalated && <span className="ui-status ui-status-warning shrink-0">Escalated</span>}
                    </span>
                    <span className="mt-1.5 block text-xs tabular-nums text-[var(--text-quiet)]">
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
        <div className="hidden flex-1 items-center justify-center px-6 text-center lg:flex">
          <div>
            <h2 className="text-lg font-semibold tracking-tight">Select a conversation</h2>
            <p className="mt-2 text-sm text-[var(--text-quiet)]">Open a session to read the transcript or take over from AI.</p>
          </div>
        </div>
      )}
    </div>
  );
}

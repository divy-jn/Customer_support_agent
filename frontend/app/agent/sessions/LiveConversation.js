"use client";

import { useEffect, useRef, useState } from "react";
import { SessionClaimEvidence } from "../../components/ClaimEvidencePanel";
import { useLiveConversation } from "./useLiveConversation";

const SAVED_REPLIES = [
  { label: "Greeting", text: "Hello! I’m with the support team. How can I help?" },
  { label: "Checking", text: "I’ll look into this for you. Please give me a moment." },
  { label: "Escalation", text: "I’m asking our specialist team to review this." },
  { label: "Follow-up", text: "Is there anything else I can help you with?" },
  { label: "Apology", text: "I’m sorry for the inconvenience. Let me check what we can do." },
];

const connectionLabels = {
  connecting: "Connecting…",
  reconnecting: "Reconnecting…",
  live: "Live",
  disconnected: "Disconnected",
};

export default function LiveConversation({
  sessionId, draft, updateDraft, onEscalation, onBack, headingRef,
}) {
  const { connection, mode, messages, pending, error, send } = useLiveConversation(sessionId, updateDraft, onEscalation);
  const [showReplies, setShowReplies] = useState(false);
  const [showEvidence, setShowEvidence] = useState(false);
  const [atLatest, setAtLatest] = useState(true);
  const composer = useRef(null);
  const transcript = useRef(null);
  const ready = connection === "live" && (mode === "human" || mode === "ai");
  const humanMode = mode === "human";
  const canChangeMode = ready && !pending;

  function jumpToLatest() {
    const viewport = transcript.current;
    if (viewport) viewport.scrollTop = viewport.scrollHeight;
    setAtLatest(true);
  }

  useEffect(() => {
    const viewport = transcript.current;
    if (viewport && atLatest) viewport.scrollTop = viewport.scrollHeight;
  }, [messages, atLatest]);

  function setText(text) {
    updateDraft(sessionId, () => ({ text, messageId: null }));
  }

  function sendReply(event) {
    event.preventDefault();
    const text = draft.text.trim();
    if (!canChangeMode || !humanMode || !text) return;

    const messageId = draft.messageId || crypto.randomUUID();
    if (send({
      type: "agent_message",
      message: text,
      client_message_id: messageId,
    }, { label: "Sending reply…", messageId })) {
      updateDraft(sessionId, (current) => ({ ...current, messageId }));
    }
  }

  function changeMode() {
    if (!canChangeMode) return;
    const nextMode = humanMode ? "ai" : "human";
    send({
      type: humanMode ? "release" : "takeover",
      client_request_id: crypto.randomUUID(),
    }, {
      label: humanMode ? "Returning to AI…" : "Taking over…",
      mode: nextMode,
    });
  }

  return (
    <section aria-labelledby="conversation-heading" className="flex min-h-[calc(100dvh-var(--workspace-mobile-header,0px))] min-w-0 flex-1 flex-col bg-[var(--bg-primary)] lg:min-h-0">
      <header className="border-b border-[var(--border)] bg-[var(--bg-secondary)] px-4 py-3 sm:px-6">
        <button type="button" onClick={onBack} className="mb-2 min-h-10 text-sm font-medium underline lg:hidden">
          Back to sessions
        </button>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 ref={headingRef} tabIndex={-1} id="conversation-heading" className="text-base font-semibold">
              Conversation <span className="font-mono text-sm text-[var(--text-muted)]">{sessionId.slice(0, 8)}</span>
            </h2>
            <p role="status" className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-[var(--text-muted)]">
              <span>{connectionLabels[connection]}</span>
              {ready && (
                <>
                  <span aria-hidden="true">·</span>
                  <span className={humanMode ? "text-emerald-300" : "text-[var(--text-primary)]"}>
                    {humanMode ? "Support team is replying" : "AI assistant is replying"}
                  </span>
                </>
              )}
            </p>
          </div>
          <button
            type="button"
            onClick={changeMode}
            disabled={!canChangeMode}
            className="min-h-10 rounded-lg border border-[var(--border)] bg-[var(--bg-input)] px-3 text-sm font-medium hover:border-[var(--accent)] disabled:opacity-60"
          >
            {humanMode ? "Return to AI" : "Take over chat"}
          </button>
        </div>
        {pending && <p role="status" className="mt-2 text-sm text-[var(--text-secondary)]">{pending}</p>}
        {error && <p role="alert" className="mt-2 text-sm text-amber-300">{error}</p>}
      </header>

      <details onToggle={(event) => setShowEvidence(event.currentTarget.open)} className="max-h-[40dvh] shrink-0 overflow-y-auto border-b border-[var(--border)] px-4 py-2 sm:px-6">
        <summary className="min-h-8 cursor-pointer py-1 text-sm font-medium">Ticket evidence</summary>
        {showEvidence && <SessionClaimEvidence sessionId={sessionId} />}
      </details>

      <div
        ref={transcript}
        role="log"
        aria-label="Conversation transcript"
        tabIndex={0}
        onScroll={(event) => {
          const element = event.currentTarget;
          setAtLatest(element.scrollHeight - element.scrollTop - element.clientHeight < 48);
        }}
        className="h-[min(46dvh,24rem)] min-h-40 flex-1 space-y-3 overflow-y-auto px-4 py-4 sm:px-6 lg:h-auto"
      >
        {ready && !messages.length && <p className="text-sm text-[var(--text-muted)]">No messages in this conversation yet.</p>}
        {messages.map((message, index) => (
          <article
            key={message.message_id || index}
            className={`w-fit max-w-[90%] rounded-xl border px-3 py-2 sm:max-w-[80%] ${message.role === "customer" ? "ml-auto border-blue-500/35 bg-blue-500/10" : "border-[var(--border)] bg-[var(--bg-card)]"}`}
          >
            <p className="text-xs font-semibold text-[var(--text-secondary)]">
              {message.role === "customer" ? "Customer" : message.role === "system" ? "System" : message.agent_name || (message.human_agent ? "Support agent" : "AI assistant")}
              {message.escalated && <span className="ml-2 text-amber-300">Escalated</span>}
            </p>
            <p className="mt-1 text-sm leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">{message.content}</p>
            {message.timestamp && (
              <time dateTime={message.timestamp} className="mt-1 block text-xs text-[var(--text-muted)]">
                {new Date(message.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
              </time>
            )}
          </article>
        ))}
      </div>
      {!atLatest && (
        <button type="button" onClick={jumpToLatest} className="my-1 self-center rounded-lg px-3 py-2 text-sm font-medium underline">
          Jump to latest
        </button>
      )}

      <form onSubmit={sendReply} className="shrink-0 space-y-2 border-t border-[var(--border)] bg-[var(--bg-secondary)] px-4 py-3 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor="agent-reply" className="text-sm font-medium">Reply to customer</label>
          <button
            type="button"
            aria-expanded={showReplies}
            aria-controls="saved-replies"
            disabled={Boolean(pending) || Boolean(draft.messageId)}
            onClick={() => setShowReplies((visible) => !visible)}
            className="min-h-9 rounded-md px-2 text-sm text-[var(--text-secondary)] underline hover:text-[var(--text-primary)] disabled:opacity-60"
          >
            Saved replies
          </button>
        </div>
        <div hidden={!showReplies} id="saved-replies" className={showReplies ? "flex flex-wrap gap-2" : undefined}>
          {SAVED_REPLIES.map((reply) => (
            <button
              key={reply.label}
              type="button"
              disabled={Boolean(pending) || Boolean(draft.messageId)}
              onClick={() => {
                setText(reply.text);
                setShowReplies(false);
                composer.current?.focus();
              }}
              className="min-h-9 rounded-md border border-[var(--border)] bg-[var(--bg-input)] px-3 text-sm hover:border-[var(--accent)] disabled:opacity-60"
            >
              {reply.label}
            </button>
          ))}
        </div>
        <div className="flex items-start gap-2">
          <input
            ref={composer}
            id="agent-reply"
            type="text"
            value={draft.text}
            onChange={(event) => setText(event.target.value)}
            readOnly={Boolean(draft.messageId)}
            className="min-h-11 min-w-0 flex-1 rounded-lg border border-[var(--border)] bg-[var(--bg-input)] px-3 py-2 text-base"
          />
          <button
            type="submit"
            disabled={!draft.text.trim() || !canChangeMode || !humanMode}
            className="btn-glow min-h-11 shrink-0 rounded-lg px-4 text-sm font-medium disabled:opacity-60"
          >
            {draft.messageId && !pending ? "Retry" : "Send"}
          </button>
        </div>
        {draft.messageId && !pending ? (
          <div className="flex flex-wrap items-center gap-x-2 text-xs">
            <p role="status" className="text-amber-300">
              {ready ? "Delivery was not confirmed. Retry sends the same reply without duplicating it." : "Checking whether your reply was delivered…"}
            </p>
            {ready && (
              <button type="button" onClick={() => setText("")} className="min-h-9 underline">Clear draft</button>
            )}
          </div>
        ) : ready && !humanMode && (
          <p className="text-xs text-[var(--text-muted)]">Take over the chat to send a reply.</p>
        )}
      </form>
    </section>
  );
}

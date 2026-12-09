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

const messageAppearance = {
  customer: { label: "Customer", styles: "ml-auto border-transparent bg-[var(--bg-input)]" },
  support: { label: "Support agent", styles: "border-[var(--border)] border-l-[var(--accent)] bg-[var(--bg-card)]" },
  assistant: { label: "AI assistant", styles: "border-[var(--border)] bg-[var(--bg-secondary)]" },
  system: { label: "System", styles: "mx-auto border-transparent text-[var(--text-quiet)]" },
};

function ConversationMessage({ message }) {
  let sender = "assistant";
  if (message.role === "customer") sender = "customer";
  else if (message.role === "system") sender = "system";
  else if (message.human_agent) sender = "support";

  const { label, styles } = messageAppearance[sender];
  const agentName = typeof message.agent_name === "string" ? message.agent_name : "";
  const name = agentName.toLowerCase() === label.toLowerCase() ? "" : agentName;
  return (
    <article className={`w-fit max-w-[92%] rounded-lg border px-3.5 py-2.5 sm:max-w-[80%] ${styles}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
        <p className="font-medium text-[var(--text-secondary)]">
          {label}{name && ` · ${name}`}
        </p>
        {message.timestamp && (
          <time dateTime={message.timestamp} className="tabular-nums text-[var(--text-quiet)]">
            {new Date(message.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
          </time>
        )}
        {message.escalated && <span className="ui-status ui-status-warning">Escalated</span>}
      </div>
      <p className="mt-1 text-sm leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">{message.content}</p>
    </article>
  );
}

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
      <header className="shrink-0 border-b border-[var(--border)] bg-[var(--bg-secondary)] px-4 py-3.5 sm:px-6">
        <div className="mb-2 lg:hidden">
          <button type="button" onClick={onBack} className="ui-button ui-button-ghost min-h-10 px-2.5 text-sm">
            Back to sessions
          </button>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 ref={headingRef} tabIndex={-1} id="conversation-heading" className="text-base font-semibold">
              Conversation <span className="font-mono text-sm font-normal text-[var(--text-quiet)]">{sessionId.slice(0, 8)}</span>
            </h2>
            <p role="status" className="mt-2 flex flex-wrap items-center gap-2">
              <span className={`ui-status ${connection === "live" ? "ui-status-success" : "ui-status-warning"}`}>
                {connectionLabels[connection]}
              </span>
              {ready && (
                <span className={`ui-status ${humanMode ? "ui-status-success" : "ui-status-info"}`}>
                  {humanMode ? "Support team is replying" : "AI assistant is replying"}
                </span>
              )}
            </p>
          </div>
          <button
            type="button"
            onClick={changeMode}
            disabled={!canChangeMode}
            className="ui-button ui-button-secondary min-h-10 px-3 text-sm"
          >
            {humanMode ? "Return to AI" : "Take over chat"}
          </button>
        </div>
        {pending && <p role="status" className="mt-2 text-sm text-[var(--text-secondary)]">{pending}</p>}
        {error && <p role="alert" className="mt-2 text-sm text-[var(--status-warning-ink)]">{error}</p>}
      </header>

      <details onToggle={(event) => setShowEvidence(event.currentTarget.open)} className="max-h-[40dvh] shrink-0 overflow-y-auto border-b border-[var(--border)] bg-[var(--bg-secondary)] px-4 sm:px-6">
        <summary className="min-h-10 cursor-pointer py-2.5 text-sm font-medium text-[var(--text-secondary)]">Ticket evidence</summary>
        {showEvidence && <div className="pb-4"><SessionClaimEvidence sessionId={sessionId} /></div>}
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
        {ready && !messages.length && <p className="text-sm text-[var(--text-quiet)]">No messages in this conversation yet.</p>}
        {messages.map((message, index) => <ConversationMessage key={message.message_id || index} message={message} />)}
      </div>
      {!atLatest && (
        <button type="button" onClick={jumpToLatest} className="ui-button ui-button-ghost my-1 min-h-9 self-center px-3 text-sm">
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
            className="ui-button ui-button-ghost min-h-9 px-2.5 text-sm"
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
              className="ui-button ui-button-secondary min-h-8 px-2.5 text-xs"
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
            className="ui-input min-w-0 flex-1"
          />
          <button
            type="submit"
            disabled={!draft.text.trim() || !canChangeMode || !humanMode}
            className="ui-button ui-button-primary min-h-10 shrink-0 px-4 text-sm"
          >
            {draft.messageId && !pending ? "Retry" : "Send"}
          </button>
        </div>
        {draft.messageId && !pending ? (
          <div className="flex flex-wrap items-center gap-x-2 text-xs">
            <p role="status" className="text-[var(--status-warning-ink)]">
              {ready ? "Delivery was not confirmed. Retry sends the same reply without duplicating it." : "Checking whether your reply was delivered…"}
            </p>
            {ready && (
              <button type="button" onClick={() => setText("")} className="ui-button ui-button-ghost min-h-9 px-2.5">Clear draft</button>
            )}
          </div>
        ) : ready && !humanMode && (
          <p className="text-xs text-[var(--text-quiet)]">Take over the chat to send a reply.</p>
        )}
      </form>
    </section>
  );
}

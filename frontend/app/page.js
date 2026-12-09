"use client";

import Link from "next/link";
import { Suspense, useState, useRef, useEffect, useCallback, useSyncExternalStore } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import ApprovalCard from "./components/ApprovalCard";
import OrderTriage from "./components/OrderTriage";
import CustomerHistory from "./components/CustomerHistory";
import PasswordResetNotice from "./components/PasswordResetNotice";
import { API_BASE, WS_BASE } from "./lib/api";
import { closeTranscriptSocket, humanReplyFromEvent, mergeHumanReply, mergeTranscript } from "./lib/transcript.mjs";
import { getPortalToken, signIn, signOutIfCurrent, subscribeToAuth } from "./lib/supabase-auth";

const getCustomerToken = () => getPortalToken("customer");
const getServerCustomerToken = () => null;

const LEGACY_PROFILE_KEY = "intellisupport_customer";
const LEGACY_SESSION_KEY = "intellisupport_session_id";
const profileKey = (id) => `intellisupport_customer:${id}`;
const sessionKey = (id) => `intellisupport_session_id:${id}`;

function customerIdFromToken(token) {
  try {
    const claims = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    return String(claims.sub || "");
  } catch {
    return "";
  }
}

function readProfile(key, customerId) {
  try {
    const profile = JSON.parse(localStorage.getItem(key));
    return profile && String(profile.id) === customerId ? profile : null;
  } catch {
    return null;
  }
}

export default function CustomerChatPage() {
  const customerToken = useSyncExternalStore(subscribeToAuth, getCustomerToken, getServerCustomerToken);
  const [sessionNotice, setSessionNotice] = useState("");

  const endSession = useCallback((token, notice) => {
    if (getCustomerToken() !== token) return;
    setSessionNotice(notice);
    signOutIfCurrent("customer", token);
  }, []);

  if (!customerToken) return <CustomerSignIn key={sessionNotice} notice={sessionNotice} />;

  return <CustomerChat key={customerToken} customerToken={customerToken} endSession={endSession} />;
}

function CustomerChat({ customerToken, endSession }) {
  const customerId = customerIdFromToken(customerToken);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [sessionId, setSessionId] = useState(null);
  const [isConnected, setIsConnected] = useState(false);
  const [isTyping, setIsTyping] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [reconnectCountdown, setReconnectCountdown] = useState(0);
  const [chatMode, setChatMode] = useState("ai"); // "ai" or "human"
  const [joinedAgent, setJoinedAgent] = useState(null);
  const typingTimeoutRef = useRef(null);
  const [orderHelp, setOrderHelp] = useState(null);
  const activeOrderHelp = orderHelp?.ownerToken === customerToken ? orderHelp : null;
  const joinedAgentName = joinedAgent && joinedAgent.ownerToken === customerToken && joinedAgent.sessionId === sessionId
    ? joinedAgent.name : null;
  const [orderHelpPending, setOrderHelpPending] = useState(false);
  const orderHelpInFlight = useRef(false);

  const [identifiedCustomer, setIdentifiedCustomer] = useState(null);

  // Drawer
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [customerHistory, setCustomerHistory] = useState(null);
  const [historyError, setHistoryError] = useState("");

  // Auto-scroll
  const [autoScroll, setAutoScroll] = useState(true);

  const wsRef = useRef(null);
  const messagesContainerRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const historyRequestRef = useRef(null);
  const chatHeadingRef = useRef(null);
  const historyButtonRef = useRef(null);
  const connectWsRef = useRef(null);

  // Scroll the transcript itself, so the page and composer stay in place.
  useEffect(() => {
    const transcript = messagesContainerRef.current;
    if (autoScroll && transcript) transcript.scrollTop = transcript.scrollHeight;
  }, [messages, isTyping, autoScroll, orderHelp]);

  useEffect(() => {
    chatHeadingRef.current?.focus();
  }, []);

  const handleScroll = () => {
    const el = messagesContainerRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
    setAutoScroll(atBottom);
  };

  // ── WebSocket ──
  const connectWebSocket = useCallback(async () => {
    // Only skip if we already have a fully open connection
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) return;
    // Clean up any lingering socket (CONNECTING or CLOSING state)
    const previousSocket = wsRef.current;
    wsRef.current = null;
    closeTranscriptSocket(previousSocket);

    const token = customerToken;
    if (getCustomerToken() !== token) return;

    const savedSession = localStorage.getItem(sessionKey(customerId));
    const path = savedSession ? `/ws/chat/${encodeURIComponent(savedSession)}` : "/ws/chat";
    const wsUrl = `${WS_BASE}${path}?token=${encodeURIComponent(token)}`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;
    let repliesBeforeHistory = [];
    let socketSessionId = savedSession;

    ws.onopen = () => {
      if (wsRef.current !== ws) return;
      setIsConnected(true);
      setReconnecting(false);
      setReconnectCountdown(0);
      if (reconnectTimerRef.current) {
        clearInterval(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    };

    ws.onmessage = (event) => {
      if (wsRef.current !== ws || getCustomerToken() !== token) return;
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!data || data.type === "ping") return;

      if (data.type === "system") {
        if (data.session_id) {
          socketSessionId = data.session_id;
          setSessionId(socketSessionId);
          if (customerId) localStorage.setItem(sessionKey(customerId), socketSessionId);
        }
        if (data.mode) setChatMode(data.mode);
        if (Array.isArray(data.history)) {
          setOrderHelp(data.order_triage ? { ...data.order_triage, ownerToken: token } : null);
        }
        
        // Load history on reconnect, retaining a reply received before the snapshot.
        const earlyReplies = repliesBeforeHistory || [];
        repliesBeforeHistory = null;
        if (data.history?.length || earlyReplies.length) {
          setMessages(mergeTranscript((data.history || []).map(msg => ({
            role: msg.role === "customer" ? "customer" : "agent",
            content: msg.content,
            timestamp: msg.timestamp,
            agent_name: msg.agent_name || (msg.human_agent ? "Support Agent" : "Adi"),
            human_agent: msg.human_agent,
            message_id: msg.message_id,
            status: msg.role === "customer" ? "delivered" : undefined,
            approval: msg.approval || null,
          })), earlyReplies));
        } else if (data.message) {
          setMessages((prev) => {
            // Prevent duplicate welcome messages on reconnect
            if (prev.some(m => m.role === "system" && m.content === data.message)) {
              return prev;
            }
            return [
              ...prev,
              { role: "system", content: data.message, timestamp: data.timestamp },
            ];
          });
        }
        setIsTyping(false);
      } else if (data.type === "order_triage") {
        orderHelpInFlight.current = false;
        setOrderHelpPending(false);
        setOrderHelp((previous) => {
          const current = previous?.ownerToken === token ? previous : null;
          if (data.state && data.state.revision < (current?.state?.revision ?? 0)) return current;
          return { ...current, ...data, ownerToken: token };
        });
      } else if (data.type === "mode_change") {
        const name = data.mode === "human" && typeof data.agent_name === "string" ? data.agent_name.trim() : "";
        setJoinedAgent(name && socketSessionId ? { name, ownerToken: token, sessionId: socketSessionId } : null);
        setChatMode(data.mode);
        setIsTyping(false);
      } else if (data.type === "typing") {
        setIsTyping(true);
        // Auto-clear typing indicator after 120s as a safety net
        if (typingTimeoutRef.current) clearTimeout(typingTimeoutRef.current);
        typingTimeoutRef.current = setTimeout(() => setIsTyping(false), 120000);
      } else if (data.type === "human_message") {
        setIsTyping(false);
        if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
        const reply = { ...humanReplyFromEvent(data), status: "delivered" };
        repliesBeforeHistory?.push(reply);
        setMessages((prev) => mergeHumanReply(prev, reply));
      } else if (data.type === "agent_response") {
        setIsTyping(false);
        if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
        setMessages((prev) => [
          ...prev,
          {
            role: "agent",
            content: data.message,
            agent_name: data.agent_name || "Adi",
            timestamp: data.timestamp,
            status: "delivered",
            approval: data.approval || null,
          },
        ]);
      } else if (data.type === "error") {
        setIsTyping(false);
        if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
        setMessages((prev) => [
          ...prev,
          { role: "error", content: data.message, timestamp: data.timestamp },
        ]);
      }
    };

    ws.onclose = (event) => {
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      closeTranscriptSocket(ws);
      setIsConnected(false);
      setIsTyping(false);
      orderHelpInFlight.current = false;
      setOrderHelpPending(false);
      if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
      
      if (getCustomerToken() !== token) return;
      if (event.code === 1008) {
        localStorage.removeItem(sessionKey(customerId));
        endSession(token, "Your session ended. Sign in again to continue.");
        return;
      }

      setReconnecting(true);
      let countdown = 3;
      setReconnectCountdown(countdown);
      reconnectTimerRef.current = setInterval(() => {
        countdown--;
        setReconnectCountdown(countdown);
        if (countdown <= 0) {
          clearInterval(reconnectTimerRef.current);
          reconnectTimerRef.current = null;
          connectWsRef.current?.();
        }
      }, 1000);
    };

    ws.onerror = () => ws.close();
  }, [customerId, customerToken, endSession]);

  // Keep ref in sync so onclose always calls the latest connectWebSocket
  useEffect(() => {
    connectWsRef.current = connectWebSocket;
  }, [connectWebSocket]);

  useEffect(() => {
    const connectTimer = setTimeout(() => {
      const legacyProfile = readProfile(LEGACY_PROFILE_KEY, customerId);
      setIdentifiedCustomer(readProfile(profileKey(customerId), customerId) || legacyProfile);
      // Migrate an existing session only when its cached profile matches the JWT subject.
      if (legacyProfile && !localStorage.getItem(sessionKey(customerId))) {
        const legacySession = localStorage.getItem(LEGACY_SESSION_KEY);
        if (legacySession) localStorage.setItem(sessionKey(customerId), legacySession);
        localStorage.removeItem(LEGACY_SESSION_KEY);
      }
      void connectWebSocket();
    }, 0);

    return () => {
      clearTimeout(connectTimer);
      historyRequestRef.current?.abort();
      clearTimeout(typingTimeoutRef.current);
      clearInterval(reconnectTimerRef.current);
      const socket = wsRef.current;
      wsRef.current = null;
      closeTranscriptSocket(socket);
    };
  }, [connectWebSocket, customerId]);

  const loadHistory = async () => {
    if (!identifiedCustomer) return;
    const token = getPortalToken("customer");
    if (!token) return;
    historyRequestRef.current?.abort();
    const request = new AbortController();
    historyRequestRef.current = request;
    setHistoryError("");
    try {
      const res = await fetch(`${API_BASE}/api/v1/customers/${identifiedCustomer.id}/history`, {
        headers: { Authorization: `Bearer ${token}` },
        signal: request.signal,
      });
      if (request.signal.aborted || getPortalToken("customer") !== token) return;
      if (res.status === 401) {
        localStorage.removeItem(sessionKey(customerId));
        endSession(token, "Your session ended. Sign in again to continue.");
        return;
      }
      if (!res.ok) throw new Error(`Could not load your history (${res.status}).`);
      const data = await res.json();
      if (!request.signal.aborted && getPortalToken("customer") === token) setCustomerHistory(data);
    } catch (err) {
      if (!request.signal.aborted && getPortalToken("customer") === token) {
        setHistoryError(err instanceof TypeError ? "Could not load your history. Check your connection and try again." : err.message);
      }
    }
  };

  const closeHistory = useCallback(() => {
    setDrawerOpen(false);
    historyButtonRef.current?.focus();
  }, []);

  const toggleDrawer = () => {
    if (drawerOpen) {
      closeHistory();
    } else {
      setDrawerOpen(true);
      if (!customerHistory) void loadHistory();
    }
  };

  const nextReqIdRef = useRef(crypto.randomUUID());
  const getOpenSocket = () => {
    const socket = wsRef.current;
    return getCustomerToken() === customerToken && socket?.readyState === WebSocket.OPEN ? socket : null;
  };

  // ── Send Message ──
  const sendMessage = (e) => {
    e.preventDefault();
    const socket = getOpenSocket();
    if (!input.trim() || !socket) return;
    const msg = input.trim();
    const reqId = nextReqIdRef.current;
    nextReqIdRef.current = crypto.randomUUID(); // generate new id for the NEXT distinct action
    
    setMessages((prev) => [
      ...prev,
      { role: "customer", content: msg, timestamp: new Date().toISOString(), status: "sent", client_request_id: reqId },
    ]);
    socket.send(
      JSON.stringify({ message: msg, customer_id: identifiedCustomer?.id, client_request_id: reqId })
    );
    setInput("");
    setAutoScroll(true);
  };

  // ── Approval Action Handler ──
  const handleApprovalAction = (action, orderId, isConfirm) => {
    const socket = getOpenSocket();
    if (!socket) return;
    const reqId = nextReqIdRef.current;
    nextReqIdRef.current = crypto.randomUUID();

    let msgText = "";
    if (isConfirm) {
      if (action === "cancel_order") {
        msgText = `Yes, please cancel order #${orderId}`;
      } else if (action === "process_refund") {
        msgText = `Yes, please process refund for order #${orderId}`;
      } else {
        msgText = `Yes, proceed with ${action}`;
      }
    } else {
      if (action === "cancel_order") {
        msgText = `No, do not cancel order #${orderId}`;
      } else if (action === "process_refund") {
        msgText = `No, do not refund order #${orderId}`;
      } else {
        msgText = `No, cancel this action`;
      }
    }

    setMessages((prev) => [
      ...prev,
      { role: "customer", content: msgText, timestamp: new Date().toISOString(), status: "sent", client_request_id: reqId },
    ]);
    socket.send(
      JSON.stringify({ message: msgText, customer_id: identifiedCustomer?.id, client_request_id: reqId })
    );
    setAutoScroll(true);
  };

  const sendSuggestion = (text) => {
    const socket = getOpenSocket();
    if (!socket) return;
    const reqId = nextReqIdRef.current;
    nextReqIdRef.current = crypto.randomUUID();
    
    setMessages((prev) => [
      ...prev,
      { role: "customer", content: text, timestamp: new Date().toISOString(), status: "sent", client_request_id: reqId },
    ]);
    socket.send(JSON.stringify({ message: text, customer_id: identifiedCustomer?.id, client_request_id: reqId }));
    setAutoScroll(true);
  };

  const sendOrderHelp = (action) => {
    const socket = getOpenSocket();
    if (!socket || orderHelpInFlight.current) return;
    socket.send(JSON.stringify({
      type: "order_triage",
      client_request_id: crypto.randomUUID(),
      revision: activeOrderHelp?.state?.revision ?? 0,
      action,
    }));
    orderHelpInFlight.current = true;
    setOrderHelpPending(true);
    setAutoScroll(true);
  };

  const endChat = () => {
    if (getCustomerToken() !== customerToken) return;
    localStorage.removeItem(sessionKey(customerId));
    localStorage.removeItem(profileKey(customerId));
    if (readProfile(LEGACY_PROFILE_KEY, customerId)) {
      localStorage.removeItem(LEGACY_PROFILE_KEY);
      localStorage.removeItem(LEGACY_SESSION_KEY);
    }
    endSession(customerToken, "Chat ended.");
  };

  // Derived
  const hasMessages = messages.some((message) => message.role !== "system");
  const humanConnectionStatus = joinedAgentName
    ? `${joinedAgentName} joined the chat` : "Support team is replying";

  return (
    <div className="flex h-dvh min-h-0 overflow-hidden bg-[var(--bg-primary)]">
      <div className="relative flex min-w-0 flex-1 flex-col">
        <header className="shrink-0 border-b border-[var(--border)] bg-[var(--bg-secondary)]">
          <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-3 sm:px-6">
            <div className="min-w-0">
              <h1 ref={chatHeadingRef} tabIndex={-1} className="text-base font-semibold tracking-tight">Customer support</h1>
              <div className="mt-1 flex items-center gap-1.5 text-xs">
                <span aria-hidden="true" className={`size-1.5 shrink-0 rounded-full ${isConnected ? "bg-emerald-400" : "bg-amber-400"}`} />
                <span role="status" className="text-[var(--text-secondary)]">
                  {isConnected
                    ? chatMode === "human" ? humanConnectionStatus : "Online — typically replies instantly"
                    : reconnecting ? "Reconnecting…" : "Connecting…"}
                </span>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {identifiedCustomer && (
                <button
                  type="button"
                  ref={historyButtonRef}
                  onClick={toggleDrawer}
                  aria-label={`View history for ${identifiedCustomer.name}`}
                  aria-expanded={drawerOpen}
                  aria-controls={drawerOpen ? "customer-history" : undefined}
                  className="min-h-10 rounded-lg border border-[var(--border)] px-3 text-sm font-medium hover:bg-[var(--bg-input)]"
                >
                  History
                </button>
              )}
              <button
                type="button"
                onClick={endChat}
                className="min-h-10 rounded-lg px-3 text-sm font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-input)] hover:text-[var(--text-primary)]"
              >
                End Chat
              </button>
            </div>
          </div>
        </header>
        {reconnecting && (
          <p className="shrink-0 border-b border-amber-500/30 bg-amber-950/30 px-4 py-2 text-center text-xs text-amber-200">
            Connection lost. Retrying{reconnectCountdown > 0 ? ` in ${reconnectCountdown}s` : " now"}.
          </p>
        )}

        {/* Messages */}
        <main
          ref={messagesContainerRef}
          onScroll={handleScroll}
          className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-5 sm:px-6 sm:py-8"
        >
          <div className="max-w-3xl mx-auto space-y-4">

            {!hasMessages && !activeOrderHelp && (
              <section aria-labelledby="chat-start-heading" className="mx-auto max-w-lg rounded-2xl border border-[var(--border)] bg-[var(--bg-card)] p-5 sm:mt-10 sm:p-7">
                <h2 id="chat-start-heading" className="text-xl font-semibold tracking-tight">How can we help?</h2>
                <div className="mt-4 grid gap-2 sm:grid-cols-2">
                  <button
                    type="button"
                    onClick={() => sendOrderHelp({ kind: "open" })}
                    disabled={!isConnected || orderHelpPending}
                    className="min-h-11 rounded-lg bg-indigo-600 px-3 py-2 text-left text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50 sm:col-span-2"
                  >
                    Help with an order
                  </button>
                  {["Check my ticket status", "Talk to a human agent", "I need help with a product", "Track my order"].map((suggestion) => (
                    <button
                      type="button"
                      key={suggestion}
                      onClick={() => sendSuggestion(suggestion)}
                      disabled={!isConnected}
                      className="min-h-11 rounded-lg border border-[var(--border)] px-3 py-2 text-left text-sm font-medium hover:bg-[var(--bg-input)] disabled:opacity-50"
                    >
                      {suggestion}
                    </button>
                  ))}
                </div>
              </section>
            )}

            {/* Message bubbles */}
            {messages.map((msg, i) => (
              <div
                key={msg.message_id || msg.client_request_id || i}
                className={`flex ${
                  msg.role === "customer" ? "justify-end" : "justify-start"
                } ${
                  msg.role === "customer" ? "chat-bubble-customer" : "chat-bubble-agent"
                }`}
              >
                {/* Agent avatar */}
                {msg.role === "agent" && (
                  <div aria-hidden="true" className="mr-2 mt-1 flex size-8 shrink-0 items-center justify-center rounded-lg border border-[var(--border)] bg-[var(--bg-input)] text-[10px] font-bold text-[var(--text-secondary)]">
                    {msg.human_agent ? "CS" : "AI"}
                  </div>
                )}

                <div
                  className={`min-w-0 max-w-[90%] break-words rounded-2xl px-3 py-3 sm:max-w-[78%] sm:px-4 ${
                    msg.role === "customer"
                      ? "rounded-br-md bg-indigo-600 text-white"
                      : msg.role === "system"
                      ? "bg-[var(--bg-card)]/50 text-[var(--text-muted)] text-center text-[11px] mx-auto border border-[var(--border)]/50 rounded-full px-4 py-1.5"
                      : msg.role === "error"
                      ? "bg-red-950/30 border border-red-500/20 text-red-300 text-sm"
                      : "bg-[var(--bg-card)] border border-[var(--border)] text-[var(--text-primary)] rounded-bl-md"
                  }`}
                >
                  {/* Human Agent badge */}
                  {msg.role === "agent" && (
                    <div className="mb-1.5">
                      <span className="text-xs font-semibold text-[var(--text-secondary)]">
                        {msg.human_agent ? msg.agent_name || "Support agent" : "AI assistant"}
                      </span>
                    </div>
                  )}

                  {/* Content */}
                  {msg.role === "agent" ? (
                    <div
                      className="text-sm leading-relaxed whitespace-pre-wrap markdown-body"
                    >
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
                      {msg.approval && (
                        <ApprovalCard
                          approval={msg.approval}
                          onAction={handleApprovalAction}
                          isLatest={isConnected && i === messages.length - 1}
                        />
                      )}
                    </div>
                  ) : (
                    <p className="text-sm leading-relaxed whitespace-pre-wrap">{msg.content}</p>
                  )}

                  {/* Timestamp + status */}
                  {msg.timestamp && msg.role !== "system" && (
                    <div className={`flex items-center gap-1.5 mt-1.5 ${msg.role === "customer" ? "justify-end" : ""}`}>
                      <span className={`text-[10px] ${msg.role === "customer" ? "text-white/90" : "text-[var(--text-muted)]"}`}>
                        {new Date(msg.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                      </span>
                      {msg.role === "customer" && msg.status && (
                        <span className="text-[10px] text-white/90">
                          {msg.status === "sent" ? "✓" : msg.status === "delivered" ? "✓✓" : ""}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>
            ))}

            {/* Typing indicator */}
            {isTyping && (
              <div className="flex justify-start chat-bubble-agent">
                <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-indigo-500 to-purple-600 flex items-center justify-center text-white text-[10px] font-bold mr-2 mt-1 shrink-0 shadow-md shadow-indigo-500/20">
                  AI
                </div>
                <div role="status" className="bg-[var(--bg-card)] border border-[var(--border)] rounded-xl px-4 py-3 flex items-center gap-1.5">
                  <span className="sr-only">Support is preparing a reply</span>
                  <span className="w-2 h-2 rounded-full bg-indigo-400 typing-dot" />
                  <span className="w-2 h-2 rounded-full bg-indigo-400 typing-dot" />
                  <span className="w-2 h-2 rounded-full bg-indigo-400 typing-dot" />
                </div>
              </div>
            )}

            <OrderTriage
              reply={activeOrderHelp}
              customerToken={customerToken}
              send={sendOrderHelp}
              disabled={!isConnected || orderHelpPending}
              closeOrders={() => setOrderHelp((reply) => ({ ...reply, orders: null }))}
            />

          </div>
        </main>
        {!autoScroll && (
          <button
            type="button"
            onClick={() => setAutoScroll(true)}
            className="absolute bottom-32 right-4 z-10 rounded-full border border-[var(--border)] bg-[var(--bg-card)] px-3 py-2 text-xs font-medium shadow-lg sm:right-6"
          >
            Jump to latest
          </button>
        )}

        {/* Input Bar */}
        <div className="shrink-0 border-t border-[var(--border)] bg-[var(--bg-secondary)] pb-[env(safe-area-inset-bottom)]">
          <form onSubmit={sendMessage} className="mx-auto max-w-3xl px-4 py-3 sm:px-6">
            {(hasMessages || activeOrderHelp) && (
              <button
                type="button"
                onClick={() => sendOrderHelp({ kind: "open" })}
                disabled={!isConnected || orderHelpPending}
                className="mb-2 min-h-9 rounded-lg border border-[var(--border)] px-3 text-sm font-medium hover:bg-[var(--bg-input)] disabled:opacity-50"
              >
                Help with an order
              </button>
            )}
            <div className="flex gap-2 items-end">
              <div className="flex-1 relative">
                <input
                  aria-label="Your message"
                  type="text"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder={isConnected ? "Type your message..." : "Connecting..."}
                  disabled={!isConnected}
                  className="w-full bg-[var(--bg-input)] border border-[var(--border)] rounded-lg px-3 py-3 text-base sm:text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20 transition-all disabled:opacity-50"
                />
              </div>
              <button
                type="submit"
                disabled={!input.trim() || !isConnected}
                aria-label="Send message"
                className="group flex size-11 shrink-0 items-center justify-center rounded-lg bg-indigo-600 text-white hover:bg-indigo-500 disabled:opacity-40"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  className="w-5 h-5 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 transition-transform"
                  viewBox="0 0 24 24"
                  fill="currentColor"
                >
                  <path d="M3.478 2.405a.75.75 0 00-.926.94l2.432 7.905H13.5a.75.75 0 010 1.5H4.984l-2.432 7.905a.75.75 0 00.926.94 60.519 60.519 0 0018.445-8.986.75.75 0 000-1.218A60.517 60.517 0 003.478 2.405z" />
                </svg>
              </button>
            </div>
            <p className="mt-2 text-xs text-[var(--text-muted)]">AI replies can make mistakes.</p>
          </form>
        </div>
      </div>

      {drawerOpen && (
        <CustomerHistory
          customer={identifiedCustomer}
          history={customerHistory}
          error={historyError}
          onClose={closeHistory}
          onRetry={loadHistory}
        />
      )}
    </div>
  );
}

function CustomerSignIn({ notice }) {
  const [customerEmail, setCustomerEmail] = useState("");
  const [customerPassword, setCustomerPassword] = useState("");
  const [signInError, setSignInError] = useState("");
  const [identifying, setIdentifying] = useState(false);
  const signInHeadingRef = useRef(null);

  useEffect(() => {
    signInHeadingRef.current?.focus();
  }, []);

  const handleIdentify = async (event) => {
    event.preventDefault();
    if (!customerEmail.trim() || !customerPassword || identifying) return;
    setSignInError("");
    setIdentifying(true);
    try {
      const customer = await signIn("customer", customerEmail, customerPassword);
      localStorage.removeItem(sessionKey(customer.id));
      if (readProfile(LEGACY_PROFILE_KEY, String(customer.id))) localStorage.removeItem(LEGACY_SESSION_KEY);
      localStorage.setItem(profileKey(customer.id), JSON.stringify(customer));
    } catch (err) {
      setSignInError(err.message || "Sign-in failed. Please try again.");
    } finally {
      setCustomerPassword("");
      setIdentifying(false);
    }
  };

  return (
    <main className="grid min-h-dvh place-items-center bg-[var(--bg-primary)] px-4 py-8">
      <section className="w-full max-w-md rounded-2xl border border-[var(--border)] bg-[var(--bg-card)] p-6 sm:p-8">
        <p className="mb-2 text-sm font-semibold text-[var(--accent-hover)]">Customer support</p>
        <h1 ref={signInHeadingRef} tabIndex={-1} className="text-2xl font-semibold tracking-tight">Sign in for support</h1>
        <p className="mt-2 text-sm leading-relaxed text-[var(--text-secondary)]">
          Track an order, check a ticket, or talk to the support team.
        </p>
        <Suspense fallback={null}><PasswordResetNotice /></Suspense>
        {notice && <p className="mt-3 text-sm text-[var(--text-secondary)]" role="status">{notice}</p>}
        <form onSubmit={handleIdentify} className="mt-6 space-y-4">
          <label className="grid gap-1.5 text-sm font-medium">
            Email
            <input
              id="customer-email"
              type="email"
              autoComplete="username"
              required
              value={customerEmail}
              onChange={(event) => setCustomerEmail(event.target.value)}
              className="min-h-11 w-full rounded-lg border border-[var(--border)] bg-[var(--bg-input)] px-3 text-base"
            />
          </label>
          <label className="grid gap-1.5 text-sm font-medium">
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={customerPassword}
              onChange={(event) => setCustomerPassword(event.target.value)}
              className="min-h-11 w-full rounded-lg border border-[var(--border)] bg-[var(--bg-input)] px-3 text-base"
            />
          </label>
          {signInError && <p role="alert" className="text-sm text-red-300">{signInError}</p>}
          <button
            type="submit"
            disabled={identifying || !customerEmail.trim() || !customerPassword}
            className="min-h-11 w-full rounded-lg bg-indigo-600 px-4 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {identifying ? "Signing in…" : "Sign in"}
          </button>
          <Link href="/reset-password" className="inline-flex min-h-10 items-center text-sm font-medium text-[var(--accent-hover)] underline underline-offset-4">
            Forgot password?
          </Link>
        </form>
      </section>
    </main>
  );
}

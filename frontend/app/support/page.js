"use client";

import Link from "next/link";
import { Suspense, useState, useRef, useEffect, useCallback, useSyncExternalStore } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import ApprovalCard from "../components/ApprovalCard";
import { photoAccept, selectionError } from "../components/ClaimPhotoUpload";
import OrderTriage from "../components/OrderTriage";
import CustomerHistory from "../components/CustomerHistory";
import PasswordResetNotice from "../components/PasswordResetNotice";
import ThemeToggle from "../components/ThemeToggle";
import { API_BASE, WS_BASE } from "../lib/api";
import { closeTranscriptSocket, humanReplyFromEvent, mergeHumanReply, mergeTranscript } from "../lib/transcript.mjs";
import { getPortalToken, signIn, signInDemo, signOutIfCurrent, subscribeToAuth } from "../lib/supabase-auth";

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
  const [chatNumber, setChatNumber] = useState(0);
  const [sessionNotice, setSessionNotice] = useState("");

  const endSession = useCallback((token, notice) => {
    if (getCustomerToken() !== token) return;
    setSessionNotice(notice);
    signOutIfCurrent("customer", token);
  }, []);

  if (!customerToken) return <CustomerSignIn key={sessionNotice} notice={sessionNotice} />;

  return <CustomerChat key={`${customerToken}:${chatNumber}`} startFresh={() => setChatNumber(n => n + 1)} customerToken={customerToken} endSession={endSession} />;
}

function CustomerChat({ customerToken, endSession, startFresh }) {
  const customerId = customerIdFromToken(customerToken);
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [photoDraft, setPhotoDraft] = useState([]);
  const [photoError, setPhotoError] = useState("");
  const messageInput = useRef(null);
  const photoPicker = useRef(null);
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
  const currentClaim = activeOrderHelp?.orders ? null : activeOrderHelp?.state;
  const photoStep = currentClaim?.claim_id && currentClaim.claim_id === activeOrderHelp?.assessment?.claim_id
    ? activeOrderHelp.assessment.next_step : null;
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
  // A different tab can open another conversation while this one reconnects.
  const tabSession = useRef(null);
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

    const savedSession = tabSession.current || localStorage.getItem(sessionKey(customerId));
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
          if (socketSessionId && socketSessionId !== data.session_id) {
            setPhotoDraft([]);
            setPhotoError("");
          }
          socketSessionId = data.session_id;
          tabSession.current = socketSessionId;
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
            client_request_id: msg.client_request_id,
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
      } else if (data.type === "customer_message") {
        const entry = {
          role: "customer", content: data.message, timestamp: data.timestamp,
          client_request_id: data.client_request_id, status: "delivered",
        };
        repliesBeforeHistory?.push(entry);
        setMessages((prev) => prev.some((msg) => msg.client_request_id === entry.client_request_id)
          ? prev : [...prev, entry]);
      } else if (data.type === "human_message") {
        setIsTyping(false);
        if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
        const reply = { ...humanReplyFromEvent(data), status: "delivered" };
        repliesBeforeHistory?.push(reply);
        setMessages((prev) => mergeHumanReply(prev, reply));
      } else if (data.type === "agent_response") {
        setIsTyping(false);
        if (typingTimeoutRef.current) { clearTimeout(typingTimeoutRef.current); typingTimeoutRef.current = null; }
        const reply = {
          role: "agent", content: data.message, message_id: data.message_id,
          agent_name: data.agent_name || "Adi", timestamp: data.timestamp,
          status: "delivered", approval: data.approval || null,
        };
        repliesBeforeHistory?.push(reply);
        setMessages((prev) => data.message_id && prev.some((m) => m.message_id === data.message_id)
          ? prev : [...prev, reply]);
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
      void loadHistory();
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
  const handleApprovalAction = (approval, confirm, details = {}) => {
    const socket = getOpenSocket();
    if (!socket || !approval.approval_id || !approval.params?.order_id) return;
    socket.send(JSON.stringify({
      type: "approval_response",
      decision: confirm ? "confirm" : "reject",
      approval_id: approval.approval_id,
      action: approval.action,
      order_id: approval.params.order_id,
      client_request_id: crypto.randomUUID(),
      ...details,
    }));
    setIsTyping(true);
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

  function chooseChatPhotos(event) {
    const picked = Array.from(event.target.files || []);
    event.target.value = "";
    if (!picked.length) return;
    const next = [...photoDraft, ...picked];
    const error = selectionError(next);
    setPhotoError(error);
    if (error) return;
    setPhotoDraft(next);
    setAutoScroll(true);
    if (!activeOrderHelp?.orders && !activeOrderHelp?.state) sendOrderHelp({ kind: "open" });
  }

  const continueChat = (target) => {
    if (!target || !customerId || getCustomerToken() !== customerToken) return;
    if (target === sessionId) {
      closeHistory();
      requestAnimationFrame(() => messageInput.current?.focus());
      return;
    }
    if ((input.trim() || photoDraft.length) && !window.confirm("Switch chats? Unsent text and photos will be cleared.")) return;
    localStorage.setItem(sessionKey(customerId), target);
    startFresh();
  };

  const newChat = () => {
    if (getCustomerToken() !== customerToken) return;
    if (!window.confirm("Start a new chat? You can continue saved chats from History. Unsent text and photos will be cleared.")) return;
    localStorage.removeItem(sessionKey(customerId));
    localStorage.removeItem(LEGACY_SESSION_KEY);
    startFresh();
  };

  const endChat = () => {
    if (getCustomerToken() !== customerToken) return;
    // Keep only the account-scoped chat pointer for the next verified sign-in.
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
    <div className="flex h-dvh min-h-0 overflow-hidden bg-[var(--bg-canvas)]">
      <div className="relative flex min-w-0 flex-1 flex-col">
        <header className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <div className="mx-auto grid min-h-[55px] max-w-5xl grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-4 py-2 sm:px-6">
            <div className="min-w-0">
              <h1 ref={chatHeadingRef} tabIndex={-1} className="text-sm font-semibold tracking-tight focus:outline-none">Customer support</h1>
              <div className="mt-0.5 flex items-center gap-1.5 text-xs">
                <span aria-hidden="true" className={`size-1.5 shrink-0 rounded-full ${isConnected ? "bg-[var(--status-success-ink)]" : "bg-[var(--status-warning-ink)]"}`} />
                <span role="status" className="text-[var(--text-quiet)]">
                  {isConnected
                    ? chatMode === "human" ? humanConnectionStatus : "Online — typically replies instantly"
                    : reconnecting ? "Reconnecting…" : "Connecting…"}
                </span>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-1 sm:gap-2">
              {!drawerOpen && (
                <button type="button" className="ui-button ui-button-ghost hidden px-2 py-2 text-sm sm:inline-flex"
                  onClick={newChat}>New Chat</button>
              )}
              {identifiedCustomer && (
                <button
                  type="button"
                  ref={historyButtonRef}
                  onClick={toggleDrawer}
                  aria-label={`View history for ${identifiedCustomer.name}`}
                  aria-expanded={drawerOpen}
                  aria-controls={drawerOpen ? "customer-history" : undefined}
                  className="ui-button ui-button-secondary px-2 py-2 text-xs sm:px-3 sm:text-sm"
                >
                  History
                </button>
              )}
              <button
                type="button"
                onClick={endChat}
                className="ui-button ui-button-ghost px-2 py-2 text-xs sm:px-3 sm:text-sm"
              >
                End Chat
              </button>
              <ThemeToggle />
            </div>
          </div>
        </header>
        {reconnecting && (
          <p className="shrink-0 border-b border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-4 py-2 text-center text-xs text-[var(--status-warning-ink)]">
            Connection lost. Retrying{reconnectCountdown > 0 ? ` in ${reconnectCountdown}s` : " now"}.
          </p>
        )}

        {/* Messages */}
        <main
          ref={messagesContainerRef}
          onScroll={handleScroll}
          className="relative min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-6 sm:px-6 sm:py-8"
        >
          <div className="mx-auto max-w-[740px] space-y-5">

            {!hasMessages && !activeOrderHelp && !photoDraft.length && (
              <section aria-labelledby="chat-start-heading" className="mx-auto max-w-xl pb-4 pt-7 text-center sm:pt-16">
                <h2 id="chat-start-heading" className="text-[22px] font-semibold tracking-tight">How can we help?</h2>
                <div className="mt-5 flex flex-wrap justify-center gap-2">
                  <button
                    type="button"
                    onClick={() => sendOrderHelp({ kind: "open" })}
                    disabled={!isConnected || orderHelpPending}
                    className="ui-button ui-button-secondary min-h-10 rounded-full! px-3 py-2 text-sm"
                  >
                    Help with an order
                  </button>
                  {["Check my ticket status", "Talk to a human agent", "I need help with a product", "Track my order"].map((suggestion) => (
                    <button
                      type="button"
                      key={suggestion}
                      onClick={() => sendSuggestion(suggestion)}
                      disabled={!isConnected}
                      className="ui-button ui-button-secondary min-h-10 rounded-full! px-3 py-2 text-sm"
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
                <div
                  className={`min-w-0 max-w-[90%] break-words rounded-xl px-3.5 py-3 sm:max-w-[82%] sm:px-4 ${
                    msg.role === "customer"
                      ? "bg-[var(--chat-customer-bg)] text-[var(--chat-customer-ink)]"
                      : msg.role === "system"
                      ? "mx-auto bg-[var(--bg-subtle)] text-center text-xs text-[var(--text-quiet)]"
                      : msg.role === "error"
                      ? "border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] text-[var(--status-danger-ink)]"
                      : "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-primary)]"
                  }`}
                >
                  {msg.role === "agent" && (
                    <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="text-xs font-medium text-[var(--text-quiet)]">
                        {msg.human_agent ? msg.agent_name || "Support agent" : "AI assistant"}
                      </span>
                      {msg.human_agent && (
                        <span className="rounded-full bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--text-quiet)]">
                          Human support
                        </span>
                      )}
                    </div>
                  )}

                  {/* Content */}
                  {msg.role === "agent" ? (
                    <div
                      className="markdown-body whitespace-pre-wrap text-sm leading-[1.55]"
                    >
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
                      {msg.approval && (
                        <ApprovalCard
                          approval={msg.approval}
                          onAction={handleApprovalAction}
                          isLatest={isConnected && !isTyping && i === messages.length - 1}
                        />
                      )}
                    </div>
                  ) : (
                    <p className="whitespace-pre-wrap text-sm leading-[1.55]">{msg.content}</p>
                  )}

                  {/* Timestamp + status */}
                  {msg.timestamp && msg.role !== "system" && (
                    <div className={`flex items-center gap-1.5 mt-1.5 ${msg.role === "customer" ? "justify-end" : ""}`}>
                      <span className={`text-[11px] tabular-nums ${msg.role === "customer" ? "text-white/75" : "text-[var(--text-quiet)]"}`}>
                        {new Date(msg.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                      </span>
                      {msg.role === "customer" && msg.status && (
                        <span className="text-[11px] text-white/75">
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
                <div role="status" className="flex items-center gap-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3">
                  <span className="sr-only">Support is preparing a reply</span>
                  <span className="typing-dot size-1.5 rounded-full bg-[var(--text-quiet)]" />
                  <span className="typing-dot size-1.5 rounded-full bg-[var(--text-quiet)]" />
                  <span className="typing-dot size-1.5 rounded-full bg-[var(--text-quiet)]" />
                </div>
              </div>
            )}

            <OrderTriage
              reply={activeOrderHelp}
              photoDraft={photoDraft}
              clearDraft={() => { setPhotoDraft([]); setPhotoError(""); }}
              customerToken={customerToken}
              send={sendOrderHelp}
              disabled={!isConnected || orderHelpPending}
              closeOrders={() => setOrderHelp((reply) => ({ ...reply, orders: null }))}
            />

          </div>
        </main>
        <div className="relative shrink-0 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 pb-[env(safe-area-inset-bottom)] sm:px-6">
          {!autoScroll && (
            <button
              type="button"
              onClick={() => setAutoScroll(true)}
              className="ui-button ui-button-secondary absolute right-4 bottom-full z-10 mb-3 px-3 py-2 text-xs sm:right-6"
            >
              Jump to latest
            </button>
          )}
          <form onSubmit={sendMessage} className="mx-auto max-w-[740px] py-3">
            {photoDraft.length > 0 && (
              <div className="mb-2 space-y-1 text-sm">
                <p role="status" className="text-[var(--text-secondary)]">
                  On this device only.{" "}
                  {photoStep === "evidence_required"
                    ? "Review your photos above before submitting."
                    : photoStep
                      ? "This claim does not currently request photos."
                      : "Choose your order and issue, then check the next step. Sending a message sends text only."}
                </p>
                <ul aria-label="Photos on this device" className="flex gap-2 overflow-x-auto">
                  {photoDraft.map((file, i) => (
                    <li key={i} className="flex max-w-[75%] shrink-0 items-center rounded-lg bg-[var(--bg-subtle)] pl-3">
                      <span className="truncate">{file.name}</span>
                      <button type="button" className="ui-button ui-button-ghost shrink-0 px-3 py-2"
                        aria-label={`Discard ${file.name}`} onClick={() => {
                          setPhotoDraft(photoDraft.filter((_, index) => index !== i));
                          setPhotoError("");
                        }}>&times;</button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {photoError && <p role="alert" className="text-sm text-[var(--status-danger-ink)]">{photoError}</p>}
            <div className="flex items-center gap-2">
              <input ref={photoPicker} type="file" multiple hidden accept={photoAccept} onChange={chooseChatPhotos} />
              <button type="button" disabled={!isConnected} onClick={() => photoPicker.current.click()}
                className="ui-button ui-button-ghost mb-2 -ml-2 gap-1 px-2 py-1.5 text-sm">
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="m21 10-9.5 9.5a6 6 0 0 1-8.5-8.5l9-9a4 4 0 0 1 5.7 5.7l-9 9a2 2 0 0 1-2.8-2.8L14 6" />
                </svg>
                Add photos
              </button>
              {(hasMessages || activeOrderHelp || photoDraft.length > 0) && (
                <button
                  type="button"
                  onClick={() => sendOrderHelp({ kind: "open" })}
                  disabled={!isConnected || orderHelpPending}
                  className="ui-button ui-button-ghost mb-2 -ml-2 px-2 py-1.5 text-sm"
                >
                  Help with an order
                </button>
              )}
            </div>
            <div className="flex gap-2 items-end">
              <div className="flex-1 relative">
                <input
                  ref={messageInput}
                  aria-label="Your message"
                  type="text"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder={isConnected ? "Type your message..." : "Connecting..."}
                  disabled={!isConnected}
                  className="ui-input min-h-11 w-full text-base sm:text-sm"
                />
              </div>
              <button
                type="submit"
                disabled={!input.trim() || !isConnected}
                aria-label="Send message"
                className="ui-button ui-button-primary size-11 shrink-0 p-0"
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  aria-hidden="true"
                  className="size-4"
                  viewBox="0 0 24 24"
                  fill="currentColor"
                >
                  <path d="M3.478 2.405a.75.75 0 00-.926.94l2.432 7.905H13.5a.75.75 0 010 1.5H4.984l-2.432 7.905a.75.75 0 00.926.94 60.519 60.519 0 0018.445-8.986.75.75 0 000-1.218A60.517 60.517 0 003.478 2.405z" />
                </svg>
              </button>
            </div>
            <p className="mt-2 text-[11px] text-[var(--text-quiet)]">AI replies can make mistakes.</p>
          </form>
        </div>
      </div>

      {drawerOpen && (
        <CustomerHistory
          customer={identifiedCustomer}
          token={customerToken}
          newChat={newChat}
          sessionId={sessionId}
          onContinue={continueChat}
          disabled={!isConnected || orderHelpPending}
          onOrder={(order) => {
            closeHistory();
            sendOrderHelp({ kind: "select_order", order_id: order.id, order_status: order.status });
          }}
          onReturn={(order) => {
            closeHistory();
            setInput(value => [value.trim(), `I would like to return order #${order.id}.`].filter(Boolean).join(" "));
            messageInput.current?.focus();
          }}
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

  const handleIdentify = async (event, testLogin = false) => {
    event.preventDefault();
    if (identifying || (!testLogin && (!customerEmail.trim() || !customerPassword))) return;
    setSignInError("");
    setIdentifying(true);
    try {
      const customer = testLogin
        ? await signInDemo("customer")
        : await signIn("customer", customerEmail, customerPassword);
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
    <main className="auth-shell">
      <ThemeToggle className="auth-theme" />
      <section className="auth-card">
        <Link className="auth-wordmark mb-5 inline-block" href="/">← Project home</Link>
        <h1 ref={signInHeadingRef} tabIndex={-1} className="text-[22px] font-semibold tracking-tight focus:outline-none">Sign in for support</h1>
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
              name="email"
              type="email"
              autoComplete="username"
              required
              value={customerEmail}
              onChange={(event) => setCustomerEmail(event.target.value)}
              className="ui-input min-h-11 w-full text-base sm:text-sm"
            />
          </label>
          <label className="grid gap-1.5 text-sm font-medium">
            Password
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              required
              value={customerPassword}
              onChange={(event) => setCustomerPassword(event.target.value)}
              className="ui-input min-h-11 w-full text-base sm:text-sm"
            />
          </label>
          {signInError && <p role="alert" className="text-sm text-[var(--status-danger-ink)]">{signInError}</p>}
          <button
            type="submit"
            disabled={identifying || !customerEmail.trim() || !customerPassword}
            className="ui-button ui-button-primary min-h-11 w-full px-4 text-sm"
          >
            {identifying ? "Signing in…" : "Sign in"}
          </button>
          <button
            type="button"
            disabled={identifying}
            onClick={(event) => handleIdentify(event, true)}
            className="ui-button ui-button-secondary min-h-11 w-full px-4 text-sm"
          >
            Log in as test customer
          </button>
          <Link href="/reset-password" className="ui-link inline-flex min-h-9 items-center text-sm underline">
            Forgot password?
          </Link>
        </form>
      </section>
    </main>
  );
}

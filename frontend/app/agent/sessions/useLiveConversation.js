import { useCallback, useEffect, useRef, useState } from "react";
import { getAgentToken } from "../../lib/agent-auth";
import { WS_BASE } from "../../lib/api";
import { signOutIfCurrent } from "../../lib/supabase-auth";
import { closeTranscriptSocket, humanReplyFromEvent, mergeHumanReply, mergeTranscript } from "../../lib/transcript.mjs";

const RECONNECT_DELAY_MS = 3000;
const CONFIRMATION_TIMEOUT_MS = 12000;

export function useLiveConversation(sessionId, updateDraft, onEscalation) {
  const [connection, setConnection] = useState("connecting");
  const [mode, setMode] = useState(null);
  const [messages, setMessages] = useState([]);
  const [pending, setPending] = useState(null);
  const [error, setError] = useState("");
  const socketRef = useRef(null);
  const operationRef = useRef(null);

  const finishOperation = useCallback(() => {
    clearTimeout(operationRef.current?.timer);
    operationRef.current = null;
    setPending(null);
  }, []);

  useEffect(() => {
    let disposed = false;
    let reconnectTimer;

    function reconcileDraft(replies) {
      updateDraft(sessionId, (draft) => {
        if (!draft.messageId || !replies.some((reply) => reply.human_agent && reply.message_id === draft.messageId)) {
          return draft;
        }
        return { text: "", messageId: null };
      });
    }

    async function connect() {
      let token;
      try {
        token = await getAgentToken();
      } catch {
        if (!disposed) setConnection("disconnected");
        return;
      }
      if (disposed) return;

      const url = `${WS_BASE}/ws/agent/${encodeURIComponent(sessionId)}?token=${encodeURIComponent(token)}`;
      let socket;
      try {
        socket = new WebSocket(url);
      } catch {
        setConnection("disconnected");
        setError("Could not connect to the conversation.");
        return;
      }

      socketRef.current = socket;
      let earlyReplies = [];

      socket.onmessage = (event) => {
        if (socketRef.current !== socket) return;
        let data;
        try {
          data = JSON.parse(event.data);
        } catch {
          return;
        }

        switch (data?.type) {
          case "session_state": {
            const history = mergeTranscript(data.conversation_history || [], earlyReplies || []);
            earlyReplies = null;
            setMessages(history);
            setMode(data.mode);
            setConnection("live");
            reconcileDraft(history);
            break;
          }
          case "customer_message":
            setMessages((previous) => [
              ...previous,
              { role: "customer", content: data.message, timestamp: data.timestamp },
            ]);
            break;
          case "agent_response":
            setMessages((previous) => [
              ...previous,
              {
                role: "agent",
                content: data.message,
                agent_name: data.agent_name || "AI assistant",
                escalated: data.escalated,
                timestamp: data.timestamp,
              },
            ]);
            break;
          case "human_message": {
            const reply = humanReplyFromEvent(data);
            earlyReplies?.push(reply);
            setMessages((previous) => mergeHumanReply(previous, reply));
            reconcileDraft([reply]);
            if (reply.message_id && operationRef.current?.messageId === reply.message_id) finishOperation();
            break;
          }
          case "escalation_alert":
            onEscalation(sessionId);
            break;
          case "mode_change":
            if (data.mode !== "human" && data.mode !== "ai") break;
            setMode(data.mode);
            if (operationRef.current?.mode === data.mode) finishOperation();
            break;
          case "error": {
            const rejectedId = operationRef.current?.messageId;
            if (rejectedId) {
              updateDraft(sessionId, (draft) => (
                draft.messageId === rejectedId ? { ...draft, messageId: null } : draft
              ));
            }
            finishOperation();
            setError(data.message || "The conversation could not be updated. Try again.");
            break;
          }
        }
      };

      socket.onclose = (event) => {
        if (socketRef.current !== socket) return;
        socketRef.current = null;
        closeTranscriptSocket(socket);
        const interruptedModeChange = Boolean(operationRef.current?.mode);
        finishOperation();

        if (event.code === 1008) {
          signOutIfCurrent("staff", token);
          setConnection("disconnected");
          return;
        }
        setConnection("reconnecting");
        if (interruptedModeChange) {
          setError("The connection dropped during the mode change. Check who is replying before trying again.");
        }
        reconnectTimer = setTimeout(connect, RECONNECT_DELAY_MS);
      };
      socket.onerror = () => socket.close();
    }

    void connect();
    return () => {
      disposed = true;
      clearTimeout(reconnectTimer);
      clearTimeout(operationRef.current?.timer);
      operationRef.current = null;
      const socket = socketRef.current;
      socketRef.current = null;
      closeTranscriptSocket(socket);
    };
  }, [finishOperation, onEscalation, sessionId, updateDraft]);

  function send(payload, operation) {
    const socket = socketRef.current;
    if (connection !== "live" || socket?.readyState !== WebSocket.OPEN || operationRef.current) {
      return false;
    }

    try {
      socket.send(JSON.stringify(payload));
    } catch {
      setError("Could not send the update. Check your connection and try again.");
      return false;
    }

    setError("");
    const timer = setTimeout(() => {
      // Fetch a new server snapshot before allowing another action after a lost acknowledgement.
      socket.close();
    }, CONFIRMATION_TIMEOUT_MS);
    operationRef.current = { ...operation, timer };
    setPending(operation.label);
    return true;
  }

  return { connection, mode, messages, pending, error, send };
}

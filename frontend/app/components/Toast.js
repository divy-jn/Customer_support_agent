"use client";

import { useState, useEffect, useCallback, useRef } from "react";

/**
 * Toast notification component with auto-dismiss.
 * 
 * Usage:
 *   const { toast, ToastContainer } = useToast();
 *   toast("Message saved!", "success");
 * 
 *   // In JSX:
 *   <ToastContainer />
 */

const icons = { success: "✓", error: "×", warning: "!", info: "i" };
const status = { success: "success", error: "danger", warning: "warning", info: "info" };

let _toastId = 0;

export function useToast(autoDismissMs = 4000) {
  const [toasts, setToasts] = useState([]);
  const timers = useRef(new Map());

  useEffect(() => {
    const pending = timers.current;
    return () => {
      for (const id of pending.values()) clearTimeout(id);
      pending.clear();
    };
  }, []);

  const removeToast = useCallback((id) => {
    clearTimeout(timers.current.get(id));
    timers.current.delete(id);
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const toast = useCallback(
    (message, variant = "info") => {
      const id = ++_toastId;
      setToasts((prev) => [...prev, { id, message, variant }]);
      if (autoDismissMs > 0) {
        timers.current.set(id, setTimeout(() => removeToast(id), autoDismissMs));
      }
    },
    [autoDismissMs, removeToast]
  );

  function ToastContainer() {
    return (
      <div className="pointer-events-none fixed top-4 right-4 z-[9999] grid w-[min(380px,calc(100vw-2rem))] gap-2">
        {toasts.map(({ id, variant, message }) => {
          const tone = status[variant] || "info";
          return (
            <div key={id} className="pointer-events-auto flex items-center gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2 shadow-[var(--shadow-float)]">
              <span aria-hidden="true" className={`ui-status ui-status-${tone} grid size-5 shrink-0 place-items-center p-0`}>{icons[variant] || icons.info}</span>
              <span role={variant === "error" ? "alert" : "status"} className="min-w-0 flex-1 break-words text-sm">
                {message}
              </span>
              <button type="button" aria-label="Dismiss notification" onClick={() => removeToast(id)}
                className="ui-button ui-button-ghost size-8 shrink-0 text-lg">
                ×
              </button>
            </div>
          );
        })}
      </div>
    );
  }

  return { toast, ToastContainer };
}

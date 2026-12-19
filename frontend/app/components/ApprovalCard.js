"use client";

import { useState } from "react";

const reasons = {
  mistake: "Ordered by mistake",
  price: "Found a better price",
  delay: "Delivery is taking too long",
  address: "Wrong delivery address",
  change_item: "I want a different item",
  payment: "Payment issue",
  not_needed: "I no longer need it",
  other: "Other",
};

function CancellationDecision({ approval, onAction, disabled }) {
  const [reason, setReason] = useState("");
  const [explanation, setExplanation] = useState("");
  const [review, setReview] = useState(false);
  const orderId = approval.params.order_id;
  const details = reason === "other" ? { reason, explanation: explanation.trim() } : { reason };
  const valid = reason && (reason !== "other" || details.explanation.length > 0);
  const field = "mt-1 block w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-2";
  const primary = "ui-button ui-button-primary min-h-10 px-3 py-2 text-xs";
  const secondary = "ui-button ui-button-secondary min-h-10 px-3 py-2 text-xs";

  return (
    <fieldset disabled={disabled} className="min-w-0 space-y-3 rounded-xl border border-[var(--border-subtle)] p-4 disabled:opacity-60">
      <legend className="px-1 font-semibold">
        {review ? "Confirm cancellation" : "Cancel order"} #{orderId}
      </legend>
      {review ? (
        <div aria-live="polite" className="space-y-2">
          <p>Cancel order #{orderId} for this reason?</p>
          <p className="break-words font-medium">{reasons[reason]}{details.explanation && " — " + details.explanation}</p>
          <p className="text-xs">Once cancelled, this order cannot be restored here.</p>
        </div>
      ) : (
        <>
          <label className="block">
            Why are you cancelling?
            <select required value={reason} onChange={(e) => setReason(e.target.value)} className={field}>
              <option value="" disabled>Choose a reason</option>
              {Object.entries(reasons).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
            </select>
          </label>
          {reason === "other" && (
            <label className="block">
              Tell us why
              <textarea required maxLength={300} rows={3} className={field} value={explanation}
                onChange={(e) => setExplanation(e.target.value)} placeholder="Leave out personal and payment details" />
            </label>
          )}
          {["address", "change_item", "payment"].includes(reason) && (
            <p className="text-xs">You can keep this order and ask support to check your options first.</p>
          )}
          {reason === "delay" && <p className="text-xs">You can keep this order and check tracking first.</p>}
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {review ? (
          <>
            <button type="button" className={primary} disabled={!valid}
              onClick={() => onAction(approval, true, details)}>Confirm cancellation</button>
            <button type="button" className={secondary} onClick={() => setReview(false)}>Back</button>
          </>
        ) : (
          <button type="button" className={primary} disabled={!valid}
            onClick={() => setReview(true)}>Review cancellation</button>
        )}
        <button type="button" className={secondary} onClick={() => onAction(approval, false)}>Keep my order</button>
      </div>
    </fieldset>
  );
}

/**
 * Accessible, structured Customer Approval Card.
 *
 * Enforces:
 * - Clear distinction of all 8 lifecycle states (pending, executing, succeeded, failed, uncertain, expired, cancelled, ambiguous).
 * - Authoritative success only when backend explicitly confirms with authoritative=true.
 * - Stale UI events cannot execute mutations (disabled when not latest).
 * - High-contrast accessible buttons with ARIA attributes and keyboard focus.
 */
export default function ApprovalCard({ approval, onAction, isLatest = true }) {
  if (!approval) return null;

  const {
    action,
    params = {},
    status = "pending",
    error = null,
    operation_key = null,
    authoritative = false,
  } = approval;

  const orderId = params.order_id || params.orderId || "";
  const actionTitle =
    action === "cancel_order"
      ? "Order Cancellation"
      : action === "process_refund"
      ? "Refund Request"
      : action || "High-Risk Action";

  return (
    <div
      role="region"
      aria-label={`Approval request for ${actionTitle}`}
      className="mt-3 border-t border-[var(--border-subtle)] pt-3 text-sm"
      data-testid="approval-card"
      data-approval-status={status}
      data-approval-action={action}
      data-approval-order={orderId}
    >
      {action === "cancel_order" && ["pending", "ambiguous"].includes(status) && (
        <CancellationDecision key={approval.approval_id} approval={approval} onAction={onAction} disabled={!isLatest} />
      )}
      {status === "pending" && action !== "cancel_order" && (
        <div className="space-y-3 rounded-xl border border-[var(--border-subtle)] border-l-2 border-l-[var(--warning)] bg-[var(--bg-elevated)] p-3.5 shadow-[var(--shadow-float)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--text-primary)]">
              Confirmation Required: {actionTitle}
            </span>
            {orderId && (
              <span className="ui-status ui-status-warning font-mono">
                Order #{orderId}
              </span>
            )}
          </div>
          <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
            This action modifies your order record. Check the order number before confirming.
          </p>

          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              disabled={!isLatest}
              onClick={() => onAction && onAction(approval, true)}
              aria-label={`Confirm ${actionTitle} for Order ${orderId}`}
              className="ui-button ui-button-primary min-h-10 px-3 py-2 text-xs"
            >
              Confirm {actionTitle}
            </button>
            <button
              type="button"
              disabled={!isLatest}
              onClick={() => onAction && onAction(approval, false)}
              aria-label={`Cancel ${actionTitle}`}
              className="ui-button ui-button-secondary min-h-10 px-3 py-2 text-xs"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {status === "ambiguous" && action !== "cancel_order" && (
        <div className="space-y-3 rounded-xl border border-[var(--border-subtle)] border-l-2 border-l-[var(--warning)] bg-[var(--bg-elevated)] p-3.5 shadow-[var(--shadow-float)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--text-primary)]">
              Ambiguous Request — Clarification Needed
            </span>
            {orderId && (
              <span className="ui-status ui-status-warning font-mono">
                Order #{orderId}
              </span>
            )}
          </div>
          <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
            Do you want to confirm {actionTitle} for Order #{orderId}?
          </p>
          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              disabled={!isLatest}
              onClick={() => onAction && onAction(approval, true)}
              aria-label={`Explicitly confirm ${actionTitle} for Order ${orderId}`}
              className="ui-button ui-button-primary min-h-10 px-3 py-2 text-xs"
            >
              Yes, Confirm {actionTitle}
            </button>
            <button
              type="button"
              disabled={!isLatest}
              onClick={() => onAction && onAction(approval, false)}
              aria-label={`Cancel ${actionTitle}`}
              className="ui-button ui-button-secondary min-h-10 px-3 py-2 text-xs"
            >
              No, Cancel
            </button>
          </div>
        </div>
      )}

      {status === "executing" && (
        <div className="flex items-center gap-2.5 rounded-xl border border-[var(--status-info-border)] bg-[var(--status-info-bg)] p-3 text-[var(--status-info-ink)]">
          <span aria-hidden="true" className="size-4 shrink-0 animate-spin rounded-full border-2 border-[var(--status-info-border)] border-t-[var(--status-info-ink)]" />
          <span className="text-[11px] font-medium">
            We’re processing your request.
          </span>
        </div>
      )}

      {status === "succeeded" && authoritative && (
        <div className="space-y-1 rounded-xl border border-[var(--status-success-border)] bg-[var(--status-success-bg)] p-3 text-[var(--status-success-ink)]">
          <div className="flex items-center gap-1.5 font-semibold">
            <span aria-hidden="true">✓</span> {actionTitle} confirmed
          </div>
          {orderId && (
            <p className="text-xs">
              We updated order #{orderId}.
            </p>
          )}
          {operation_key && (
            <div className="break-all pt-1 font-mono text-[11px]">
              Receipt ID: {operation_key}
            </div>
          )}
        </div>
      )}

      {status === "failed" && (
        <div className="space-y-1 rounded-xl border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] p-3 text-[var(--status-danger-ink)]">
          <div className="flex items-center gap-1.5 font-semibold">
            <span>✕</span> {actionTitle} Failed
          </div>
          <p className="text-xs">
            {error || "We couldn’t complete your request. Contact support for help."}
          </p>
        </div>
      )}

      {status === "uncertain" && (
        <div className="space-y-1 rounded-xl border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] p-3 text-[var(--status-warning-ink)]">
          <div className="font-semibold">
            Outcome Uncertain — Verification Active
          </div>
          <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
            We’re checking whether your request went through. Please wait before trying again.
          </p>
        </div>
      )}

      {status === "review" && (
        <div role="status" className="rounded-xl bg-[var(--bg-elevated)] p-3">
          Waiting for a support specialist to verify order #{orderId}.
        </div>
      )}

      {status === "expired" && (
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3 text-xs text-[var(--text-secondary)]">
          Approval request expired. Please ask again if still required.
        </div>
      )}

      {status === "cancelled" && (
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3 text-xs text-[var(--text-secondary)]">
          Action cancelled by user.
        </div>
      )}

      {status === "already_claimed" && (
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3 text-xs text-[var(--text-secondary)]">
          Action already claimed or completed.
        </div>
      )}
    </div>
  );
}

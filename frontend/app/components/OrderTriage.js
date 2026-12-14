"use client";

import { useState } from "react";
import ClaimPhotoUpload from "./ClaimPhotoUpload";

const chipClass = "ui-button ui-button-secondary min-h-10 px-3 py-2 text-left text-sm";
const nextStepLabels = {
  evidence_required: "Evidence required",
  specialist_review: "Specialist review",
  return_review: "Return review",
  warranty_review: "Warranty review",
};

function Chip({ children, onClick, disabled }) {
  return (
    <button type="button" className={chipClass} onClick={onClick} disabled={disabled}>
      {children}
    </button>
  );
}

function AffectedLines({ lines, send, disabled }) {
  const [quantities, setQuantities] = useState({});
  const selected = lines.filter((line) => quantities[line.id] !== undefined);
  const valid = selected.length > 0 && selected.every((line) => {
    const quantity = quantities[line.id];
    return Number.isInteger(quantity) && quantity >= 1 && quantity <= line.quantity;
  });
  return (
    <fieldset disabled={disabled} className="space-y-3">
      <legend className="mb-2 font-semibold">Select affected items and quantities</legend>
      {lines.map((line) => (
        <div key={line.id} className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={quantities[line.id] !== undefined}
              onChange={(event) => {
                const checked = event.target.checked;
                setQuantities((previous) => ({ ...previous, [line.id]: checked ? 1 : undefined }));
              }}
            />
            {line.name} (line {line.line_number}, {line.quantity} purchased)
          </label>
          {quantities[line.id] !== undefined && (
            <label className="flex items-center gap-2">
              Quantity
              <input
                type="number"
                aria-label={`Quantity for ${line.name}, line ${line.line_number}`}
                className="ui-input w-24!"
                min="1"
                max={line.quantity}
                step="1"
                value={quantities[line.id] || ""}
                onChange={(event) => {
                  const quantity = Number(event.target.value);
                  setQuantities((previous) => ({ ...previous, [line.id]: quantity }));
                }}
              />
            </label>
          )}
        </div>
      ))}
      {lines.length === 0 && <p>No purchased items are recorded for this order.</p>}
      <Chip disabled={!valid} onClick={() => send({
        kind: "select_lines",
        lines: selected.map((line) => ({ line_id: line.id, quantity: quantities[line.id] })),
      })}>Continue</Chip>
    </fieldset>
  );
}

function MissingContents({ state, send, disabled }) {
  const [choices, setChoices] = useState({});
  const complete = state.selected_lines.every((line) => choices[line.line_id] !== undefined);
  const single = state.selected_lines.length === 1;

  return (
    <div className="space-y-3">
      <h4 className="font-semibold">What is missing?</h4>
      {state.selected_lines.map((selected) => {
        const line = state.lines.find((item) => item.id === selected.line_id);
        const options = [
          { value: null, label: "Missing purchased item" },
          ...Array.from(new Set(line?.accessories || [])).map((name) => ({ value: name, label: name })),
        ];
        return (
          <fieldset key={selected.line_id} disabled={disabled}>
            <legend className="mb-2 text-sm">{selected.name} (quantity {selected.quantity})</legend>
            <div className="flex flex-wrap gap-2">
              {options.map(({ value, label }) => single ? (
                <Chip key={JSON.stringify(value)} onClick={() => send({
                  kind: "select_accessories", lines: [{ line_id: selected.line_id, accessory: value }],
                })}>{label}</Chip>
              ) : (
                <label key={JSON.stringify(value)} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name={`missing-${selected.line_id}`}
                    checked={choices[selected.line_id] === value}
                    onChange={() => setChoices((previous) => ({ ...previous, [selected.line_id]: value }))}
                  />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>
        );
      })}
      {!single && (
        <Chip disabled={disabled || !complete} onClick={() => send({
          kind: "select_accessories",
          lines: state.selected_lines.map((line) => ({ line_id: line.line_id, accessory: choices[line.line_id] })),
        })}>Review summary</Chip>
      )}
    </div>
  );
}

function DeliveryDispute({ state, send, disabled }) {
  const { delivery_resolution: resolution, order } = state;
  const received = resolution === "customer_received";
  const investigating = resolution === "investigation";
  const delivered = order.status === "delivered";
  const choose = (outcome) => send({ kind: "resolve_delivery_dispute", claim_id: state.claim_id, outcome });

  return (
    <div className="space-y-2 text-sm">
      <p role="status">
        {received ? "Thanks for confirming that your parcel arrived. This delivery claim is closed."
          : investigating ? "Delivery investigation requested. Support will check the recorded delivery."
          : delivered ? "Support can investigate the recorded delivery. You don’t need to send photos."
          : order.status === "shipped" ? "Your parcel is still in transit. Check tracking in Order help for delivery updates."
          : "Open Order help to check the current delivery status."}
      </p>
      {!received && delivered && (
        <div className="flex flex-wrap gap-2">
          {!investigating && (
            <Chip disabled={disabled} onClick={() => choose("investigation")}>Request delivery investigation</Chip>
          )}
          <Chip disabled={disabled} onClick={() => choose("customer_received")}>I received it</Chip>
        </div>
      )}
    </div>
  );
}

export default function OrderTriage({ reply, customerToken, send, disabled, closeOrders, photoDraft, clearDraft }) {
  const { state, orders, message, status, assessment } = reply || {};
  const activeAssessment = assessment?.claim_id === state?.claim_id ? assessment : null;
  const photoEligible = activeAssessment?.next_step === "evidence_required";
  const missingProducts = photoEligible && state.issue === "missing_contents"
    ? [...new Set(state.selected_lines.map((line) => line.name))].join(", ")
    : "";
  if (!state && !orders && !message) return null;

  return (
    <section aria-label="Order help" className="ui-panel space-y-4 p-4 text-sm leading-[1.55] sm:p-5">
      {message && <p role={status === "ok" ? "status" : "alert"} className={`rounded-lg border p-3 text-sm ${status === "ok" ? "border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-[var(--text-secondary)]" : "border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] text-[var(--status-danger-ink)]"}`}>{message}</p>}
      {orders ? (
        <>
          <h4 className="font-semibold">Choose an order</h4>
          {orders.length === 0 && <p className="text-sm">No orders were found in your history.</p>}
          <div className="flex flex-wrap gap-2">
            {orders.map((order) => (
              <Chip key={order.id} disabled={disabled} onClick={() => send({
                kind: "select_order", order_id: order.id, order_status: order.status,
              })}>
                <span className="grid gap-0.5">
                  <span className="font-medium">Order #{order.id} · {order.status}</span>
                  {order.items.length > 0 && <span className="text-xs text-[var(--text-quiet)]">{order.items.join(", ")}</span>}
                </span>
              </Chip>
            ))}
            {state && (
              <button type="button" className="ui-link px-2 text-sm" onClick={closeOrders}>
                Back to current claim
              </button>
            )}
          </div>
        </>
      ) : state && (
        <>
          <p className="text-sm">Order #{state.order.id} · {state.order.status}</p>
          {state.step === "issue" && (
            <>
              <h4 className="font-semibold">What do you need help with?</h4>
              <div className="flex flex-wrap gap-2">
                {state.issues.map((issue) => (
                  <Chip key={issue.id} disabled={disabled} onClick={() => send({
                    kind: "select_issue", issue: issue.id,
                  })}>{issue.label}</Chip>
                ))}
              </div>
            </>
          )}
          {state.step === "lines" && (
            <AffectedLines key={state.revision} lines={state.lines} send={send} disabled={disabled} />
          )}
          {state.step === "accessories" && (
            <MissingContents key={state.revision} state={state} send={send} disabled={disabled} />
          )}
          {state.step === "review" && state.issue === "delivery_dispute" && (
            <DeliveryDispute state={state} send={send} disabled={disabled} />
          )}
          {state.step === "review" && state.issue === "delivery_delay" && (
            <p role="status" className="text-sm">
              {state.order.status === "shipped"
                ? "Your parcel is still in transit. Check tracking in Order help, or contact support about the delay."
                : "The delivery status changed. Open Order help for current options."}
            </p>
          )}
          {state.step === "review" && !["delivery_delay", "delivery_dispute"].includes(state.issue) && (
            <>
              <h4 className="font-semibold">Claim summary</h4>
              <p className="text-sm">{state.issue_label}</p>
              {state.selected_lines.length > 0 && (
                <ul className="list-disc space-y-1 pl-5 text-sm">
                  {state.selected_lines.map((line) => (
                    <li key={line.line_id}>
                      {line.name} · Quantity {line.quantity}
                      {line.accessory === null ? " · Missing purchased item" :
                        line.accessory && ` · Missing ${line.accessory}`}
                    </li>
                  ))}
                </ul>
              )}
              <Chip disabled={disabled} onClick={() => send({
                kind: "assess_claim", claim_id: state.claim_id,
              })}>Check next step</Chip>
              {activeAssessment && (
                <div role="status" className="space-y-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3 text-sm">
                  <h5 className="font-semibold">{nextStepLabels[activeAssessment.next_step]}</h5>
                  {missingProducts ? (
                    <p>
                      Please take a photo of the {missingProducts} packaging and the contents you still have.
                      If the packing slip is unavailable, you can use your order number as proof of purchase.
                    </p>
                  ) : <p>{activeAssessment.message}</p>}
                </div>
              )}
              {customerToken && (
                <ClaimPhotoUpload key={state.claim_id} claimId={state.claim_id}
                  token={customerToken} eligible={photoEligible} orderId={state.order.id}
                  draft={photoDraft} clearDraft={clearDraft} />
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

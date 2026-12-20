"use client";

import { useEffect, useRef, useState } from "react";
import { API_BASE } from "../lib/api";
import { getPortalToken } from "../lib/supabase-auth";

const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const date = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short" });
const secondary = "ui-button ui-button-secondary min-h-10 px-3 py-2 text-sm";
const labels = {
  choice_recorded: "Choice recorded",
  credit_issued: "Store credit issued",
  refund_queued: "Sent for specialist review",
  refund_settled: "Demo refund settled",
};

function terms(option) {
  if (option.type === "optional_store_credit") {
    return `Store credit · Valid for ${option.valid_calendar_months} months from issue`;
  }
  const [min, max] = option.estimated_business_days;
  return `Original payment · ${option.payment_method} · ${min}–${max} business days after approval`;
}

async function read(url, token, signal, init) {
  const response = await fetch(url, {
    cache: "no-store", ...init,
    signal: AbortSignal.any([signal, AbortSignal.timeout(12000)]),
    headers: { Authorization: `Bearer ${token}`, ...init?.headers },
  });
  const body = await response.json();
  if (!response.ok && response.status !== 409) throw new Error("Unavailable");
  return body;
}

export function Receipt({ url, token, choice }) {
  const [events, setEvents] = useState([]);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    let attempts = 0;
    const current = () => !controller.signal.aborted && getPortalToken("customer") === token;
    async function poll() {
      if (!current()) return;
      try {
        const rows = await read(url + "/resolution-history", token, controller.signal);
        if (!current()) return;
        if (!Array.isArray(rows) || !rows.length) throw new Error("Missing receipt");
        setEvents(rows);
        setError(false);
        if (!["credit_issued", "refund_settled"].includes(rows.at(-1).status) && ++attempts < 6) {
          timer = setTimeout(poll, 5000);
        }
      } catch {
        if (current()) setError(true);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [url, token, revision]);

  const complete = ["credit_issued", "refund_settled"].includes(events.at(-1)?.status);
  return (
    <>
      <h5 className="font-semibold">Transaction history</h5>
      <p>{terms(choice.option)}</p>
      <ol className="divide-y divide-[var(--border-subtle)]" aria-live="polite">
        {events.map((event) => (
          <li key={event.status} className="py-2">
            <div className="flex flex-wrap justify-between gap-1 font-medium">
              <span>{labels[event.status]}</span><span>{money.format(event.amount_inr)}</span>
            </div>
            <time className="text-xs text-[var(--text-secondary)]" dateTime={event.at}>{date.format(new Date(event.at))}</time>
            {event.expires_at && <p>Expires {date.format(new Date(event.expires_at))}</p>}
          </li>
        ))}
      </ol>
      {!events.length && <p>{choice.message}</p>}
      {error && <p role="alert">Your choice is saved. We couldn’t refresh its status.</p>}
      {!complete && <button type="button" className={secondary} onClick={() => setRevision((n) => n + 1)}>Refresh status</button>}
    </>
  );
}

export default function ClaimResolution({ claimId, token }) {
  const url = `${API_BASE}/api/v1/claims/${encodeURIComponent(claimId)}`;
  const [result, setResult] = useState(null);
  const [selection, setSelection] = useState(null);
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [sending, setSending] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const pending = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && getPortalToken("customer") === token;
    if (current()) read(url + "/resolution-offer", token, controller.signal).then((body) => {
      if (current() && body.claim_id === claimId) setResult(body);
    }).catch(() => {
      if (current()) setResult({ status: "unavailable", message: "We couldn’t load your options." });
    });
    return () => { controller.abort(); pending.current?.abort(); };
  }, [url, token, claimId, revision]);

  function refresh() {
    setResult(null);
    setNotice("");
    setSelection(null);
    setRevision((n) => n + 1);
  }

  async function confirm() {
    if (!selection || pending.current || getPortalToken("customer") !== token) return;
    const controller = new AbortController();
    pending.current = controller;
    setSending(true);
    setNotice("");
    const current = () => !controller.signal.aborted && getPortalToken("customer") === token;
    try {
      const body = await read(url + "/resolution-offer/confirm", token, controller.signal, {
        method: "POST",
        headers: { "Idempotency-Key": selection.key, "Content-Type": "application/json" },
        body: JSON.stringify({ confirmation_reference: selection.option.confirmation_reference }),
      });
      if (!current()) return;
      const next = body.offer ?? body.acceptance ?? body;
      if (next.claim_id !== claimId || !next.status) throw new Error("Unknown result");
      if (body.status === "offer_changed") setNotice("The offer changed. Review the new terms and choose again.");
      if (body.status === "offer_already_accepted") setNotice("A choice was already saved for this claim.");
      setSelection(null);
      setUncertain(false);
      setResult(next);
    } catch {
      if (current()) {
        setUncertain(true);
        setNotice("We couldn’t confirm the result. Retry this choice to check it safely.");
      }
    } finally {
      pending.current = null;
      if (current()) setSending(false);
    }
  }

  if (!result) return <p role="status">Checking your resolution options…</p>;
  return (
    <section aria-label="Claim resolution" className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-4 text-sm">
      <p className="text-xs text-[var(--text-secondary)]">Demo transactions only. No real money moves.</p>
      {notice && <p role="alert" className="font-medium">{notice}</p>}
      {result.items && (
        <div>
          <ul>{result.items.map((item) => (
            <li key={item.line_id} className="flex flex-wrap justify-between gap-x-2 py-1">
              <span>{item.name}</span><span>{item.quantity} × {money.format(item.unit_price_inr)}</span>
            </li>
          ))}</ul>
          <div className="mt-2 flex flex-wrap justify-between gap-2 border-t border-[var(--border-subtle)] pt-2 font-semibold">
            <span>Eligible amount</span><span>{money.format(result.amount_inr)}</span>
          </div>
        </div>
      )}
      {result.status === "offer_available" ? (
        <fieldset disabled={sending} className="min-w-0 space-y-2">
          <legend className="font-semibold">{selection ? "Review your choice" : "Choose a resolution"}</legend>
          {selection ? (
            <>
              <p>{terms(selection.option)}</p>
              <p>You can choose only once for this claim.</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="ui-button ui-button-primary min-h-10 px-3 text-sm" onClick={confirm}>
                  {sending ? "Saving…" : uncertain ? "Retry this choice" : "Confirm choice"}
                </button>
                {!uncertain && <button type="button" className={secondary} onClick={() => { setSelection(null); setNotice(""); }}>Back</button>}
              </div>
            </>
          ) : result.options.map((option) => (
            <button type="button" key={option.type} className={secondary + " w-full justify-start text-left whitespace-normal"}
              onClick={() => { setNotice(""); setSelection({ option, key: crypto.randomUUID() }); }}>
              {terms(option)}
            </button>
          ))}
        </fieldset>
      ) : result.status === "choice_recorded" ? (
        <Receipt url={url} token={token} choice={result} />
      ) : (
        <>
          <p>{result.message}</p>
          <button type="button" className={secondary} onClick={refresh}>Check again</button>
        </>
      )}
    </section>
  );
}

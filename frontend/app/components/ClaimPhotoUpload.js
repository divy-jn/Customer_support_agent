"use client";

import { useEffect, useId, useRef, useState } from "react";
import ClaimResolution from "./ClaimResolution";
import { API_BASE } from "../lib/api";
import { getPortalToken, subscribeToAuth } from "../lib/supabase-auth";

const MiB = 1024 ** 2;
const PROGRESS_POLL_MS = 2000;
const PROGRESS_MAX_BACKOFF_MS = 30000;
const progressLabels = {
  received: "Photos received",
  reviewing: "Reviewing your photos",
  review_complete: "Photo review complete",
};
export const photoAccept = "image/jpeg,image/png,.jpg,.jpeg,.png";
const acceptedTypes = ["image/jpeg", "image/png"];
const buttonClass = "ui-button ui-button-secondary px-3 py-2 text-sm";
const pickerClass = `${buttonClass} cursor-pointer peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-[var(--text-primary)] peer-disabled:opacity-50`;

export function selectionError(files) {
  if (files.length > 4) return "Choose up to 4 photos.";
  if (files.some((file) => !file.size)) return "Remove any empty files.";
  if (files.some((file) => !acceptedTypes.includes(file.type) && (file.type || !/\.(jpe?g|png)$/i.test(file.name)))) {
    return "Choose JPEG or PNG photos.";
  }
  if (files.some((file) => file.size > 5 * MiB)) return "Each photo must be 5 MiB or smaller.";
  if (files.reduce((sum, file) => sum + file.size, 0) > 12 * MiB) return "The photos must total 12 MiB or less.";
  return "";
}

function isReceipt(body) {
  return body?.status === "photos_received" && typeof body.receipt_id === "string" && Boolean(body.receipt_id);
}

function readCustomerPhoto(url, token, signal, requestKey) {
  const headers = { Authorization: `Bearer ${token}` };
  if (requestKey) headers["Idempotency-Key"] = requestKey;
  return fetch(url, {
    headers,
    cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
  });
}

async function readReceipt(url, token, signal, requestKey) {
  const response = await readCustomerPhoto(url, token, signal, requestKey);
  if (!response.ok) return null;
  const body = await response.json();
  return isReceipt(body) ? body : null;
}

function useReceiptProgress(claimId, receiptId, token) {
  const [confirmed, setConfirmed] = useState(null);

  useEffect(() => {
    if (!receiptId || !token) return;
    const url = `${API_BASE}/api/v1/claims/${encodeURIComponent(claimId)}/photo-receipts/${encodeURIComponent(receiptId)}/processing-status`;
    const controller = new AbortController();
    let timer;
    let lastLabel = progressLabels.received;
    let retryDelay = PROGRESS_POLL_MS;
    const current = () => !controller.signal.aborted && getPortalToken("customer") === token;
    const unsubscribe = subscribeToAuth(() => {
      if (!current()) stop();
    });

    function stop() {
      unsubscribe();
      controller.abort();
      clearTimeout(timer);
    }

    async function poll() {
      if (!current()) return stop();
      let delay = PROGRESS_POLL_MS;
      try {
        const response = await readCustomerPhoto(url, token, controller.signal);
        if (!current()) return stop();
        if (response.status >= 400 && response.status < 500 && response.status !== 408 && response.status !== 429) {
          return stop();
        }
        if (!response.ok) throw new Error("Photo progress is temporarily unavailable.");
        const body = await response.json();
        if (!current()) return stop();
        if (body?.receipt_id !== receiptId || !Object.hasOwn(progressLabels, body.processing_status)) {
          throw new Error("Invalid photo progress response.");
        }
        const label = body.specialist_review_requested === true
          ? "Specialist review requested" : progressLabels[body.processing_status];
        if (label !== lastLabel) {
          lastLabel = label;
          setConfirmed({ claimId, receiptId, token, label });
        }
        if (body.processing_status === "review_complete") return stop();
        retryDelay = PROGRESS_POLL_MS;
      } catch {
        if (!current()) return stop();
        delay = retryDelay;
        retryDelay = Math.min(retryDelay * 2, PROGRESS_MAX_BACKOFF_MS);
      }
      timer = setTimeout(poll, delay);
    }

    void poll();
    return stop;
  }, [claimId, receiptId, token]);

  return confirmed && confirmed.claimId === claimId && confirmed.receiptId === receiptId && confirmed.token === token
    ? confirmed.label : progressLabels.received;
}

export default function ClaimPhotoUpload({ claimId, token, eligible, draft, orderId, clearDraft }) {
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState({ files: [], key: null });
  const [receipt, setReceipt] = useState(null);
  const [checking, setChecking] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [uncertain, setUncertain] = useState(false);
  const lifecycle = useRef(null);
  const inFlight = useRef(false);
  const panelId = useId();
  const inputId = useId();
  const limitsId = useId();
  const errorId = useId();
  const url = `${API_BASE}/api/v1/claims/${encodeURIComponent(claimId)}/photos`;
  const { files, key } = selection;
  const invalid = selectionError(files);
  const progressLabel = useReceiptProgress(claimId, receipt?.receipt_id, token);

  useEffect(() => {
    const controller = new AbortController();
    lifecycle.current = controller;
    const current = () => !controller.signal.aborted && getPortalToken("customer") === token;
    readReceipt(url, token, controller.signal).then((restored) => {
      if (restored && current()) setReceipt(restored);
    }).catch(() => {}).finally(() => {
      if (current()) setChecking(false);
    });
    return () => controller.abort();
  }, [url, token]);

  function changeSelection(nextFiles) {
    if (inFlight.current) return;
    setSelection({ files: nextFiles, key: nextFiles.length ? crypto.randomUUID() : null });
    setError("");
    setUncertain(false);
  }

  async function submit(event) {
    event.preventDefault();
    const signal = lifecycle.current?.signal;
    if (!eligible || checking || receipt || inFlight.current || !key || invalid ||
        !signal || signal.aborted || getPortalToken("customer") !== token) return;
    inFlight.current = true;
    setUploading(true);
    setError("");
    setUncertain(false);
    const current = () => !signal.aborted && getPortalToken("customer") === token;
    const findReceipt = () => readReceipt(url, token, signal, key).catch(() => null);

    try {
      if (uncertain) {
        const restored = await findReceipt();
        if (!current()) return;
        if (restored) {
          setReceipt(restored);
          return;
        }
      }
      const form = new FormData();
      files.forEach((file) => form.append("photos", file));
      const response = await fetch(url, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": key },
        body: form,
        signal: AbortSignal.any([signal, AbortSignal.timeout(120000)]),
      });
      const body = await response.json().catch(() => null);
      if (!current()) return;
      if (response.ok && isReceipt(body)) {
        setReceipt(body);
        return;
      }
      if (response.status >= 400 && response.status < 500 && response.status !== 408) {
        const message = typeof body?.detail === "string" ? body.detail : body?.detail?.message;
        setError(message || "Could not submit these photos. Check your selection and try again.");
        return;
      }
      throw new Error("The upload response did not confirm receipt.");
    } catch {
      if (!current()) return;
      const restored = await findReceipt();
      if (!current()) return;
      if (restored) {
        setReceipt(restored);
      } else {
        setUncertain(true);
        setError("We couldn’t confirm the upload. Retry the same photos to check for a receipt or finish sending them.");
      }
    } finally {
      inFlight.current = false;
      if (current()) setUploading(false);
    }
  }

  if (!eligible && !receipt) return null;

  return (
    <div className="space-y-3">
      {!receipt && (
        <>
          {draft?.length > 0 && !uncertain ? (
            <button type="button" className="ui-button ui-button-primary px-3 py-2 text-sm"
              disabled={checking || uploading}
              onClick={() => {
                changeSelection([...files, ...draft]);
                setOpen(true);
                clearDraft();
              }}>
              Use selected photos for order #{orderId}
            </button>
          ) : (
            <button type="button" className={buttonClass} aria-expanded={open} aria-controls={panelId}
              disabled={uploading} onClick={() => setOpen(!open)}>
              Upload photos
            </button>
          )}
          <form id={panelId} hidden={!open} onSubmit={submit} className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-subtle)] p-3 text-sm">
            <p id={limitsId} className="text-[var(--text-secondary)]">Choose 1–4 still JPEG or PNG photos, up to 5 MiB each and 12 MiB total.</p>
            <input id={inputId} type="file" name="photos" multiple
              accept={photoAccept}
              className="peer sr-only"
              aria-describedby={invalid || error ? `${limitsId} ${errorId}` : limitsId}
              aria-invalid={invalid ? true : undefined}
              disabled={uploading}
              onChange={(event) => {
                const picked = Array.from(event.currentTarget.files || []);
                if (picked.length) changeSelection(picked);
                event.currentTarget.value = "";
              }}
            />
            <label htmlFor={inputId} className={pickerClass}>
              Choose photos
            </label>
            {files.length > 0 && (
              <ul aria-label="Selected photos" className="space-y-1">
                {files.map((file, index) => (
                  <li key={`${key}-${index}`} className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] py-1 last:border-b-0">
                    <span className="min-w-0 break-all">{file.name}</span>
                    <button type="button" className="ui-button ui-button-ghost shrink-0 px-2 py-2 text-sm"
                      aria-label={`Remove ${file.name}`} disabled={uploading}
                      onClick={() => changeSelection(files.filter((_, position) => position !== index))}>
                      Remove
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {(invalid || error) && <p id={errorId} role="alert" className="text-[var(--status-danger-ink)]">{invalid || error}</p>}
            {files.length > 0 && <p>These photos will be submitted for order #{orderId}.</p>}
            <button type="submit" className="ui-button ui-button-primary px-3 py-2 text-sm" disabled={!key || Boolean(invalid) || uploading || checking}>
              {uncertain ? "Retry photos" : "Submit photos"}
            </button>
          </form>
        </>
      )}
      {receipt && draft?.length > 0 && (
        <p>Photos were already received for this claim. Your new selection is still on this device.</p>
      )}
      <p role="status" className="empty:hidden text-sm font-medium text-[var(--text-secondary)]">
        {receipt ? progressLabel : uploading ? "Uploading…" : ""}
      </p>
      {receipt && progressLabel === progressLabels.review_complete && (
        <ClaimResolution key={receipt.receipt_id} claimId={claimId} token={token} />
      )}
    </div>
  );
}

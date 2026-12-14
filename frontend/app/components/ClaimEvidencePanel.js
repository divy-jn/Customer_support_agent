"use client";

import Image from "next/image";
import { useEffect, useId, useState } from "react";
import { API_BASE } from "../lib/api";
import { authenticityScore } from "../lib/photo-score.mjs";
import { agentFetch } from "../lib/agent-auth";

const statuses = {
  VERIFIED: ["Verified", "ui-status-success"],
  NEEDS_REVIEW: ["Needs review", "ui-status-warning"],
  FLAGGED: ["Flagged", "ui-status-danger"],
};

const visionLabels = {
  product_model: "Product and model",
  reported_issue: "Reported issue",
  invoice_label: "Invoice and label",
};

const detectorLabels = { ai_generation: "AI generation", digital_editing: "Digital editing" };

const duplicateScopes = {
  different_order: "Across orders",
  different_claim_same_order: "Across claims for this order",
  same_claim: "Within this claim",
};

const checkLabels = {
  complete: "Complete",
  missing: "Awaiting check",
  processing: "In progress",
  retryable: "Awaiting retry",
};

function PhotoScore({ kind, finding }) {
  const whole = kind === "ai_generation";
  const score = authenticityScore(whole ? finding.generation_score : finding.native_patch_score);
  if (score === null) return null;
  return (
    <div className="mt-2 space-y-1">
      <p className="flex items-center justify-between gap-3 text-[var(--text-primary)]">
        {whole ? "DINOv3 photo authenticity" : "Sampled area authenticity"}
        <strong className="whitespace-nowrap tabular-nums">{score}/10</strong>
      </p>
      <p>1 = strong AI signals · 10 = few AI signals</p>
      <p>{whole
        ? "A high score cannot confirm the photo is genuine."
        : "Sampled areas may miss edits. This score cannot verify morphing."}</p>
    </div>
  );
}

function photoReference(positions) {
  if (!positions.length) return "";
  return `${positions.length === 1 ? "Photo" : "Photos"} ${positions.join(", ")}`;
}

function useEvidenceRequest(path, read = "json", revision = 0) {
  const [result, setResult] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl;

    async function load() {
      try {
        const response = await agentFetch(`${API_BASE}/api/v1${path}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`Evidence request failed (${response.status})`);
        const value = read === "thumbnail" ? await response.blob() : await response.json();
        if (controller.signal.aborted) return;
        if (read === "thumbnail") objectUrl = URL.createObjectURL(value);
        setResult({ path, revision, value: objectUrl ?? value });
      } catch {
        if (!controller.signal.aborted) setResult({ path, revision, error: true });
      }
    }

    void load();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path, read, revision]);
  return result?.path === path && result.revision === revision ? result : null;
}

function Thumbnail({ path, position }) {
  const result = useEvidenceRequest(path, "thumbnail");
  if (!result) return <p role="status" className="text-[var(--text-quiet)]">Loading thumbnail…</p>;
  if (result.error) return <p role="alert" className="text-[var(--status-warning-ink)]">Could not load the thumbnail. Close and reopen this photo to retry.</p>;
  return (
    <Image
      src={result.value}
      alt={`Photo ${position} thumbnail`}
      unoptimized
      width={480}
      height={480}
      className="h-auto max-h-80 w-full max-w-xs rounded-lg object-contain object-left"
    />
  );
}

function PhotoDetails({ photo, position, receiptPath, report }) {
  const [open, setOpen] = useState(false);
  const matches = report?.duplicate_matches.filter((match) => match.position === position) ?? [];
  return (
    <details
      className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)]"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="min-h-10 cursor-pointer px-3 py-2.5 text-sm font-medium">Photo {position}</summary>
      {open && (
        <div className="space-y-3 px-3 pb-3 pt-1 text-sm text-[var(--text-secondary)]">
          <Thumbnail path={`${receiptPath}/photos/${position}/thumbnail`} position={position} />
          {photo && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
              <dt>Fingerprint</dt><dd>{checkLabels[photo.fingerprint_status]}</dd>
              <dt>Authenticity</dt><dd>{checkLabels[photo.authenticity_status]}</dd>
              {photo.delivery_relation === "before_delivery" && (
                <><dt>Capture time</dt><dd>Metadata places capture before delivery.</dd></>
              )}
            </dl>
          )}
          {Object.entries(photo?.authenticity_findings ?? {}).map(([kind, finding]) => (
            <div key={kind}>
              <p className="font-medium">
                {detectorLabels[kind]}{finding.detector === "dinov3_metadata" ? " metadata" : ""}
                {" \u00b7 "}{finding.confidence} confidence
              </p>
              <PhotoScore kind={kind} finding={finding} />
              <p>{finding.signal}</p>
              <p>{finding.limitations}</p>
            </div>
          ))}
          {matches.map((match) => (
            <p key={`${match.kind}-${match.scope}`}>
              {match.kind === "exact_reuse" ? "Exact reuse" : "Visual similarity"} · {duplicateScopes[match.scope]}
              {" · "}{match.match_count} {match.match_count === 1 ? "match" : "matches"}
              {" · "}Closest hash distance {match.minimum_hamming_distance}
            </p>
          ))}
        </div>
      )}
    </details>
  );
}

function Findings({ report }) {
  const [label, tone] = statuses[report.verification_status] ?? ["Status unavailable", "ui-status-info"];
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <span className={`ui-status ${tone}`}>{label}</span>
        <p className="text-sm tabular-nums text-[var(--text-secondary)]">Review priority <strong className="text-[var(--text-primary)]">{report.risk_score}</strong> / 100</p>
      </div>
      <p className="text-sm leading-relaxed wrap-break-word">{report.authenticity_summary}</p>
      {!report.checks_complete && <p role="status" className="ui-status ui-status-warning">Some checks are pending.</p>}
      {report.vision_findings && (
        <details className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)]">
          <summary className="min-h-10 cursor-pointer px-3 py-2.5 text-sm font-medium">Vision findings</summary>
          <dl className="space-y-2 px-3 pb-3 text-sm text-[var(--text-secondary)]">
            {Object.entries(visionLabels).map(([kind, label]) => {
              const finding = report.vision_findings[kind];
              return (
                <div key={kind}>
                  <dt className="font-medium">{label} · {finding.status}</dt>
                  <dd className="break-words">{finding.observation}</dd>
                  {finding.photo_positions.length > 0 && <dd>{photoReference(finding.photo_positions)}</dd>}
                </div>
              );
            })}
          </dl>
        </details>
      )}
      {report.flags.length > 0 && (
        <details className="rounded-md border border-[var(--border)] bg-[var(--bg-secondary)]">
          <summary className="min-h-10 cursor-pointer px-3 py-2.5 text-sm font-medium">Review reasons</summary>
          <ul className="space-y-2 px-3 pb-3 text-sm text-[var(--text-secondary)]">
            {report.flags.map((flag) => (
              <li key={flag.code} className="break-words">
                {flag.reason}{flag.photo_positions.length > 0 && ` · ${photoReference(flag.photo_positions)}`}
                {flag.points > 0 && ` · +${flag.points}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function ReceiptEvidence({ ticketPath, receipt }) {
  const receiptPath = `${ticketPath}/${receipt.receipt_id}`;
  const result = useEvidenceRequest(`${receiptPath}/report`);
  const report = result?.value;
  return (
    <div className="space-y-3">
      {!result && <p role="status" className="text-sm text-[var(--text-quiet)]">Loading evidence report…</p>}
      {result?.error && <p role="alert" className="text-sm text-[var(--status-warning-ink)]">Could not load the evidence report. Refresh evidence to retry.</p>}
      {report && <Findings report={report} />}
      <div className="space-y-2">
        {Array.from({ length: receipt.photo_count }, (_, index) => {
          const position = index + 1;
          return (
            <PhotoDetails
              key={position}
              position={position}
              photo={report?.photos.find((item) => item.position === position)}
              receiptPath={receiptPath}
              report={report}
            />
          );
        })}
      </div>
    </div>
  );
}

function ReceiptList({ ticketId, selected, onSelect }) {
  const selectId = useId();
  const ticketPath = `/tickets/${ticketId}/photo-receipts`;
  const result = useEvidenceRequest(ticketPath);
  if (!result) return <p role="status" className="text-sm text-[var(--text-quiet)]">Loading photo submissions…</p>;
  if (result.error) return <p role="alert" className="text-sm text-[var(--status-warning-ink)]">Could not load photo submissions. Refresh evidence to retry.</p>;
  const receipts = result.value;
  if (!receipts.length) return <p className="text-sm text-[var(--text-secondary)]">No photos have been submitted for this ticket.</p>;
  const receipt = receipts.find((item) => item.receipt_id === selected) ?? receipts[0];
  return (
    <>
      <div className="grid gap-1 text-sm">
        <label htmlFor={selectId} className="font-medium">Photo submission</label>
        <select
          id={selectId}
          className="ui-input w-full"
          value={receipt.receipt_id}
          onChange={(event) => onSelect(event.target.value)}
        >
          {receipts.map((item, index) => (
            <option key={item.receipt_id} value={item.receipt_id}>
              {index === 0 ? "Latest · " : ""}{`Submission ${item.attempt} · ${new Date(item.received_at).toLocaleString()}`}
            </option>
          ))}
        </select>
      </div>
      <ReceiptEvidence key={receipt.receipt_id} ticketPath={ticketPath} receipt={receipt} />
    </>
  );
}

function EvidencePanel({ ticketId, revision, onRefresh, children }) {
  const [selection, setSelection] = useState(null);
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="ui-panel min-w-0 space-y-3 p-3 sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 id={headingId} className="text-base font-semibold">Claim evidence</h4>
        <button
          type="button"
          onClick={onRefresh}
          className="ui-button ui-button-secondary min-h-9 px-3 text-sm"
        >
          Refresh evidence
        </button>
      </div>
      {children}
      {ticketId && (
        <ReceiptList
          key={`${ticketId}:${revision}`}
          ticketId={ticketId}
          selected={selection?.ticketId === ticketId ? selection.receiptId : null}
          onSelect={(receiptId) => setSelection({ ticketId, receiptId })}
        />
      )}
    </section>
  );
}

export default function ClaimEvidencePanel({ ticketId }) {
  const [revision, refresh] = useState(0);
  return <EvidencePanel ticketId={ticketId} revision={revision} onRefresh={() => refresh((value) => value + 1)} />;
}

export function SessionClaimEvidence({ sessionId }) {
  const [revision, refresh] = useState(0);
  const result = useEvidenceRequest(`/dashboard/sessions/${encodeURIComponent(sessionId)}/ticket`, "json", revision);
  const ticketId = result?.value?.ticket_id;
  return (
    <EvidencePanel ticketId={ticketId} revision={revision} onRefresh={() => refresh((value) => value + 1)}>
      {!result && <p role="status" className="text-sm text-[var(--text-quiet)]">Finding the linked ticket…</p>}
      {result?.error && <p role="alert" className="text-sm text-[var(--status-warning-ink)]">Could not load the linked ticket. Refresh evidence to retry.</p>}
      {result?.value && !ticketId && <p className="text-sm text-[var(--text-quiet)]">No ticket is linked to this session.</p>}
      {ticketId && <p className="text-sm font-medium tabular-nums">Ticket #{ticketId}</p>}
    </EvidencePanel>
  );
}

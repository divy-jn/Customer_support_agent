"use client";

import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { adminFetch } from "../../lib/agent-auth";
import { API_BASE } from "../../lib/api";

const endpoint = `${API_BASE}/api/v1/admin/knowledge-base`;

export default function KnowledgeBasePage() {
  const [directory, setDirectory] = useState({ status: "loading", documents: [] });
  const [directoryVersion, setDirectoryVersion] = useState(0);
  const [selection, setSelection] = useState(null);
  const [preview, setPreview] = useState(null);
  const [indexing, setIndexing] = useState(false);
  const [indexMessage, setIndexMessage] = useState(null);
  const [copyMessage, setCopyMessage] = useState(null);
  const readerTitle = useRef(null);
  const lastTrigger = useRef(null);
  const activeSelection = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    async function loadDocuments() {
      try {
        const response = await adminFetch(endpoint, { signal: controller.signal, cache: "no-store" });
        if (!response.ok) throw new Error("Could not load documents");
        const data = await response.json();
        if (!Array.isArray(data.documents)) throw new Error("Invalid document list");
        if (!controller.signal.aborted) setDirectory({ status: "ready", documents: data.documents });
      } catch {
        if (!controller.signal.aborted) {
          setDirectory((previous) => ({ ...previous, status: "error" }));
        }
      }
    }

    void loadDocuments();
    return () => controller.abort();
  }, [directoryVersion]);

  useEffect(() => {
    if (!selection) return;
    const controller = new AbortController();
    async function loadDocument() {
      try {
        const response = await adminFetch(`${endpoint}/${encodeURIComponent(selection.filename)}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (!response.ok) throw new Error("Could not load document");
        const data = await response.json();
        if (typeof data.content !== "string") throw new Error("Invalid document");
        if (!controller.signal.aborted) setPreview({ selection, status: "ready", content: data.content });
      } catch {
        if (!controller.signal.aborted) setPreview({ selection, status: "error" });
      }
    }

    void loadDocument();
    return () => controller.abort();
  }, [selection]);

  useEffect(() => {
    if (selection && !window.matchMedia("(min-width: 1024px)").matches) {
      readerTitle.current?.focus();
    } else if (!selection) {
      lastTrigger.current?.focus();
    }
  }, [selection]);

  function reloadDocuments() {
    setDirectory((previous) => ({ ...previous, status: "loading" }));
    setDirectoryVersion((version) => version + 1);
  }

  function selectDocument(filename, trigger) {
    if (trigger) lastTrigger.current = trigger;
    const next = filename ? { filename } : null;
    activeSelection.current = next;
    setSelection(next);
    setCopyMessage(null);
  }

  async function reindex() {
    setIndexing(true);
    setIndexMessage(null);
    try {
      const response = await adminFetch(`${endpoint}/reingest`, { method: "POST" });
      const data = await response.json();
      if (!response.ok || data.status !== "success") throw new Error("Re-index failed");
      setIndexMessage({ text: "Knowledge base re-indexed." });
      reloadDocuments();
    } catch {
      setIndexMessage({ error: true, text: "Could not confirm re-indexing. Check Activity Logs before retrying." });
    } finally {
      setIndexing(false);
    }
  }

  async function copyDocument() {
    if (preview?.status !== "ready" || preview.selection !== selection) return;
    setCopyMessage(null);
    try {
      await navigator.clipboard.writeText(preview.content);
      if (activeSelection.current === selection) setCopyMessage({ text: "Document copied." });
    } catch {
      if (activeSelection.current === selection) {
        setCopyMessage({ error: true, text: "Could not copy. Select the text to copy it manually." });
      }
    }
  }

  const currentPreview = selection && preview?.selection === selection ? preview : null;

  return (
    <div className="mx-auto max-w-6xl space-y-5 px-4 py-5 sm:px-6 lg:px-8">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <h1 className="text-[22px] font-semibold leading-tight tracking-tight">Knowledge Base</h1>
        <button type="button" disabled={indexing || directory.status !== "ready" || !directory.documents.length}
          onClick={reindex} className="ui-button ui-button-secondary min-h-10 px-3 text-sm">
          {indexing ? "Re-indexing…" : "Re-index knowledge base"}
        </button>
      </header>
      {indexing && <p role="status" className="text-sm text-[var(--text-secondary)]">Updating the search index…</p>}
      {indexMessage && <p role={indexMessage.error ? "alert" : "status"} className={`text-sm ${indexMessage.error ? "text-[var(--status-danger-ink)]" : "text-[var(--status-success-ink)]"}`}>{indexMessage.text}</p>}

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(12rem,1fr)_minmax(0,2.2fr)]">
        <section aria-labelledby="knowledge-documents" className={`ui-panel min-w-0 overflow-hidden ${selection ? "hidden lg:block" : ""}`}>
          <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-4 py-3">
            <h2 id="knowledge-documents" className="text-sm font-semibold">Documents</h2>
            {directory.status === "ready" && (
              <span className="text-sm tabular-nums text-[var(--text-quiet)]">{directory.documents.length}</span>
            )}
          </div>
          {directory.status === "loading" && <p role="status" className="p-4 text-sm text-[var(--text-quiet)]">Loading documents…</p>}
          {directory.status === "error" && (
            <div className="space-y-2 p-4 text-sm">
              <p role="alert" className="text-[var(--status-danger-ink)]">Could not load the document list.</p>
              <button type="button" onClick={reloadDocuments} className="ui-button ui-button-secondary min-h-10 px-3">Retry</button>
            </div>
          )}
          {directory.status === "ready" && !directory.documents.length && (
            <p className="px-4 py-5 text-sm text-[var(--text-quiet)]">No documents are available.</p>
          )}
          {!!directory.documents.length && (
            <ul className="divide-y divide-[var(--border-subtle)]">
              {directory.documents.map((document) => (
                <li key={document.filename}>
                  <button type="button" aria-pressed={selection?.filename === document.filename}
                    onClick={(event) => selectDocument(document.filename, event.currentTarget)}
                    className="w-full space-y-1 px-4 py-3 text-left hover:bg-[var(--bg-subtle)] focus-visible:-outline-offset-2 aria-pressed:bg-[var(--accent-soft)]">
                    <span className="block text-sm font-medium [overflow-wrap:anywhere]">{document.filename}</span>
                    <span className="block text-xs text-[var(--text-quiet)]">
                      {(document.size_bytes / 1024).toFixed(1)} KB · {new Date(document.modified_at).toLocaleDateString()}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-labelledby="knowledge-reader" className={`ui-panel min-w-0 ${selection ? "" : "hidden lg:block"}`}>
          {selection ? (
            <>
              <div className="space-y-3 border-b border-[var(--border-subtle)] px-4 py-3 sm:px-5">
                <button type="button" onClick={() => selectDocument(null)}
                  className="ui-button ui-button-ghost min-h-10 px-3 text-sm lg:hidden">Back to documents</button>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 id="knowledge-reader" ref={readerTitle} tabIndex={-1} className="min-w-0 text-sm font-semibold [overflow-wrap:anywhere]">
                    {selection.filename}
                  </h2>
                  {currentPreview?.status === "ready" && (
                    <button type="button" onClick={copyDocument} className="ui-button ui-button-secondary min-h-10 px-3 text-sm">Copy document</button>
                  )}
                </div>
                {copyMessage && <p role={copyMessage.error ? "alert" : "status"} className={`text-sm ${copyMessage.error ? "text-[var(--status-danger-ink)]" : "text-[var(--status-success-ink)]"}`}>{copyMessage.text}</p>}
              </div>
              <div className="p-4 text-sm text-[var(--text-secondary)] [overflow-wrap:anywhere] sm:p-5">
                {!currentPreview && <p role="status">Loading document…</p>}
                {currentPreview?.status === "error" && (
                  <div className="space-y-2">
                    <p role="alert" className="text-[var(--status-danger-ink)]">Could not load this document.</p>
                    <button type="button" onClick={() => selectDocument(selection.filename)} className="ui-button ui-button-secondary min-h-10 px-3">Retry document</button>
                  </div>
                )}
                {currentPreview?.status === "ready" && (
                  <article className="markdown-body space-y-3 [&_a]:text-[var(--accent)] [&_a]:underline [&_h1]:text-base [&_h1]:font-semibold [&_h2]:text-sm [&_h2]:font-semibold [&_h3]:font-semibold [&_ol]:list-decimal [&_ol]:pl-5 [&_pre]:overflow-x-auto">
                    <ReactMarkdown skipHtml>{currentPreview.content}</ReactMarkdown>
                  </article>
                )}
              </div>
            </>
          ) : (
            <div className="space-y-1 p-5">
              <h2 id="knowledge-reader" className="text-sm font-semibold">Document preview</h2>
              <p className="text-sm text-[var(--text-quiet)]">Select a document to read it.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

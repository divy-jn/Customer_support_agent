# System Architecture & Design Choices

This document explains the technical architecture of the IntelliSupport Customer Support Agent, specifically tailored for project evaluations, viva-voce, and SDE interviews.

---

## 1. High-Level Flow

### Request Flow
1. **Frontend:** The Next.js frontend captures user input.
2. **WebSocket Layer:** The message is sent over a WebSocket connection to the FastAPI backend, bypassing HTTP overhead for real-time bidirectional communication.
3. **Authentication:** The connection is validated using a JWT (`customer_id`).
4. **LangGraph Orchestration:** The backend passes the message to LangGraph.
5. **Tool Execution:** The LLM decides what actions to take (e.g., query RAG, query Supabase).
6. **Response:** The final formatted response is streamed back to the frontend.

### Authentication & Ownership Flow
Security is paramount in a multi-tenant system. 
- The **Frontend** never sends `customer_id` in the JSON payload of the WebSocket messages. 
- Instead, the backend extracts the `customer_id` securely from the JWT attached to the WebSocket connection.
- When the LLM decides to execute a tool (like `track_order`), the backend **hard-injects** the authenticated `customer_id` into the tool's parameters.
- If the LLM hallucinates and tries to fetch data for Customer B while Customer A is logged in, the SQL query will enforce `WHERE customer_id = 'A'`, returning nothing.

---

## 2. Component Details & Interview Questions

### Q: Why did you choose LangGraph instead of a standard LangChain AgentExecutor?
**A:** Standard ReAct agents run in a black-box loop. LangGraph allows us to define the AI conversation as a deterministic State Machine. This gives us explicit control over the routing. For example, if we detect an angry customer, we can hard-code an edge to an `EscalationNode` rather than hoping the LLM decides to escalate on its own. It also makes implementing "Pending Approval" gates trivial, as we can simply pause the state machine.

### Q: Why use WebSockets instead of REST APIs?
**A:** Customer support requires real-time features. We need server-to-client push events for two major reasons:
1. When an agent takes over a chat, we need to immediately notify the customer's UI to change its state.
2. AI responses can take several seconds to generate. WebSockets allow us to stream tokens in real-time, improving the perceived latency.

### Q: Why use Supabase?
**A:** Supabase provides an instant, hosted PostgreSQL database. Crucially, it provides out-of-the-box Row Level Security (RLS). While our Next.js frontend doesn't query Supabase directly, RLS guarantees that even if a public API key leaks, the data remains locked down, requiring the backend service role key.

### Q: Why use Pinecone for RAG instead of Postgres pgvector?
**A:** Pinecone is a purpose-built Vector Database optimized for ultra-fast nearest-neighbor search at scale. While `pgvector` is excellent, separating the operational database (Supabase) from the vector search engine (Pinecone) allows us to scale vector search independently of transactional workloads, which is a common pattern in enterprise AI systems.

### Q: How do you prevent cross-customer data leakage?
**A:** The fundamental rule is: **Never trust the LLM with identity**. The LLM operates in an untrusted context. When the LLM says "Fetch order #1234 for customer #5", the backend interception layer (`_execute_tool` in `graph.py`) forcefully overwrites `customer_id = 5` with the `customer_id` extracted from the JWT. 

### How does cancellation approval work?

1. The server creates a signed proposal bound to an order, a customer, a session, an operation key and an expiry.
2. The customer selects a reason, reviews the order number and confirms. Typing “yes” only brings the controls back.
3. The WebSocket handler validates the `approval_response` event and atomically claims the matching pending approval. Only one tab can claim it.
4. PostgreSQL checks eligibility under a row lock and records the reason in `order_cancellation_reasons` in the same transaction as the cancellation. The explanation stays out of the chat transcript.

Staff clients send `X-Client-Request-Id` and a JSON body such as `{"reason":"other","explanation":"Moving home"}` to `POST /api/v1/orders/{order_id}/cancel`. Accepted reasons are `mistake`, `price`, `delay`, `address`, `change_item`, `payment`, `not_needed` and `other`. Only `other` requires an explanation of 1–300 characters. Reuse the same request ID and payload after a lost acknowledgement.

### What happens if the connection drops?

Tabs sharing a session receive the same replies on one backend instance. The customer can reconnect to see the transcript and any pending decision still in the session store. A transcript alone cannot reactivate an approval.

Before dispatch, the chat handler records the operation identity in `approval-recovery.sqlite3` beside `TRANSCRIPT_SPOOL_PATH`. Keep this directory writable and persistent across restarts. After a timeout the worker checks the exact customer, operation key, action and order. Checks are scheduled after 5, 15 and 45 seconds. A crash before acknowledgement leaves a 90-second recovery window. Recovery never submits the original mutation again.

If the result is still unknown, the worker opens a high-priority ticket. Failed ticket attempts retry after five minutes using the same ticket request ID. Recovered outcomes remain available for reconnects for seven days. This local queue and WebSocket fan-out assume a single backend instance.

## 3. Private claim photo authenticity

From `backend`, set `DEMO_DATABASE_URL` to the local demo and apply the additive
migration with `python -m scripts.rebuild_demo --add-claim-photo-authenticity`.
For other environments, apply the `CLAIM PHOTO AUTHENTICITY` section of
`backend/scripts/schema.sql` through the database migration process.

The one-shot worker uses the backend's direct PostgreSQL settings. Local mode
is the default. Run fingerprinting first to make its software tags available.

```text
python -m app.claim_photo_verification --batch-size 25
python -m app.claim_photo_authenticity --batch-size 25
```

Each run accepts a batch size from 1 through 100. A completed result is reused
for the same image, detector, and detector version. A processing error leaves a
retryable row with no findings. An interrupted worker's lease expires after
120 seconds.

Local version `1` recognizes these names at the start of EXIF Software or PNG
Software, including the prefixes `Generated by` for generators and
`Edited with` for editors.

- Generators include Midjourney, Stable Diffusion, DALL-E, and Adobe Firefly.
- Editors include Adobe Photoshop, Adobe Lightroom, Affinity Photo, and GIMP.

A recognized name produces a low-confidence metadata observation. Each
question is evaluated independently. Unrecognized or absent tags leave it
inconclusive. A label can be added, changed, or removed, and it cannot establish
the history of the pixels. The rule inputs are only the two stored software
tags. The worker does not inspect invoice status, matches, or camera fields.

### External HTTP contract

Set `CLAIM_AUTHENTICITY_PROVIDER=external` and configure
`CLAIM_AUTHENTICITY_EXTERNAL_URL`, `CLAIM_AUTHENTICITY_EXTERNAL_NAME`, and
`CLAIM_AUTHENTICITY_EXTERNAL_VERSION`. The name and version must each contain
1–96 ASCII letters, digits, periods, underscores, colons, or hyphens and start
with a letter or digit. Change the version when the detector's rules or model
change. The external adapter can process a committed image before its
fingerprint is available.

The endpoint receives one POST per image. The body is a raw JPEG made from the
decoded photo, oriented and sized to a maximum edge of 2,400 pixels and capped
at 3,500,000 bytes. The copy contains visible image content, including any text
in the pixels. Original bytes, original metadata, hashes, and claim identifiers
stay in PostgreSQL. The request carries `Content-Type: image/jpeg` and
`Accept: application/json`. If configured, `CLAIM_AUTHENTICITY_EXTERNAL_TOKEN`
is sent as a bearer token. The adapter uses HTTPS, with loopback HTTP available
for local testing. It follows no redirects and ignores environment proxy
settings.

The default I/O timeout is 15 seconds, configurable from greater than zero
through 45 seconds via `CLAIM_AUTHENTICITY_EXTERNAL_TIMEOUT_SECONDS`. The
connect timeout is the lesser of five seconds and that setting. The timeout
applies to HTTPX operations, including waits for response data. The total request
deadline includes JPEG preparation and reserves the final five seconds of the
worker lease for connection cleanup and recording the outcome. Reaching the
deadline cancels the request and leaves a retryable result with no findings.

Respond with HTTP 2xx and an uncompressed UTF-8 `application/json` body of
at most 8,192 bytes. Return the configured detector name and version and
exactly these two findings.

```json
{
  "detector": "example-detector",
  "version": "1",
  "ai_generation": {
    "status": "signal_observed",
    "signal": "The detector found a pattern associated with synthetic images.",
    "confidence": "low",
    "limitations": "This pattern can also occur in ordinary photographs."
  },
  "digital_editing": {
    "status": "inconclusive",
    "signal": "The detector could not distinguish editing from recompression.",
    "confidence": "unknown",
    "limitations": "The input is a resized JPEG copy."
  }
}
```

For each finding, `signal` and `limitations` must be printable lines of
1–280 characters. Use `low`, `medium`, or `high` confidence with
`signal_observed`, and `unknown` with `inconclusive`. The worker rejects
extra fields and mismatched identities. HTTP failures and malformed responses
remain retryable and produce no findings. Both detectors write private
observations for review, outside customer APIs, WebSocket events, and chat
prompts.

## 4. Staff claim-photo receipt report

Apply the local additive migration from `backend` with
`python -m scripts.rebuild_demo --add-claim-photo-report` and the existing
`DEMO_DATABASE_URL` configuration. For other environments, apply the
`CLAIM PHOTO REPORT` section of `backend/scripts/schema.sql` through the
database migration process.

Staff can call `GET /api/v1/tickets/{ticket_id}/photo-receipts/{receipt_id}/report`
with the same agent or admin credentials used for takeover. The backend follows
the receipt to its claim and conversation. The requested ticket must share
the customer and have a durable link through that conversation, a handoff, or
an escalation record. A ticket's order, when present, must match the claim.
If the link leaves multiple completed claims eligible, the report is unavailable
until the ticket identifies one through its existing linkage. Invalid pairings
return 404. Responses use `Cache-Control: no-store`.

Each read rebuilds the report from the current fingerprint and vision versions
and the configured authenticity detector and version. It persists one private
row per receipt and report version, updating the row only when the report
changes. A later fingerprint can add a match to an earlier receipt. Match
details contain only positions within this receipt, scope, kind, count, and
minimum hash distance. They expose no records from the matched order.

### Version 1 review-priority rules

| Signal | Points |
| --- | ---: |
| Visible product/model, reported issue, or invoice/label conflict | 60 each |
| Exact photo reuse across orders | 60 |
| Visual similarity across orders | 20 |
| Exact reuse on another claim for the same order | 10 |
| Visual similarity on another claim for the same order | 5 |
| Repeat within the same claim | 0 |
| Comparable capture timestamp before recorded delivery | 15 |
| Configured detector reports a possible AI-generation signal | 15 |
| Configured detector reports a possible digital-editing signal | 5 |
| Missing or retryable checks, missing EXIF, unavailable slip, or inconclusive visible evidence | 0 |

Each rule contributes at most once per receipt. Only the strongest duplicate
category adds points. The score is capped at 100 and prioritizes human review.
`FLAGGED` starts at 60, even when other checks are pending. `VERIFIED` requires
a zero score, complete fingerprint and configured detector results for every
photo, and a complete vision check that supports both the model and the
reported issue. An unavailable or unreadable slip is allowed because the owned
order number establishes proof of purchase. All other reports are
`NEEDS_REVIEW`. For D07, a readable BassBuds label can support the model while
ear tips outside the frame leave the agent to establish whether the accessory
is missing. The report supplies evidence and review reasons. Resolution
authority remains with the existing claim process.

## Cancellation and delivery address

Under `demo-retail-v1`, customer chat asks for confirmation before cancelling
an order. The idempotent database operation locks the authenticated customer's
order and checks the current status and shipment timestamp before writing. An
active, unshipped order can be cancelled after processing has started.

An order carries its own shipping address. Order help explains that a change
can be requested before processing or shipment and strictly less than 60
minutes after purchase. An eligible customer can contact support. The app
currently has no write for an order's shipping address or for a customer's
saved address.

The `ORDER MUTATION POLICY` and updated `ORDER TRIAGE` migrations are pending
for the next hosted rollout. Apply both sections of `backend/scripts/schema.sql`
before starting the updated application. For the local demo, run
`python -m scripts.rebuild_demo --add-order-mutation-policy` from `backend`.

## Delivered-but-missing orders

Order help offers a delivery investigation or a receipt confirmation for a
completed delivery dispute on an owned order marked delivered. This follows
the claim-evidence policy for an absent parcel. A shipment in transit uses
delivery-delay guidance.

The order-triage transaction locks the order and rechecks ownership, status,
and the active claim. One durable dispute outcome per owned order is shared
across chats. An investigation creates an escalated Support Tickets entry and
a pending handoff in the same transaction. Confirming receipt closes the
recorded investigation, adds the customer's update to the ticket, and clears
its queued handoff. Receipt confirmation is terminal. Conversation links and
agent assignment remain independent of this outcome.

Apply the additive `ORDER TRIAGE` section of `backend/scripts/schema.sql` to
enable the workflow. For the local demo, run
`python -m scripts.rebuild_demo --add-order-triage` from `backend`.

## Automatic claim-photo processing

`python -m app.claim_photo_worker` polls PostgreSQL for committed receipts,
including any uploaded before startup. Uploads still commit originals and
return their receipt without waiting for a provider. The worker runs separate
fingerprint, authenticity, vision, and routing lanes. A photo's fingerprint supplies
its authenticity input. A receipt becomes eligible for vision when every
photo has a completed fingerprint and configured authenticity result.

| Setting | Default | Behavior |
| --- | --- | --- |
| `CLAIM_PHOTO_VISION_MODEL_ID` | Required | Image-capable Bedrock model or inference profile |
| `CLAIM_PHOTO_WORKER_BATCH_SIZE` | 8 | Maximum items per batch, 1–25 |
| `CLAIM_PHOTO_WORKER_POLL_SECONDS` | 2 | Wait after an idle batch, 0.05–60 seconds |
| `CLAIM_PHOTO_WORKER_RETRY_SECONDS` | 60 | Fixed per-item cooldown after failure, 0.1–3,600 seconds |
| `CLAIM_PHOTO_WORKER_VISION_CONCURRENCY` | 2 | Independent vision lanes per process, 2–4 |

Workers exclude completed versioned results and claim new or due work first.
After an error the same item becomes eligible again when its cooldown expires.
An expired vision or authenticity lease becomes eligible after 120 seconds.
Fingerprinting retains its short database lock and serializes match
publication. A provider can be called again if its worker stopped before
persisting a result. Repeated completed results are reused across restarts.

The customer can read
`GET /api/v1/claims/{claim_id}/photo-receipts/{receipt_id}/processing-status`
with customer authentication. It returns the requested `receipt_id` and
`processing_status`. `received` means the receipt is committed and work has
yet to start. `reviewing` includes pending checks and retries. The worker
records the start before fingerprinting. `review_complete` requires a completed
fingerprint and configured authenticity result for every photo, plus the
completed vision check. A valid inconclusive finding completes its check.
For the current receipt, the review finishes after the worker records the
routing outcome for the current scoring inputs. With no decision for the
active inputs, the receipt shows `reviewing`. When a specialist was requested,
the status response also includes `specialist_review_requested: true`. This
is an exact-receipt record of the request. Agent takeover continues through
the existing assignment path.

### Human handoffs from completed reviews

Apply the `CLAIM PHOTO ROUTING` schema section before starting the updated API
and worker. For the local demo, run
`python -m scripts.rebuild_demo --add-claim-photo-routing` from `backend`.
The existing `python -m app.claim_photo_worker` command enables routing.

The routing lane uses the same private report builder and scoring rules as the
staff endpoint. It considers the latest committed attempt per claim only after
all configured checks complete. A short transaction locks the claim using the
same lock as upload attempt allocation, rechecks the current receipt, and commits
the report, routing outcome, and any ticket and handoff together. A rollback
leaves the receipt eligible for the next poll. A private digest binds the
decision to the configured detector identity and version, scoring versions,
claim selections, and the exact normalized evidence read for the report.
Changed inputs, including new matches, trigger a decision for that input
snapshot. Overlapping worker versions each retain their own decisions.
Existing receipts without a recorded decision are evaluated on the next poll.

`NEEDS_REVIEW` and `FLAGGED` use the existing Support Tickets queue and its
durable pending handoffs. The worker prefers an explicitly claim-linked open
handoff. It reuses a fallback only when one open ticket for the same owner
and conversation with a compatible order is eligible. If several remain,
the worker creates a claim-linked escalated chat ticket and preserves the
existing tickets. Once that link is recorded, staff evidence access uses the
explicit claim link. Staff can find the evidence from the ticket or session. A
`VERIFIED` receipt retains its report without entering the queue. Customer
status reads have no routing side effects and expose no report findings.

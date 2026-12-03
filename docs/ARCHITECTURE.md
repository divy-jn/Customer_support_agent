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

### Q: How does the High-Risk Approval Flow work?
**A:** Destructive actions (like `cancel_order`) must not be autonomous.
1. When the LLM selects the `cancel_order` tool, the `db_plan_node` detects the action is in the `HIGH_RISK_ACTIONS` set.
2. Instead of executing it, it returns a `pending_approval` state object and asks the user for confirmation.
3. LangGraph pauses.
4. When the user replies "Yes", the backend detects the pending state, routes the execution to `db_execute_node`, verifies the `customer_id` again, and finally executes the SQL mutation.

### Q: What happens if the WebSocket disconnects?
**A:** The frontend is designed to automatically reconnect. The backend persists the entire conversation transcript to Supabase under a unique `session_id`. Upon reconnection, the backend fetches the `session_id` and restores the chat history, making disconnects entirely transparent to the user.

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

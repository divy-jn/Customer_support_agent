# IntelliSupport

[![CI on main](https://github.com/divy-jn/Customer_support_agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/divy-jn/Customer_support_agent/actions/workflows/ci.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

IntelliSupport is a retail support application. Customers can ask about a product, track an order, attach evidence to a claim and return to the same conversation. Support agents can pick up the conversation, inspect the order and follow up through a ticket. Administrators manage knowledge, settings and activity logs.

[Hosted demo](https://csa.divyjain.me/) · [Try the customer chat](https://csa.divyjain.me/chat) · [Agent dashboard](https://csa.divyjain.me/agent) · [Admin console](https://csa.divyjain.me/admin) · [Service health](https://csa.divyjain.me/health)

> [!WARNING]
> The hosted demo offers public test sign-in. The agent and admin demo buttons use the **same administrator account**. Use synthetic data only. Never enter real payment details, private documents or customer information. Disable demo sign-in before connecting real customer data.

[Quick start](#local-setup) · [Architecture](#how-a-request-moves-through-the-system) · [Claims](#claim-review-and-compensation) · [Testing](#testing) · [Deployment](#deployment-and-health) · [Contributing](#branch-workflow)

## Explore the demo

| Portal | Try this |
| --- | --- |
| [Customer](https://csa.divyjain.me/chat) | Sign in with the test customer. Ask “Where is my latest order?” Then ask a follow-up about an item, check a policy or choose **History** then a saved conversation and **Continue chat**. Signing back in on the same browser reopens your last chat. **New Chat** starts a separate conversation. |
| [Agent](https://csa.divyjain.me/agent) | Select **Open agent dashboard as test administrator**. Review [active sessions](https://csa.divyjain.me/agent/sessions), [saved chats](https://csa.divyjain.me/agent/history), [customers](https://csa.divyjain.me/agent/customers), [products](https://csa.divyjain.me/agent/products) and [support tickets](https://csa.divyjain.me/agent/tickets). |
| [Admin](https://csa.divyjain.me/admin) | Inspect [knowledge](https://csa.divyjain.me/admin/knowledge), [settings](https://csa.divyjain.me/admin/settings) and [activity logs](https://csa.divyjain.me/admin/logs). Ordinary agent accounts cannot open admin pages. |

To see a handoff from both sides, use separate browser profiles for the customer and staff sessions. Ask for a human in chat, then check the staff workspace for the conversation and ticket. Avoid changing shared settings or sending email during a walkthrough.

## How a request moves through the system

```mermaid
flowchart TD
    Customer[Customer chat] --> Web[Next.js 16 and React 19]
    Staff[Agent and admin portals] --> Web
    Web -->|Sign in| Auth[Supabase Auth]
    Web <-->|REST and WebSocket| API[FastAPI]
    API -->|Verify identity and role| Auth
    API --> Graph[LangGraph V2]
    Graph --> Domains[General / Product / Order / Payment]
    Domains --> Model[AWS Bedrock or Vertex AI]
    Domains --> KB[Policy retrieval with Pinecone]
    Domains --> Policy[Tool permissions and approval checks]
    Policy --> DB[(Supabase PostgreSQL)]
    API <--> DB
    DB --> Outbox[Outbox worker]
    Outbox --> Mail[Gmail notifications]
    DB --> Photos[Claim photo and credit worker]
    Photos --> DB
    DB --> Refund[Refund reconciliation poller]
    Refund --> Tickets[Support Tickets]
    Tickets --> Staff
```

| Responsibility | Implementation |
| --- | --- |
| Identity | [Supabase token exchange](backend/app/supabase_auth.py) maps a verified user to a customer or an active staff account. [API dependencies](backend/app/dependencies.py) enforce the application role. |
| Conversation | [Customer UI](frontend/app/support/page.js) and [WebSocket handlers](backend/app/websocket/) carry messages and restore context. [Persistence](backend/app/persistence/) manages sessions and transcripts. |
| AI routing | The [domain graph](backend/app/agents/domain_graph.py) selects a specialist. [Routing policy](backend/app/agents/routing_policy.py), [Guardian](backend/app/agents/guardian.py) and [approval service](backend/app/agents/approval_service.py) constrain actions. |
| Tools and handoff | [Tools](backend/app/tools.py), [MCP servers](backend/app/mcp/) and [escalation services](backend/app/escalation/) connect chat to catalog, orders and staff workflows. |
| Notifications | [Outbox](backend/app/outbox/) records pending work for asynchronous dispatch and retry. [Email templates](backend/app/email_service.py) and the [Gmail service](backend/app/mcp/gmail_server.py) handle delivery. |
| Operations | [LangSmith mapping](docs/langsmith_mapping.md) describes traces. [Deployment notes](DEPLOY.md) cover model settings, tracing privacy, worker configuration and troubleshooting. |

## Claim review and compensation

A customer can attach a photo to a claim in [chat](frontend/app/components/ClaimPhotoUpload.js). The [photo worker](backend/app/claim_photo_worker.py) processes receipts. [Review routing](backend/app/claim_photo_routing.py) can direct a case to a specialist. A completed review alone does not guarantee compensation.

After photo verification, [Order help](frontend/app/components/ClaimResolution.js) shows available resolutions, affected items, quantities, the eligible amount in INR and the terms for each choice. Review one option and confirm it separately. Open **Support history → Refunds and credits** to revisit a recorded choice after leaving chat. A transaction timeline shows each stage of the same amount. The demo never transfers real money.

| Customer-scoped operation | What it establishes |
| --- | --- |
| `GET /api/v1/claims/{claim_id}/resolution-offer` | Returns the next review step, an existing acceptance or eligible options with affected items, quantities, INR amount and terms. |
| `POST /api/v1/claims/{claim_id}/resolution-offer/confirm` | Records an explicit choice and reserves the affected lines. Send the option’s `confirmation_reference` in JSON and a UUID in the `Idempotency-Key` header. |
| `GET /api/v1/me/resolutions?offset=0` | Lists the signed-in customer's accepted claims in pages of ten. |
| `GET /api/v1/claims/{claim_id}/resolution-history` | Shows when the choice was recorded, a refund was queued or simulated, or a credit was issued and when it expires. |
| `GET /api/v1/claims/{claim_id}/resolution-credit` | Checks the credit status. Show the issued reference and expiry only after issuance. |

Retry a lost confirmation response with the same key and reference. If the server returns changed terms, review the new offer and ask for fresh confirmation. See the [offer implementation](backend/app/claim_resolution_offer.py) and [contract tests](backend/tests/test_claim_resolution_offer.py).

- **Store credit** — [credit issuance](backend/app/claim_credit_issuance.py) runs separately from acceptance. A recorded choice can still be waiting for issuance.
- **Original payment method** — the [reconciliation poller](backend/app/claim_refund_reconciliation.py) links the acceptance to a billing ticket titled **Original-method refund reconciliation**. Staff review the payment, amount and affected lines. Queueing does not initiate or settle a provider refund.

### Try a simulated refund

1. Use an empty local demo database with the latest schema. In `backend/`, run `python -m scripts.seed_database --enable-demo-compensation` instead of the regular seed command. Only new synthetic captured payments are marked as having complete compensation history. Existing records stay unchanged.
2. Set `DEMO_REFUND_SIMULATION=true` on the local API. Start the API and photo worker. For existing local schemas, apply `python -m scripts.rebuild_demo --add-claim-resolution-offers`, `python -m scripts.rebuild_demo --add-claim-refund-reconciliation` and `python -m scripts.rebuild_demo --add-worker-recovery` before starting the API and worker. Existing payments still need verified compensation history.
3. As a customer, confirm an eligible original-payment offer. As a specialist, open the billing ticket in **Agent → Support tickets**. Review the accepted amount and items, then select **Review demo refund** and **Confirm simulated refund**. The server validates the accepted payment and allocations under a lock. Retries return the same receipt.
4. Refresh the customer's history. Closing a ticket alone leaves the refund unsettled. Store credit is issued independently by the worker. No payment provider is involved.

## Local setup

Use **Python 3.12**, **Node.js 22** and npm to match CI. The application uses Supabase Auth and its data API. A standalone PostgreSQL database is useful for integration tests but does not provide those services.

### 1. Install dependencies

Start in a fresh checkout. The examples use PowerShell.

```powershell
git clone https://github.com/divy-jn/Customer_support_agent.git
cd Customer_support_agent
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
cd ../frontend
npm ci
cd ..
```

On macOS or Linux, use `python3.12 -m venv .venv`, `source .venv/bin/activate` and `cp .env.example .env` in the backend directory. Keep existing environment files if you already have a configured checkout.

### 2. Prepare Supabase and server settings

Use a separate development project. Apply [schema.sql](backend/scripts/schema.sql) in its SQL editor. Review changes before applying them to a populated database. Configure [backend/.env](backend/.env.example) using the [settings definitions](backend/app/config.py).

| Purpose | Settings |
| --- | --- |
| Database and identity | Set `SUPABASE_URL`, server-only `SUPABASE_KEY` and public `SUPABASE_ANON_KEY` for the same project. For direct PostgreSQL access use `DATABASE_URL` or `DATABASE_PASSWORD`. |
| Signing | Generate separate random values for `JWT_SECRET` and `APPROVAL_SIGNING_SECRET`, each at least 32 characters. Clear unused example bearer credentials such as `AGENT_SECRET`. |
| Local routing | Set `APP_ENVIRONMENT=development`, `AGENT_ARCHITECTURE_MODE=v2_all`, `API_PORT=8002` and allow `http://localhost:3003` in `CORS_ORIGINS`. |
| Model access | The example uses `LLM_PROVIDER=bedrock`, `LLM_MODEL=deepseek.v3.2` and `AWS_REGION=us-east-1`. Configure AWS credentials with model access. For Vertex AI, select `vertex` and set the model, project, location and Google credentials. |
| Knowledge and tracing | Configure `PINECONE_API_KEY`, `PINECONE_INDEX_NAME` and the desired `PINECONE_NAMESPACE`. Enable LangSmith only after reviewing the data sent to traces. |
| Mail | Configure `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` and `SUPPORT_TEAM_EMAIL` for notifications. `EMAIL_TEST_RECIPIENT` is restricted to development and test. |

Create a verified Supabase Auth user. For customer access, create a matching `customers` record with a linked `supabase_user_id` or an unlinked matching email. For staff, create an active `staff_accounts` record with the Auth UUID, email and role `agent` or `admin`. Seeding order data alone does not create Auth credentials.

### 3. Configure the browser

Create `frontend/.env.local` with the public values from the same project.

```dotenv
NEXT_PUBLIC_API_URL=http://localhost:8002
NEXT_PUBLIC_WS_URL=ws://localhost:8002
NEXT_PUBLIC_SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=YOUR_PUBLIC_KEY
```

Keep service credentials, database passwords and signing keys out of `NEXT_PUBLIC_*`. Start with all `DEMO_*_PASSWORD` settings empty. The [demo endpoints](backend/app/demo_login.py) require a same-origin request with a configured server password. The hosted [Caddy configuration](Caddyfile) routes these requests. For local development on separate ports, use email and password sign-in.

### 4. Start the API and frontend

In the activated Python environment, from the repository root, run

```powershell
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
```

In a second terminal, from the repository root, run

```powershell
cd frontend
npm run dev
```

Open the [project overview](http://localhost:3003), [chat](http://localhost:3003/support), [agent](http://localhost:3003/agent) or [admin](http://localhost:3003/admin). Older `/chat` links redirect to `/support`. Check [API health](http://localhost:8002/health) and the [interactive API reference](http://localhost:8002/docs).

### Check claim processing

Open **Admin → System Health → Claim workers**. The page refreshes every 15 seconds while visible. A delayed poll means the last recorded batch is at least three minutes old. A large batch may still be running. A missing signal means the task has never reported to this database.

- For stalled photo reviews or credits, check the standalone claim worker. For pending refund tickets, check the API process. Pending refunds here count accepted choices awaiting ticket creation. They do not measure payment settlement.
- An interrupted photo check can be reclaimed after its lease expires. Check again after the next poll. Avoid resubmitting the photo or repeating a credit to clear a backlog.
- Failed handoffs, credit issues and refund ticket writes retry automatically with increasing delays up to one hour. Check logs and fix recurring errors before restarting a process. Restarting preserves scheduled retries.

### Optional data and workers

Run these commands from `backend/` with the virtual environment active.

| Task | Command and prerequisites |
| --- | --- |
| Check a disposable demo database | Set `DEMO_DATABASE_URL` to a loopback PostgreSQL database named `intellisupport_demo`. Run `python -m scripts.rebuild_demo --check-target`. See [target checks](backend/scripts/rebuild_demo.py). |
| Seed retail demo records | With the schema installed on that local target, run `python -m scripts.seed_database`, then `python -m scripts.seed_database --verify`. The [seed script](backend/scripts/seed_database.py) compares an existing dataset. |
| Index company policies | Edit [knowledge base Markdown](backend/knowledge_base/), run `python -m scripts.ingest_knowledge --dry-run`, then [ingest](backend/scripts/ingest_knowledge.py) with `python -m scripts.ingest_knowledge` against an isolated index. Set the reader namespace to the verified revision and restart. |
| Process claim photos and credit | Run `python -m app.claim_photo_worker` with direct database access and the configured image providers. See [photo deployment options](DEPLOY.md) and [DINOv3 configuration](docker-compose.dinov3.yml). |
| Dispatch notifications | Run `python -m app.outbox.standalone` with the database and email configuration. Use a controlled test recipient during development. |

The refund poller runs inside the API lifespan. When both direct database settings are empty in an allowed configuration, the API logs that queue processing is unavailable and skips the poller. Production worker validation still applies.

## Testing

Use disposable data. The [CI workflow](.github/workflows/ci.yml) is the reference for tool versions, environment variables and fixture order.

**Backend** — run from `backend/` with the virtual environment active.

```powershell
python -m pytest tests -q -m "not llm_eval and not requires_postgres"
```

For PostgreSQL integration tests, prepare an empty local database with [test roles](backend/scripts/test_roles.sql), [schema](backend/scripts/schema.sql) and [fixtures](backend/scripts/test_fixtures.sql), in that order. Set `TEST_POSTGRES_URL` to that database and run `python -m pytest tests -q -m "not llm_eval"`. CI uses PostgreSQL 16 for the backend job and PostgreSQL 15 for dedicated concurrency, idempotency, outbox and reconciliation checks.

**Frontend** — run from `frontend/` with the development server stopped.

```powershell
npm run lint
npm run build
npm run test:unit
npx playwright install chromium
npm run test:e2e:mock
```

The [mock browser suite](frontend/playwright.mock.config.js) covers desktop and mobile flows. The [live Bedrock evaluation](.github/workflows/llm-tests.yml) runs manually and requires model access. See the [support evaluation guide](backend/tests/evals/README.md) for the 24-case English and Hinglish baseline, cost limits and report format.

## Branch workflow

| Permanent branch | Scope |
| --- | --- |
| `main` | Reviewed release history and the only automatic EC2 deployment source |
| `dev/ai` | Agents, prompts, evaluation, LangSmith, company knowledge and vector retrieval |
| `dev/backend` | FastAPI, Supabase, data model, mail, tickets and background workers |
| `dev/frontend` | Chat, staff and admin interfaces, accessibility and browser tests |
| `dev/infra` | AWS, Docker, Caddy, deployment and CI configuration |

Sync the relevant development branch with `main`, commit the change and open a pull request into `main`. Review the complete diff, run checks and use a merge commit to preserve branch history. Keep the development branch for future work.

### Chat and approval checks

The [customer handler](backend/app/websocket/chat_handler.py) validates session ownership and routes incoming messages. The [staff channel](backend/app/websocket/agent_channel.py) handles takeover, replies and release. A failed transition leaves the previous chat mode intact. [Approval events](backend/app/websocket/approval_events.py) keep the saved receipt, browser response and workflow metrics consistent.

The browser checks use isolated FastAPI adapters for approvals. A separate job starts two local PostgREST gateways, upgrades a seeded demo database and checks ticket access, photo recovery and handoff. Both jobs use synthetic orders. No live model or payment provider is needed.

## Deployment and health

```mermaid
flowchart LR
    Dev[Development branch] --> PR[Pull request checks]
    PR --> Main[Merge into main]
    Main --> CI{All main checks pass?}
    CI -->|Yes| EC2[EC2 deploys checked revision]
    CI -->|Pending or failed| Hold[Keep previous release]
    EC2 --> Health[Verify health and portals]
```

GitHub Actions runs the checks. The hosted EC2 deployment timer watches `main` and deploys a passing revision. A new host needs its own deployment setup. Follow the [deployment guide](DEPLOY.md), [production environment template](.env.prod.example) and [Compose services](docker-compose.prod.yml).

The EC2 timer waits for all commit checks, so a GitHub job that waits for EC2 would block the release. [Install the release guards](DEPLOY.md#ec2-release-guards) once to run automatic portal checks on the host before it accepts a deployment. [Verify hosted release](.github/workflows/verify-release.yml) is a manual recheck for an already deployed revision. Neither check signs in or sends customer messages.

To compare the live revision with GitHub, run

```powershell
git ls-remote origin refs/heads/main
Invoke-RestMethod https://csa.divyjain.me/health | Select-Object status, git_sha, supabase_connected, llm_provider, llm_model
```

Check that `status` is `healthy` and `git_sha` matches the expected commit. Verify sign-in and dashboard requests separately. The health endpoint reports database connectivity and the configured model. It does not prove a model call, email delivery or refund settlement succeeded.

## Further reading

- [Architecture decisions](docs/DECISIONS.md) and [design records](docs/architecture/)
- [Domain boundaries](docs/architecture/DOMAIN_BOUNDARIES.md) and [tool matrix](docs/architecture/AGENT_TOOL_MATRIX.md)
- [Ticket lifecycle](docs/architecture/TICKET_LIFECYCLE.md) and [escalation policy](docs/architecture/ESCALATION_POLICY.md)
- [Generated Graphify report](graphify-out/GRAPH_REPORT.md) for code navigation. Check the current source when generated output differs.

## License

[MIT](LICENSE) © 2026 Divy Jain
